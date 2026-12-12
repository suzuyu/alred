"""Fixed local/SSH Lab placement jobs. Publication does not deploy or bind runtime."""
import json
from pathlib import Path
import secrets
import shlex
from contextlib import nullcontext
from types import SimpleNamespace

from .. import clab_servers
from ..collection_catalog import encoded, sha
from ..lab_project_diff import read_generation
from ..lab_transfer_service import transfer
from .audit_usage import require_capacity
from .config import atomic_private
from .lab_projects import fail


def servers(service, token, project):
    with service.store.transaction() as db:
        actor,_,_,_=service.authorize(db, token, project)
        clab_servers.initialize(db)
        items = []
        for row in db.execute('SELECT id FROM clab_servers ORDER BY id'):
            server = clab_servers.get(db, row[0])
            if server['enabled'] and (project in server['allowed_projects'] or '*' in server['allowed_projects']):
                items.append(dict(id=server['id'], name=server['name'], revision=server['revision'], transport=server['transport']))
        return dict(items=items,recovery_allowed=bool(actor['system_admin']))


def submit(service, token, project, body):
    from .bastion_execution import ephemeral
    with service.jobs.credentials.mutex:
        reply, created = _submit(service, token, project, body)
        if created and body.bastion is not None:
            service.jobs.credentials.put(reply['id'], ephemeral(body.bastion))
        return reply


def submit_recovery(service,token,project,body,ip):
    from .bastion_execution import ephemeral
    def operation(db,actor):
        reply,created=_submit(service,token,project,body,db=db)
        return (reply,created),dict(job=reply['id'],project=project,transfer_job=body.transfer_job,mode=body.mode)
    value=None
    with service.jobs.credentials.mutex:
        if body.mode=='unlock':
            value,(reply,created)=service.store._admin_mutation(token,body.current_password,body.reason,ip,'lab.transfer.recover.accept',operation)
        else:
            with service.store.transaction() as db:
                actor,failure=service.store._administrator(db,token,'lab.transfer.recover.inspect')
                if failure: raise failure
                (reply,created),detail=operation(db,actor)
                service.store.audit(db,actor['user_id'],'lab.transfer.recover.inspect.accept','success',json.dumps(detail))
        if created and body.bastion is not None:
            service.jobs.credentials.put(reply['id'],ephemeral(body.bastion))
    return value,reply


def stopped_source(db,payload):
    from .temporary_analysis import worker_stopped
    source=db.execute('SELECT * FROM jobs WHERE id=? AND project=?',(payload['recovery_job'],payload['project'])).fetchone()
    if not source or source['state'] not in {'failed','unknown','cancelled'} or not worker_stopped(source):
        fail('元の転送 worker が停止したことを確認してから復旧してください。')


