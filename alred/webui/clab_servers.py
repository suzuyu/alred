"""Admin HTTP adapter for the shared Containerlab server registry."""
import json
import secrets
import shlex
from alred import clab_servers as common
from .config import WebUIError
from .store import iso


def translated(error):
    status = 409 if error.code == 'CLAB_SERVER_CONFLICT' else 404 if error.code == 'CLAB_SERVER_NOT_FOUND' else 422
    return WebUIError(error.code, str(error), status)


def view(jobs, token):
    store = jobs.store
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, 'clab.servers.read')
        if failure:
            raise failure
        common.initialize(db)
        servers = [common.view(db, row[0]) for row in db.execute('SELECT id FROM clab_servers ORDER BY id')]
        # Registry revision alone does not pin a shared SSH definition or trust file.
        from .bastion_execution import verify
        from .clab_connection import project_context
        for item in servers:
            if item['server']['transport'] == 'ssh' and item['environment_confirmed']:
                fixed = item['latest']['result'].get('server_connection')
                try:
                    if not fixed:
                        raise WebUIError('SSH_ROUTE_CHANGED', '接続経路の固定情報がありません。', 409)
                    ident, root = project_context(jobs, db, item['server'], fixed['project'])
                    if ident != fixed['record']['project'] or root != fixed['project_root']:
                        raise WebUIError('CLAB_SERVER_CONFLICT', 'Project が変更されています。', 409)
                    verify(fixed)
                except WebUIError:
                    item['environment_confirmed'] = False
        projects = [dict(id=row[0], name=row[1]) for row in db.execute("SELECT id,name FROM scopes WHERE kind='project' ORDER BY name,id")]
        store.audit(db, actor['user_id'], 'clab.servers.read', 'success')
        return dict(items=servers, projects=projects, store_path=str(store.path), probe_available=True, probe_transports=['local', 'ssh'])


def save(store, token, body, ip):
    def operation(db, actor):
        common.initialize(db)
        try:
            value = common.validate(body['config'])
            if value['allowed_projects'] != ['*']:
                for ident in value['allowed_projects']:
                    if db.execute("SELECT 1 FROM scopes WHERE id=? AND kind='project'", (ident,)).fetchone() is None:
                        raise WebUIError('CLAB_SERVER_INVALID', '登録済み Project を選択してください。', 422)
            if body['revision'] == 0 and db.execute('SELECT count(*) FROM clab_servers').fetchone()[0] >= 1000:
                raise WebUIError('CLAB_SERVER_INVALID', '実行サーバーの登録上限は 1,000 件です。', 422)
            server = common.save(db, body['id'], value, expected_revision=body['revision'],
                                 actor=actor['user_id'], at=iso(store.clock()))
            return server, dict(server_id=server['id'], revision=server['revision'],
                                transport=server['transport'], enabled=server['enabled'])
        except common.ServerError as exc:
            raise translated(exc) from exc
    return store._admin_mutation(token, body['current_password'], body['reason'], ip,
                                 'clab.servers.update', operation)


def submit_probe(jobs, token, body, ip):
    from ..collection_catalog import encoded, sha
    from .audit_usage import require_capacity
    store = jobs.store
    created = False
    def operation(db, actor):
        nonlocal created
        common.initialize(db)
        try:
            server = common.get(db, body.id)
        except common.ServerError as exc:
            raise translated(exc) from exc
        if not server['enabled'] or server['revision'] != body.revision:
            raise WebUIError('CLAB_SERVER_CONFLICT', '登録が変更・無効化されています。', 409)
        from .clab_connection import prepare
        connection = prepare(jobs, db, server, body.project_id, body.bastion)
        fingerprint = sha(encoded(dict(server=body.id, revision=body.revision, connection=connection)))
        previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?', (actor['user_id'], body.request_key)).fetchone()
        if previous:
            if previous['request_hash'] != fingerprint:
                raise WebUIError('CLAB_SERVER_CONFLICT', '同じ受付キーで確認先が変わりました。', 409)
            return jobs.public(previous), dict(job=previous['id'], replay=True)
        if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100 or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10:
            raise WebUIError('WEBUI_JOB_LIMIT', '待機ジョブの上限です。', 429)
        require_capacity(store, additional_bytes=16 * 1024**2)
        ident, now = secrets.token_hex(16), store.clock()
        payload = dict(kind='clab-server-probe', server=server, owner=actor['user_id'], rows=[],
                       required_scopes=[], state=dict(current=None), server_connection=connection)
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
                   (ident, actor['user_id'], body.request_key, fingerprint, json.dumps(payload), now, now))
        created = True
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()), dict(job=ident, server_id=body.id, revision=body.revision)
    # Do not let the supervisor take a queued job before its one-shot secrets exist.
    with jobs.credentials.mutex:
        reply = store._admin_mutation(token, body.current_password, body.reason, ip, 'clab.probe.accept', operation)
        if created and body.bastion is not None:
            from .bastion_execution import ephemeral
            jobs.credentials.put(reply[1]['id'], ephemeral(body.bastion))
        return reply


