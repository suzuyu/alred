"""Explicit server-purpose Web route; never reinterpret a bastion or CLI record."""
from contextlib import contextmanager
from pathlib import Path
import shlex

from ..ssh_bastion import load, load_session, allowed, Credentials, BastionError
from .bastion_execution import credentials, error, verify
from .config import WebUIError
from .project_inventory import ProjectInventory


def project_service(jobs, db, server, ident, *, expected_root=None):
    if not ident or (ident not in server['allowed_projects'] and '*' not in server['allowed_projects']):
        raise WebUIError('CLAB_SERVER_DENIED', '実行サーバーを利用できる Project を選択してください。', 403)
    inventory = ProjectInventory(jobs.iam, jobs)
    from ..project import Project, ProjectError
    try:
        if expected_root is None:
            _, service = inventory.registered(db, ident)
        else:
            # Worker IAM has no HTTP workspace; reuse only the exact root fixed there.
            row = db.execute('SELECT root FROM project_registry WHERE scope_id=?', (ident,)).fetchone()
            root = Path(expected_root)
            if (not row or row[0] != expected_root or not root.is_absolute()
                    or any(p.is_symlink() for p in (root, *root.parents))):
                raise WebUIError('CLAB_SERVER_CONFLICT', '受付後に Project の登録先が変更されています。', 409)
            service = Project(root)
        return service
    except ProjectError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc


def inspect_project(service):
    from ..project import ProjectError

    try:
        return service.inspect()
    except ProjectError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc


def project_context(jobs, db, server, ident, *, expected_root=None):
    service = project_service(jobs, db, server, ident, expected_root=expected_root)
    state = inspect_project(service)
    ProjectInventory(jobs.iam, jobs).require_identity(db, ident, state)
    return state['project']['id'], str(service.root)


def choices(jobs, token, server_id, project, *, project_authorizer=None):
    from ..clab_servers import get, initialize
    with jobs.store.transaction() as db:
        if project_authorizer is not None:
            project_authorizer(db, token, project)
        else:
            _, failure = jobs.store._administrator(db, token, 'clab.routes.read')
            if failure:
                raise failure
        initialize(db)
        server = get(db, server_id)
        ident, root = project_context(jobs, db, server, project)
        if not server['enabled'] or server['transport'] != 'ssh':
            return dict(items=[])
        path = jobs.store.state / 'ssh-bastion-profiles.yaml'
        if not path.exists() and not path.is_symlink():
            return dict(items=[])
        try:
            document, _ = load(path)
        except BastionError as exc:
            raise error(exc) from exc
        items = []
        for key, route in sorted(document['ssh_routes'].items()):
            profile_id = route['hops'][0]
            profile = document['ssh_profiles'][profile_id]
            if 'server_via' in profile:
                via = document['ssh_routes'][profile['server_via']]
                gateway = document['ssh_profiles'][via['hops'][0]]
                if not (gateway['enabled'] and via.get('enabled', True)
                        and allowed('web', via['allowed_origins'])
                        and allowed(ident, via['allowed_projects'])
                        and allowed(ident, gateway['allowed_projects'])):
                    continue
            if (profile_id == server['ssh_profile'] and route.get('enabled', True)
                    and profile['enabled'] and 'server' in profile['purposes']
                    and allowed('web', route['allowed_origins'])
                    and allowed(ident, route['allowed_projects'])
                    and allowed(ident, profile['allowed_projects'])):
                items.append(dict(id=key, profile_id=profile_id, methods=profile['allowed_auth_methods'],
                                  default_method=profile['default_auth_method'],
                                  cli_base=(f'cd {shlex.quote(root)}\n' + shlex.join([
                                      'alred', 'clab-server', 'probe', '--server-id', server['id'],
                                      '--server-revision', str(server['revision']), '--docker-endpoint', server['docker_endpoint'],
                                      '--ssh-bastion-profiles', str(path), '--ssh-bastion-route', key])
                                      if allowed('cli', route['allowed_origins']) and ('server_via' not in profile or allowed('cli', via['allowed_origins'])) else None)))
        return dict(items=items)


def prepare(jobs, db, server, project, selection):
    if server['transport'] == 'local':
        if project is not None or selection is not None:
            raise WebUIError('CLAB_SERVER_INVALID', 'ローカル環境確認には SSH 経路を指定しないでください。', 422)
        return None
    if selection is None:
        raise WebUIError('CLAB_SERVER_INVALID', 'SSH サーバーの利用 Project・経路・認証を選択してください。', 422)
    ident, root = project_context(jobs, db, server, project)
    try:
        session, record = load_session(jobs.store.state / 'ssh-bastion-profiles.yaml', selection.route_id,
            credentials(selection), project=ident, origin='web', purpose='server')
        with session:
            if record['profile_id'] != server['ssh_profile']:
                raise WebUIError('CLAB_SERVER_DENIED', '登録サーバーと SSH 経路の profile が一致しません。', 403)
            return dict(record=record, project=project, project_root=root, method=selection.method,
                        username=session.username, cli_allowed=session.allows_origin('cli'))
    except BastionError as exc:
        raise error(exc) from exc


@contextmanager
def execution(jobs, value, server, secrets, check):
    if value is None:
        yield None
        return
    if not secrets:
        raise WebUIError('WEBUI_CREDENTIAL_EXPIRED', 'SSH 認証情報が失効しました。再入力して実行してください。', 409)
    record = value['record']
    def checked():
        check()
        with jobs.store.read_snapshot() as db:
            ident, root = project_context(jobs, db, server, value['project'], expected_root=value['project_root'])
            if ident != record['project'] or root != value['project_root']:
                raise WebUIError('CLAB_SERVER_CONFLICT', '確認中に Project の登録が変更されました。', 409)
        verify(value)
    checked()
    try:
        session, _ = load_session(record['source_path'], record['route_id'],
            Credentials(value['method'], value['username'], secrets.get('bastion_password') or None,
                        secrets.get('bastion_key_passphrase') or None), expected=record,
            project=record['project'], origin='web', purpose='server', check=checked)
        with session:
            yield session
    except BastionError as exc:
        raise error(exc) from exc