def _submit(service, token, project, body, *, db=None):
    from .clab_connection import prepare
    jobs, store = service.jobs, service.store
    with (nullcontext(db) if db is not None else store.transaction()) as db:
        actor, scope, backend, state = service.authorize(db, token, project)
        clab_servers.initialize(db)
        jobs.iam._revision(scope, body.revision)
        server = clab_servers.get(db, body.server_id)
        bind=getattr(body,'bind_runtime',False)
        if bind:
            if (body.inspect_runtime or body.inspect_start or not body.reconcile_job or not body.prepare_execution
                    or hasattr(body,'mode')
                    or not body.runtime_identity_sha256 or body.confirm_runtime_binding is not True):
                fail('稼働先公開は元転送・実行コピー・照会済み identity・明示確認を指定し、照会や復旧とは別に実施してください。')
            if not state['current']:
                fail('生成世代の Lab 台帳を公開してから稼働先を確認してください。')
        elif getattr(body,'runtime_identity_sha256',None) or getattr(body,'confirm_runtime_binding',False):
            fail('稼働 identity と確認は稼働先公開の場合だけ指定してください。')
        if body.inspect_start and (body.inspect_runtime or not body.reconcile_job or not body.prepare_execution or hasattr(body,'mode')):
            fail('起動前確認は元転送と実行コピーを指定し、稼働照会・binding・復旧とは別に実施してください。')
        if body.inspect_runtime and (not body.reconcile_job or not body.prepare_execution or hasattr(body,'mode')):
            fail('稼働状態の確認には元の転送 job と実行コピーの指定が必要です。')
        if server['revision'] != body.server_revision:
            fail('実行サーバーの最新 revision を選択してください。')
        connection = prepare(jobs, db, server, project if server['transport']=='ssh' else None, body.bastion)
        context = dict(server=server, server_connection=connection, project=project,
                       project_root=str(backend.root), project_metadata=state['project'])
        authorized_server(jobs, db, context)
        fingerprint = sha(encoded(dict(body=body.model_dump(exclude={'request_key','bastion','current_password'}), connection=connection)))
        root = Path(server['runtime_root'])
        for excluded in ((backend.root, store.state) if server['transport']=='local' else ()):
            if root == excluded or root in excluded.parents or excluded in root.parents:
                fail('実行 root は Project・Web 管理 directory と分離してください。')
        previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?', (actor['user_id'], project, body.request_key)).fetchone()
        if previous:
            if previous['request_hash'] != fingerprint:
                fail('同じ受付キーで転送要求が変更されています。')
            return jobs.public(previous), False
        if (db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100
                or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10):
            fail('待機ジョブの上限です。', 429)
        generation = read_generation(backend, body.lab_id, body.generation_id)
        require_capacity(store, additional_bytes=65536)
        ident = secrets.token_hex(16)
        payload = dict(kind='lab-transfer', project=project, owner=actor['user_id'], rows=[], required_scopes=[[project]],
                       state=dict(current=state['current']),
                       project_root=str(backend.root), project_metadata=state['project'], server=server,
                       generation_sha256=sha(encoded(generation['state'])), lab_id=body.lab_id,
                       generation_id=body.generation_id, workspace_id=body.workspace_id, instance_id=body.instance_id,
                       transfer_id=ident,prepare_execution=body.prepare_execution,server_connection=connection)
        if bind:
            payload.update(bind_runtime=True,runtime_identity_sha256=body.runtime_identity_sha256,
                           confirm_runtime_binding=True,inventory_revision=state['current'])
        recovery=hasattr(body,'mode')
        source_job=body.transfer_job if recovery else body.reconcile_job
        if source_job:
            prior = db.execute('SELECT * FROM jobs WHERE id=? AND project=?', (source_job, project)).fetchone()
            if not prior or prior['state'] not in {'failed','unknown','succeeded','cancelled'}:
                fail('停止済みの転送 job を指定してください。実行中は照合できません。')
            fixed = json.loads(prior['payload'])
            if fixed.get('inspect_runtime') or fixed.get('inspect_start') or fixed.get('bind_runtime'):
                fail('稼働照会 job ではなく元の転送 job を指定してください。')
            fields = {'kind','project','server','server_connection','project_root','project_metadata',
                      'generation_sha256','lab_id','generation_id','workspace_id','instance_id','prepare_execution'}
            if any(fixed.get(k) != payload.get(k) for k in fields):
                fail('元の転送と対象・設定が一致しません。照合では変更できません。')
            if recovery:
                if body.reconcile_job or server['transport']!='ssh' or fixed.get('recovery_mode'):
                    fail('元の未完了 SSH 転送 job を指定してください。')
                payload.update(transfer_id=fixed['transfer_id'],recovery_job=source_job,recovery_mode=body.mode,
                               recovery_snapshot=body.recovery_snapshot,recovery_id=body.recovery_id or ident,
                               confirm_sender_stopped=body.confirm_sender_stopped,recovery_reason=body.reason.strip())
                stopped_source(db,payload)
                if body.mode=='unlock' and (not body.confirm_sender_stopped or not body.recovery_snapshot):
                    fail('残留状態の照会 hash と送信停止の確認が必要です。')
                if body.recovery_id:
                    from .temporary_analysis import worker_stopped
                    old=db.execute('SELECT * FROM jobs WHERE id=? AND project=?',(body.recovery_id,project)).fetchone()
                    prior_payload=json.loads(old['payload']) if old else {}
                    compared=('recovery_job','recovery_mode','recovery_snapshot','recovery_reason','server','server_connection','transfer_id')
                    if (not old or old['state'] not in {'failed','unknown','cancelled'} or not worker_stopped(old)
                            or any(prior_payload.get(k)!=payload.get(k) for k in compared)):
                        fail('同じ復旧試行の停止済み job と固定要求が必要です。')
            else:
                payload.update(transfer_id=fixed['transfer_id'],reconcile_job=source_job)
                if not bind:
                    payload['inspect_start' if body.inspect_start else 'inspect_runtime' if body.inspect_runtime else 'reconcile_completed']=True
        now = store.clock()
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                   (ident, actor['user_id'], project, body.request_key, fingerprint, json.dumps(payload), now, now))
        store.audit(db, actor['user_id'], 'lab.transfer.accept', 'success', json.dumps(dict(job=ident, project=project, server=server['id'])))
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()), True


