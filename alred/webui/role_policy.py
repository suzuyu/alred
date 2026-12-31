"""Project role ceilings shared by current and future business adapters."""

import json
from .config import WebUIError
from ..project_capabilities import REFERENCE_PERMISSIONS
from .iam import ROLES, roles_for

PERMISSIONS = (
    "collect",
    "collect_multi_fabric",
    "inventory_write",
    "plan",
    "approve",
    "accept_health_fail",
    "accept_capability_warning",
    "allocation_manage",
    "iam_manage",
    "work_policy_manage",
    "configure",
    "secret_read",
    "secret_export",
    "evidence_import",
    "evidence_import_sensitive",
)
LIMITS = {
    "owner": set(PERMISSIONS),
    "administrator": set(PERMISSIONS),
    "editor": set(PERMISSIONS) - {"allocation_manage", "iam_manage", "work_policy_manage"},
    "viewer": {"collect_multi_fabric", "collect", "secret_read", "secret_export", "evidence_import", "evidence_import_sensitive"},
    "browser": {"secret_read", "secret_export", "evidence_import", "evidence_import_sensitive"},
}


def read(db, project):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("role_policy:" + project,)
    ).fetchone()
    policy = json.loads(row[0]) if row else default_policy()
    # Compatibility for explicitly saved four-role policies, without new grants.
    defaults = default_policy()
    return {role: policy.get(role, defaults[role]) for role in ROLES}


def default_policy():
    return {
        role: sorted({"collect"} if role == "viewer" else set() if role == "browser"
            else set(PERMISSIONS) - {"collect_multi_fabric", "evidence_import_sensitive"}
            - ({"approve", "accept_health_fail", "accept_capability_warning", "allocation_manage", "iam_manage", "work_policy_manage"} if role == "editor" else set()))
        for role in ROLES
    }





def remember_reference(db, ident, metadata):
    # A failed/retried registration must never remove this ceiling.
    if metadata.get("purpose") == "reference":
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)",
                   ("reference-only:" + ident, metadata["id"]))


def reference_only(db, project):
    return db.execute("SELECT 1 FROM metadata WHERE key=?", ("reference-only:" + project,)).fetchone() is not None


def permits(db, project, roles, permission):
    if permission not in REFERENCE_PERMISSIONS and reference_only(db, project):
        return False
    policy = read(db, project)
    if permission == "collect_multi_fabric" and not permits(db, project, roles, "collect"):
        return False
    return any(
        role in LIMITS and permission in LIMITS[role] and permission in policy[role] for role in roles
    )


def permits_verbatim_export(db, project, scopes, grants, candidates):
    for scope in candidates:
        if scope in scopes:
            roles = roles_for(scopes, grants, scope)
            if permits(db, project, roles, "secret_read") and permits(db, project, roles, "secret_export"):
                return True
    return False


def view(iam, token, ident):
    with iam.store.transaction() as db:
        actor, failure = iam.store._session(db, token)
        if failure:
            raise failure
        _, _, _, project, _, project_owner = iam._scope(db, actor, ident, write=True)
        if ident != project["id"] or not project_owner:
            raise WebUIError("WEBUI_IAM_FORBIDDEN", "Project オーナーが必要です。", 403)
        return {
            "revision": project["revision"],
            "roles": read(db, ident),
            "limits": {k: sorted(v) for k, v in LIMITS.items()},
        }


def update(iam, token, ident, revision, policy, current, reason, ip):
    def operation(db, actor):
        _, _, _, project, _, project_owner = iam._scope(db, actor, ident, write=True)
        if ident != project["id"] or not project_owner:
            raise WebUIError("WEBUI_IAM_FORBIDDEN", "Project オーナーが必要です。", 403)
        iam._revision(project, revision)
        if set(policy) not in (ROLES, ROLES - {"administrator"}) or any(
            not isinstance(v, list)
            or any(not isinstance(p, str) for p in v)
            or len(v) != len(set(v))
            or not set(v) <= LIMITS[k]
            for k, v in policy.items()
        ):
            raise WebUIError(
                "WEBUI_ROLE_POLICY", "基本ロールの操作上限を超えています。", 422
            )
        complete_policy = {**default_policy(), **policy}
        normalized = {role: [p for p in values if p != "collect_multi_fabric" or "collect" in values]
                  for role, values in complete_policy.items()}
        old = read(db, ident)
        db.execute(
            "INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("role_policy:" + ident, json.dumps(normalized)),
        )
        db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (ident,))
        return {"revision": revision + 1, "roles": normalized}, {
            "project_id": ident,
            "before": old,
            "after": normalized,
        }

    return iam.store._admin_mutation(
        token,
        current,
        reason,
        ip,
        "iam.policy",
        operation,
        authorize=iam._authorize(ident),
    )


def require_multi_fabric(db, iam, actor, project, groups, bindings):
    if len(groups) < 2:
        return
    from .iam import roles_for
    scopes, grants = iam._graph(db, actor)
    for group in groups:
        scope = bindings.get(('fabric', group['id']))
        if not scope or not permits(db, project, roles_for(scopes, grants, scope), 'collect_multi_fabric'):
            raise WebUIError('WEBUI_COLLECTION_POLICY', '対象の全 Fabric で「収集・診断」と「複数 Fabric への収集」の許可が必要です。Project オーナーが「IAM と管理 → 基本ロール」で設定するか、対象を単一 Fabric にしてください。', 403)
