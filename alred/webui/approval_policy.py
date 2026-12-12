"""Optional separation of planner and approver, strengthened by inheritance."""

import json

from ..collection_catalog import encoded, sha
from .config import WebUIError
from .iam import ancestors


def effective(db, scopes, ident):
    lineage = ancestors(scopes, ident)
    if not lineage:
        raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "対象範囲がありません。", 404)
    sources = []
    for scope in reversed(lineage):
        if scopes[scope]["kind"] not in {"project", "infrastructure"}:
            continue
        saved = db.execute("SELECT value FROM metadata WHERE key=?", ("approval-policy:" + scope,)).fetchone()
        value = json.loads(saved[0]) if saved else False
        if type(value) is not bool:
            raise WebUIError("WEBUI_APPROVAL_POLICY", "承認設定の形式が不正です。管理者に確認してください。", 409)
        sources.append(dict(scope_id=scope, name=scopes[scope]["name"], kind=scopes[scope]["kind"], require_separate_approver=value))
    return dict(
        sources=sources,
        revision=sha(encoded(sources)),
        require_separate_approver=any(s["require_separate_approver"] for s in sources),
    )


def view(iam, token, ident):
    with iam.store.transaction() as db:
        actor, failure = iam.store._session(db, token)
        if failure:
            raise failure
        scopes, _, _, _, owns, _ = iam._scope(db, actor, ident)
        result = effective(db, scopes, ident)
        result.update(editable=owns and scopes[ident]["kind"] in {"project", "infrastructure"}, scope_id=ident)
        return result


def update(iam, token, ident, body, ip):
    def operation(db, actor):
        scopes, _, _, project, _, _ = iam._scope(db, actor, ident, write=True)
        if scopes[ident]["kind"] not in {"project", "infrastructure"}:
            raise WebUIError("WEBUI_APPROVAL_POLICY", "Project または基盤で設定してください。", 422)
        before = effective(db, scopes, ident)
        if before["revision"] != body.policy_revision:
            raise WebUIError("WEBUI_CONFLICT", "承認設定が更新されています。再取得してください。", 409)
        db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("approval-policy:" + ident, json.dumps(body.require_separate_approver)))
        db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (project["id"],))
        after = effective(db, scopes, ident)
        return after, dict(scope_id=ident, before=before, after=after)

    return iam.store._admin_mutation(token, body.current_password, body.reason, ip, "iam.approval-policy", operation, authorize=iam._authorize(ident))


def require(db, scopes, ident, *, planner, approver):
    policy = effective(db, scopes, ident)
    if policy["require_separate_approver"] and planner == approver:
        raise WebUIError("WEBUI_APPROVAL_SEPARATION", "この範囲では別担当者の承認が必要です。承認権限を持つ別の利用者へ依頼してください。", 403)
    return policy