def execute_probe(jobs, folder, payload, check, credentials=None):
    from ..clab_environment import LocalProbeRunner, probe
    from ..collection_catalog import encoded
    from .config import atomic_private
    from .offline_analysis import publish
    store, server = jobs.store, payload['server']
    check()
    with store.transaction() as db:
        common.initialize(db)
        try:
            ident = common.begin_probe(db, server['id'], revision=server['revision'], actor=payload['owner'], at=iso(store.clock()))
        except common.ServerError as exc:
            raise translated(exc) from exc
    def checked():
        check()
        with store.transaction() as db:
            current = common.get(db, server['id'])
            if current != server or not current['enabled']:
                raise WebUIError('CLAB_SERVER_CONFLICT', '確認中に登録が変更されました。再確認してください。', 409)
            connection = payload.get('server_connection')
            if connection:
                from .clab_connection import project_context
                from .bastion_execution import verify
                ident, root = project_context(jobs, db, server, connection['project'], expected_root=connection['project_root'])
                if ident != connection['record']['project'] or root != connection['project_root']:
                    raise WebUIError('CLAB_SERVER_CONFLICT', '確認中に Project の登録が変更されました。', 409)
                verify(connection)
    try:
        from .clab_connection import execution
        from ..clab_ssh_probe import SSHProbeRunner
        with execution(jobs, payload.get('server_connection'), server, credentials, checked) as session:
            runner = (SSHProbeRunner(session, endpoint=server['docker_endpoint'], check=checked) if session
                      else LocalProbeRunner(endpoint=server['docker_endpoint'], check=checked))
            snapshot = probe(runner, server_id=server['id'], revision=server['revision'],
                             endpoint=server['docker_endpoint'], check=checked)
            if session:
                snapshot['ssh_server'] = session.description()
                snapshot['server_connection'] = payload['server_connection']
    except Exception:
        # Record incomplete observation, then propagate cancellation or the original failure.
        snapshot = dict(schema_version=1, server_id=server['id'], revision=server['revision'], state='INCOMPLETE',
                        runtime_ready=False, image_inventory_complete=False, images=[], error_code='CLAB_PROBE_INTERRUPTED')
        with store.transaction() as db:
            common.finish_probe(db, ident, snapshot, actor=payload['owner'], at=iso(store.clock()))
        raise
    with store.transaction() as db:
        common.finish_probe(db, ident, snapshot, actor=payload['owner'], at=iso(store.clock()))
    atomic_private(folder / 'environment.json', encoded(snapshot))
    cli = shlex.join(['alred', 'clab-server', 'probe', '--server-id', server['id'],
                     '--server-revision', str(server['revision']), '--docker-endpoint', server['docker_endpoint']])
    connection = payload.get('server_connection')
    if connection:
        from .bastion_execution import cli_options
        cli = (f"cd {shlex.quote(connection['project_root'])}\n" + cli + ' ' + shlex.join(cli_options(connection))
               if connection['cli_allowed'] else '')
    return publish(folder, payload, checked, 'environment.json', cli, dict(environment_state=snapshot['state']), archive=False)
