"""Fixed Web route selection; transient credentials stay out of job payloads."""
from contextlib import contextmanager
from pathlib import Path

from ..ssh_bastion import Credentials, load_session, load, read_regular, relative, BastionError
from ..collection_catalog import sha
from .config import WebUIError


def error(exc):
    return WebUIError(exc.code, str(exc), 409)


def credentials(selection):
    return Credentials(selection.method, selection.username or None,
                       selection.password.get_secret_value() or None,
                       selection.key_passphrase.get_secret_value() or None)


@contextmanager
def connection(store, project, selection, rows, port):
    if selection is None:
        yield None, None
        return
    try:
        session, record = load_session(store.state / 'ssh-bastion-profiles.yaml', selection.route_id,
                                       credentials(selection), project=project, origin='web')
        with session:
            for row in rows:
                session.authorize(row['ip'], port)
            yield session, dict(record=record, method=selection.method, username=session.username)
    except BastionError as exc:
        raise error(exc) from exc


def prepare(store, project, selection, rows, port):
    with connection(store, project, selection, rows, port) as (_, value):
        return value


def verify(value):
    if not value:
        return
    record = value['record']
    try:
        path = Path(record['source_path'])
        document, digest = load(path)
        profile = document['ssh_profiles'][record['profile_id']]
        trust = read_regular(path.parent / relative(profile['host_key_ref']))
        if digest != record['source_sha256'] or sha(trust) != record['known_hosts_sha256']:
            raise BastionError('SSH_ROUTE_CHANGED', '踏み台の定義・ホスト鍵が変更されました。入力と対象を再確認してください。')
    except (KeyError, OSError) as exc:
        raise WebUIError('SSH_ROUTE_CHANGED', '踏み台の固定参照を確認してください。', 409) from exc
    except BastionError as exc:
        raise error(exc) from exc


def ephemeral(selection):
    if selection is None:
        return {}
    return dict(bastion_password=selection.password.get_secret_value(),
                bastion_key_passphrase=selection.key_passphrase.get_secret_value())


def cli_options(value):
    if not value:
        return []
    record = value['record']
    result = ['--ssh-bastion-profiles', record['source_path'], '--ssh-bastion-route', record['route_id'], '--bastion-auth', value['method']]
    if value['method'] == 'runtime-password':
        result += ['--bastion-username', value['username'], '--ask-bastion-pass']
    else:
        result += ['--ask-bastion-key-passphrase']
    return result


@contextmanager
def execution(args, payload, secrets, check):
    value = payload.get('bastion')
    if value is None:
        yield
        return
    verify(value)
    record = value['record']
    try:
        session, current = load_session(record['source_path'], record['route_id'],
            Credentials(value['method'], value['username'], secrets.get('bastion_password') or None,
                        secrets.get('bastion_key_passphrase') or None),
            expected=record, project=record['project'], origin='web', check=check)
        with session:
            for row in payload['rows']:
                session.authorize(row['ip'], payload['ssh_port'])
            args._trusted_bastion = session, current
            try:
                yield
            finally:
                del args._trusted_bastion
    except BastionError as exc:
        raise error(exc) from exc


def known_hosts_path(store, selection):
    # Identical private IPs behind different routes must not share trust entries.
    if selection is None:
        return store.state / 'ssh_known_hosts'
    from ..ssh_bastion import name
    if not name(selection.route_id):
        raise WebUIError('SSH_ROUTE_INVALID', '踏み台経路 ID を確認してください。', 422)
    return store.state / 'ssh-route-known-hosts' / (selection.route_id + '.known_hosts')


def listing(inventory, jobs, token, project, scope):
    from .role_policy import permits
    from .iam import roles_for
    from ..ssh_bastion import allowed
    visible = inventory.read(token, project, scope)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        scopes, grants = jobs.iam._graph(db, actor['user_id'])
        bindings = inventory.bindings(db, project)
        if not any(permits(db, project, roles_for(scopes, grants, bindings.get(('fabric', fabric), '')), 'collect')
                   for row in visible['rows'] for fabric in row['fabric_ids']):
            return dict(items=[])
        _, service = inventory.registered(db, project)
        project_id = service.inspect()['project']['id']
    path = jobs.store.state / 'ssh-bastion-profiles.yaml'
    if not path.exists() and not path.is_symlink():
        return dict(items=[])
    try:
        document, _ = load(path)
    except BastionError as exc:
        raise error(exc) from exc
    items = []
    for ident, route in sorted(document['ssh_routes'].items()):
        profile = document['ssh_profiles'][route['hops'][0]]
        if (route.get('enabled', True) and profile['enabled'] and 'bastion' in profile['purposes']
                and allowed('web', route['allowed_origins']) and allowed(project_id, route['allowed_projects'])
                and allowed(project_id, profile['allowed_projects'])):
            items.append(dict(id=ident, profile_id=route['hops'][0], methods=profile['allowed_auth_methods'],
                              default_method=profile['default_auth_method']))
    return dict(items=items)



def verify_lab_context(store, service, rows, port, selection, expected_id):
    """Fresh runtime validation outside a Web DB transaction with ephemeral auth."""
    from ..lab_access import require_project_device_access
    project_id = service.inspect()['project']['id']
    with connection(store, project_id, selection, rows, port) as (session, value):
        return require_project_device_access(service, hosts=rows, ssh_port=port,
            route=session, route_record=value['record'] if value else None, expected_id=expected_id)
