"""Admin template editing with the same transaction as audit and reauthentication."""
from .. import lab_templates as common
from .. import clab_servers
from .config import WebUIError
from .store import iso


def server(db, ident):
    clab_servers.initialize(db)
    try:
        return clab_servers.get(db, ident)
    except clab_servers.ServerError as exc:
        raise WebUIError(exc.code, str(exc), 404) from exc


def view(store, token, server_id):
    with store.transaction() as db:
        _, failure = store._administrator(db, token, 'lab.templates.read')
        if failure: raise failure
        server(db, server_id)
        common.initialize(db)
        return dict(common.listing(db, server_id), store_path=str(store.path))


def save(store, token, body, ip):
    def operation(db, actor):
        server(db, body.server_id)
        common.initialize(db)
        from .audit_usage import require_capacity
        require_capacity(store, additional_bytes=len(body.document.encode()) * 4 + 65536)
        try:
            value = common.save(db, body.server_id, body.template_id, body.document,
                expected_revision=body.revision, enabled=body.enabled, default=body.default,
                actor=actor['user_id'], at=iso(store.clock()))
        except common.TemplateError as exc:
            raise WebUIError(exc.code, str(exc), 409 if exc.code.endswith('CONFLICT') else 422) from exc
        value['store_path'] = str(store.path)
        return value, dict(server_id=body.server_id, template_id=body.template_id, revision=value['revision'])
    return store._admin_mutation(token, body.current_password, body.reason, ip, 'lab.templates.update', operation)


def available(db, project, server_id='local'):
    common.initialize(db); clab_servers.initialize(db)
    try:
        registered = clab_servers.get(db, server_id)
    except clab_servers.ServerError as exc:
        if exc.code != 'CLAB_SERVER_NOT_FOUND': raise
        return dict(server_id=server_id, revision=0, default_id=None, items=[])
    if (server_id == 'local' and registered['transport'] != 'local') or not registered['enabled'] or not ('*' in registered['allowed_projects'] or project in registered['allowed_projects']):
        return dict(server_id=server_id, revision=0, default_id=None, items=[])
    return common.listing(db, server_id, include_disabled=False)


def selected(db, project, body):
    if body.template_id is None and body.template_revision is None: return None
    choices = available(db, project, body.server_id)
    if not any(v['id'] == body.template_id and v['revision'] == body.template_revision for v in choices['items']):
        raise WebUIError('CLAB_TEMPLATE_CONFLICT', 'template が更新・無効化されたか、この Project に許可されていません。選び直してください。', 409)
    value = common.selection(db, body.server_id, body.template_id, body.template_revision)
    return {k: v for k, v in value.items() if k != 'document'}
