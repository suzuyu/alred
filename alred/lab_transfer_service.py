"""Registered fixed-generation Lab placement shared by CLI and Web."""
import secrets
import re
import tempfile
from pathlib import Path
from . import clab_servers
from .clab_registry_store import readonly
from .lab_bundle_transfer import local
from .lab_project_bundle import create_bundle
from .lab_project_diff import read_generation
from .project import Project, fail


def registration_metadata(store, server_id, project, project_id):
    """Read the private registry and alias without authenticating an SSH session.

    SSH profile authorization is still required by the caller; this only checks
    the registered server's Project grant and the verified local registry root.
    """
    if not Path(store).is_file():
        fail('登録済み server store を指定してください。', 'CLAB_SERVER_NOT_FOUND')
    with readonly(store) as db:
        server = clab_servers.get(db, server_id)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        authorization_id = project_id
        if 'project_identities' in tables:
            row = db.execute('SELECT i.scope_id,r.root FROM project_identities i JOIN project_registry r ON r.scope_id=i.scope_id WHERE i.metadata_id=?', (project_id,)).fetchone()
            if row is None or Path(row[1]).absolute() != project.root:
                fail('Web 登録の Project identity と directory が一致しません。', 'CLAB_TRANSFER_IDENTITY')
            authorization_id = row[0]
        if not server['enabled'] or not (authorization_id in server['allowed_projects'] or '*' in server['allowed_projects']):
            raise clab_servers.ServerError('この Project から実行サーバーを利用できません。', 'CLAB_SERVER_DENIED')
    return server, authorization_id


def registration(store, server_id, project, project_id, *, session=None):
    server, authorization_id = registration_metadata(store, server_id, project, project_id)
    if server['transport'] == 'ssh':
        from .ssh_bastion import Session
        if (not isinstance(session, Session) or session.purpose != 'server' or session.project != project_id
                or session.description()['profile_id'] != server['ssh_profile']):
            fail('登録先の server 用途 SSH 経路と Project identity を指定してください。', 'CLAB_TRANSFER_UNSUPPORTED')
        clab_servers.authorize(server, authorization_id,
                               ssh_profiles={server['ssh_profile']: session.profile}, ssh_project_id=project_id)
    else:
        if session is not None:
            fail('local 転送に SSH 経路は指定できません。', 'CLAB_TRANSFER_INVALID')
        clab_servers.authorize(server, authorization_id)
    return server, authorization_id


def transfer(args, *, session=None, check=lambda: None):
    check()
    project = Project(args.directory)
    metadata = project.inspect()['project']
    for value in (args.workspace_id, args.lab_id, args.instance_id):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', value):
            fail('workspace／lab／instance ID は英数字・ハイフン・アンダースコアの 64 文字以内にしてください。', 'CLAB_TRANSFER_INVALID')
    inspect=getattr(args,'inspect_incomplete',False)
    unlock=getattr(args,'unlock_incomplete',False)
    runtime=getattr(args,'inspect_runtime',False)
    start=getattr(args,'inspect_start',False)
    if sum(bool(v) for v in (inspect,unlock,runtime,start,getattr(args,'reconcile_completed',False)))>1:
        fail('完了照合・未完了照会・解錠は別々に実施してください。','CLAB_TRANSFER_INVALID')
    if (getattr(args,'reconcile_completed',False) or inspect or unlock or runtime or start) and not args.transfer_id:
        fail('照合・復旧には元の --transfer-id が必要です。','CLAB_TRANSFER_INVALID')
    transfer_id = args.transfer_id or secrets.token_hex(16)
    if not re.fullmatch(r'[a-f0-9]{32}', transfer_id):
        fail('transfer ID は 32 桁の小文字 hex にしてください。', 'CLAB_TRANSFER_INVALID')
    server, authorization_id = registration(args.store, args.server_id, project, metadata['id'],session=session)
    if server['revision'] != args.server_revision:
        fail('登録サーバーの revision が変更されています。', 'CLAB_SERVER_CONFLICT')
    if (inspect or unlock) and server['transport']!='ssh':
        fail('未完了解錠は SSH 転送の残留 marker が対象です。local の OS lock は別の共通 lock 管理で確認してください。','CLAB_TRANSFER_INVALID')
    initial = read_generation(project, args.lab_id, args.generation_id)
    # Never include runtime artifacts in the source Project or its backups.
    root = Path(server['runtime_root'])
    if server['transport']=='local' and (root == project.root or project.root in root.parents or root in project.root.parents):
        fail('実行 root と Project directory は重ならない場所にしてください。', 'CLAB_TRANSFER_INVALID')
    directory = root / metadata['id'] / args.workspace_id / args.lab_id / 'instances' / args.instance_id / 'runs' / args.generation_id

    def revalidate():
        check()
        current, scope = registration(args.store, args.server_id, project, metadata['id'],session=session)
        if current != server or scope != authorization_id or project.inspect()['project'] != metadata:
            fail('転送中に登録または Project が変更されました。', 'CLAB_SERVER_CONFLICT')
        if read_generation(project, args.lab_id, args.generation_id) != initial:
            fail('転送中に生成世代が変更されました。', 'PROJECT_LAB_GENERATION')

    from .lab_runtime_identity import runtime_name
    bound_name=runtime_name(metadata["id"],args.workspace_id,args.lab_id,args.instance_id)
    with tempfile.TemporaryDirectory(prefix='alred-lab-transfer-') as temp:
        archive = Path(temp) / 'bundle.tar.gz'
        bundle = create_bundle(project, args.lab_id, args.generation_id, archive, execution_directory=str(directory), runtime_name=bound_name, check=check)
        request = dict(project_id=metadata['id'], authorization_project_id=authorization_id,
                       workspace_id=args.workspace_id, lab_id=args.lab_id, generation_id=args.generation_id,
                       instance_id=args.instance_id, transfer_id=transfer_id, sha256=bundle['sha256'], server_revision=args.server_revision)
        options=dict(revalidate=revalidate,check=check,prepare_execution=getattr(args,'prepare_execution',False),runtime_name_bound=bound_name,reconcile_completed=getattr(args,'reconcile_completed',False),inspect_runtime=runtime,inspect_start=start)
        if server['transport']=='ssh':
            from .lab_bundle_remote import remote
            if inspect or unlock:
                options['recovery']=dict(mode='unlock' if unlock else 'inspect',
                    snapshot=getattr(args,'recovery_snapshot',None),reason=getattr(args,'reason',None),
                    sender_stopped=getattr(args,'confirm_sender_stopped',False),
                    id=getattr(args,'recovery_id',None) or secrets.token_hex(16))
            return remote(archive,server,request,session,**options)
        return local(archive, server, request, **options)