def authorized_server(jobs, db, payload):
    from .clab_connection import project_context
    from .bastion_execution import verify
    from ..ssh_bastion import load
    server = clab_servers.get(db, payload['server']['id'])
    if payload.get('recovery_mode'):
        row=db.execute('SELECT system_admin FROM users WHERE id=?',(payload['owner'],)).fetchone()
        if not row or not row['system_admin']: fail('転送復旧はシステム管理者限定です。',403)
        stopped_source(db,payload)
    if server != payload['server']:
        fail('受付後に登録サーバーが変更されています。')
    connection = payload.get('server_connection')
    if server['transport']=='local':
        if connection is not None: fail('ローカル転送に SSH 経路は使用できません。')
        clab_servers.authorize(server, payload['project'])
    else:
        if not connection: fail('固定した SSH 経路がありません。')
        ident, root = project_context(jobs, db, server, payload['project'], expected_root=payload['project_root'])
        record = connection['record']
        if (record['project'] != ident or ident != payload['project_metadata']['id']
                or connection['project'] != payload['project'] or connection['project_root'] != root
                or record['origin'] != 'web' or record['purpose'] != 'server'
                or record['profile_id'] != server['ssh_profile']
                or record['source_path'] != str(jobs.store.state/'ssh-bastion-profiles.yaml')):
            fail('固定した Project・SSH 経路と登録が一致しません。')
        verify(connection)
        document, _ = load(jobs.store.state/'ssh-bastion-profiles.yaml')
        clab_servers.authorize(server, payload['project'], ssh_profiles=document['ssh_profiles'], ssh_project_id=ident)
    return server


def execute(jobs, folder, payload, check, credentials=None):
    from ..project import Project
    from .offline_analysis import publish
    project = Project(payload['project_root'])
    def revalidate():
        check()
        with jobs.store.transaction() as db:
            authorized_server(jobs, db, payload)
        state=project.inspect()
        if state['project'] != payload['project_metadata']:
            fail('受付後に Project identity が変更されています。')
        if payload.get('bind_runtime') and (state['current']!=payload['inventory_revision'] or state['pending'] or state['drift']):
            fail('受付後に公開台帳が変更されています。稼働先を再確認してください。')
        generation = read_generation(project, payload['lab_id'], payload['generation_id'])
        if sha(encoded(generation['state'])) != payload['generation_sha256']:
            fail('受付後に生成世代が変更されています。')
    # Expensive generation verification is done at phase boundaries, not for
    # every copied chunk. The chunk check still handles cancellation and IAM.
    revalidate()
    args = SimpleNamespace(directory=payload['project_root'], store=str(jobs.store.path),
                           server_id=payload['server']['id'], server_revision=payload['server']['revision'],
                           lab_id=payload['lab_id'], generation_id=payload['generation_id'],
                           workspace_id=payload['workspace_id'], instance_id=payload['instance_id'],
                           transfer_id=payload['transfer_id'],prepare_execution=payload.get('prepare_execution',False),
                           reconcile_completed=payload.get('reconcile_completed',False))
    args.inspect_runtime=payload.get('inspect_runtime',False)
    if payload.get('inspect_start'): args.inspect_start=True
    args.bind_runtime=payload.get('bind_runtime',False)
    if args.bind_runtime:
        args.runtime_identity_sha256=payload['runtime_identity_sha256']
        args.confirm_runtime_binding=payload['confirm_runtime_binding']
        args._expected_inventory_revision=payload['inventory_revision']
    if payload.get('recovery_mode'):
        args.inspect_incomplete=payload['recovery_mode']=='inspect'
        args.unlock_incomplete=payload['recovery_mode']=='unlock'
        args.recovery_snapshot=payload['recovery_snapshot']
        args.recovery_id=payload['recovery_id']
        args.confirm_sender_stopped=payload['confirm_sender_stopped']
        args.reason=payload['recovery_reason']
    from .clab_connection import execution
    from .bastion_execution import cli_options
    from ..clab_environment import ProbeError
    import paramiko
    connection = payload.get('server_connection')
    try:
        with execution(jobs, connection, payload['server'], credentials, check) as session:
            if args.bind_runtime:
                from ..lab_transfer_cli import bind_runtime
                result=bind_runtime(args,check=check,actor=payload['owner'],session=session,
                    session_record=connection['record'] if connection else None)
            else:
                result = transfer(args, session=session, check=check)
    except (EOFError, paramiko.SSHException) as exc:
        raise ProbeError('SSH 転送が切断されました。転送記録を確認してください。自動再送しません。') from exc
    revalidate()
    atomic_private(folder / 'lab-transfer.json', encoded(result))
    command = ['alred', 'clab-server', 'transfer']
    for key, value in vars(args).items():
        if key in {'prepare_execution','reconcile_completed','inspect_incomplete','unlock_incomplete','confirm_sender_stopped','inspect_runtime','inspect_start','bind_runtime','confirm_runtime_binding'}:
            if value: command.append('--'+key.replace('_','-'))
            continue
        if value is None or key.startswith('_') or key=='reason' and not value: continue
        command.extend(['--' + key.replace('_', '-'), str(value)])
    command.extend(cli_options(connection))
    cli = '' if connection and not connection['cli_allowed'] else shlex.join(command)
    return publish(folder, payload, check, 'lab-transfer.json', cli,
                   dict(lab_transfer=dict(phase=result['phase'], runtime_ready=False)), archive=False)
