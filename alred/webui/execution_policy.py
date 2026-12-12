"""Legacy CLI execution-policy management and Web effective-role summary."""
from ..fabric_collection import policy, set_policy


def view(inventory, jobs, token, project):
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        jobs.iam._scope(db, actor, project, write=True)
        _, service = inventory.registered(db, project)
        return policy(service)


def update(inventory, jobs, token, project, body, ip):
    changed = []
    def operation(db, actor):
        jobs.iam._scope(db, actor, project, write=True)
        _, service = inventory.registered(db, project)
        old = policy(service)
        path = service.path('settings/execution-policy.yaml')
        raw = path.read_bytes() if path.exists() else None
        value = set_policy(service, body.allow_multi_fabric_collection, body.policy_revision)
        changed.append((service, raw, value))
        return value, dict(project=project, before=old, after=value)
    try:
        return jobs.store._admin_mutation(token, body.current_password, body.reason, ip, 'project.execution_policy', operation, authorize=jobs.iam._authorize(project))
    except BaseException:
        # Compensate a failed audit/commit without overwriting a subsequent CLI edit.
        for service, raw, written in changed:
            with service.locked():
                if policy(service) == written:
                    if raw is None:
                        service.path('settings/execution-policy.yaml').unlink()
                    else:
                        service.write('settings/execution-policy.yaml', raw.decode())
        raise


def summary(inventory, jobs, token, project):
    """Expose only Fabric IDs with effective multi-Fabric collection permission."""
    from .iam import ancestors, roles_for
    from .config import WebUIError
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        scopes, grants = jobs.iam._graph(db, actor['user_id'])
        if scopes.get(project, {}).get('kind') != 'project' or not any(
            project in ancestors(scopes, ident) and roles_for(scopes, grants, ident)
            and scopes[ident]['kind'] in {'project', 'infrastructure', 'fabric'}
            for ident in scopes
        ):
            raise WebUIError('WEBUI_SCOPE_NOT_FOUND', '利用可能な Project がありません。', 404)
        from .role_policy import permits
        bindings = inventory.bindings(db, project)
        allowed = [key for (kind, key), scope in bindings.items() if kind == 'fabric'
                   and scope in scopes and permits(db, project, roles_for(scopes, grants, scope), 'collect_multi_fabric')]
        return {'allowed_fabric_ids': sorted(allowed)}
