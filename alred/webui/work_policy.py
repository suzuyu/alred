"""Inherited, reauthenticated automatic WARN policy, separate from role ceilings."""

import json
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .. import work_policy as core
from .config import WebUIError
from .iam import ancestors, roles_for
from .role_policy import permits


def effective(db, scopes, ident):
    result, sources = None, []
    lifetime = dict(default_days=7, max_days=30)
    categories = {"health", "capability_unverified"}
    for scope in reversed(ancestors(scopes, ident)):
        if scopes[scope]["kind"] not in {"project", "infrastructure"}:
            continue
        row = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("work-policy:" + scope,)
        ).fetchone()
        saved = json.loads(row[0]) if row else None
        if saved and saved.get("schema_version") != core.SCHEMA_VERSION:
            raise WebUIError(
                "WEBUI_WORK_POLICY", "作業ポリシーの版を確認してください。", 409
            )
        if saved and saved.get("acceptance_categories") is not None:
            categories &= set(saved["acceptance_categories"])
        configured = saved.get("approval_lifetime") if saved else None
        if configured is not None:
            maximum = min(lifetime["max_days"], configured["max_days"])
            lifetime = dict(default_days=min(configured["default_days"], maximum), max_days=maximum)
        rules = saved.get("rules") if saved else None
        if rules is not None:
            try:
                core.normalize(
                    [
                        {k: r[k] for k in ("id", "phase", "roles", "reason")}
                        for r in rules
                    ]
                )
                if any(
                    not isinstance(r.get("profile_sha256"), str)
                    or len(r["profile_sha256"]) != 64
                    for r in rules
                ):
                    raise ValueError("saved rule version changed")
            except (TypeError, KeyError, ValueError) as exc:
                raise WebUIError(
                    "WEBUI_WORK_POLICY",
                    "WARN 許可規定の形式または profile 版が変わりました。管理者が設定を再確認してください。",
                    409,
                ) from exc
        if scopes[scope]["kind"] == "project":
            result = rules or []
        elif rules is not None:
            permitted = {core.revision(r) for r in rules}
            result = [r for r in result if core.revision(r) in permitted]
        sources.append(dict(scope_id=scope, name=scopes[scope]["name"], rules=rules))
    value = dict(schema_version=1, rules=result or [], sources=sources, approval_lifetime=lifetime, acceptance_categories=sorted(categories))
    return dict(value, revision=core.revision(value))


def view(iam, token, ident):
    with iam.store.transaction() as db:
        actor, failure = iam.store._session(db, token)
        if failure:
            raise failure
        scopes, grants, _, project, _, _ = iam._scope(db, actor, ident)
        value = effective(db, scopes, ident)
        row = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("work-policy:" + ident,)
        ).fetchone()
        local = json.loads(row[0]) if row else {}
        value.update(
            inherits=all(local.get(key) is None for key in (
                "rules", "approval_lifetime", "acceptance_categories"
            )),
            choices=core.choices(),
            editable=scopes[ident]["kind"] in {"project", "infrastructure"}
            and permits(
                db,
                project["id"],
                roles_for(scopes, grants, ident),
                "work_policy_manage",
            ),
        )
        return value


class ApprovalLifetime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_days: int = Field(ge=1, le=30)
    max_days: int = Field(ge=1, le=30)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    rules: list[dict] | None
    approval_lifetime: ApprovalLifetime | None = None
    acceptance_categories: list[str] | None = None
    current_password: SecretStr = Field(min_length=1, max_length=4096)
    reason: str = Field(min_length=1, max_length=500)


def update(iam, token, ident, body, ip):
    def operation(db, actor):
        scopes, grants, lineage, project, _, _ = iam._scope(db, actor, ident)
        if scopes[ident]["kind"] not in {"project", "infrastructure"} or not permits(
            db, project["id"], roles_for(scopes, grants, ident), "work_policy_manage"
        ):
            raise WebUIError(
                "WEBUI_IAM_FORBIDDEN", "対象の作業ポリシー設定権限が必要です。", 403
            )
        old = effective(db, scopes, ident)
        if old["revision"] != body.revision:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "作業ポリシーが更新されました。再取得してください。",
                409,
            )
        try:
            rules = core.normalize(body.rules) if body.rules is not None else None
        except ValueError as exc:
            raise WebUIError("WEBUI_WORK_POLICY", str(exc), 422) from exc
        if scopes[ident]["kind"] == "infrastructure" and rules is not None:
            parent = effective(db, scopes, scopes[ident]["parent"])
            if not {core.revision(r) for r in rules} <= {
                core.revision(r) for r in parent["rules"]
            }:
                raise WebUIError(
                    "WEBUI_WORK_POLICY",
                    "基盤では上位の許可項目を減らす設定だけ可能です。",
                    422,
                )
        previous = db.execute("SELECT value FROM metadata WHERE key=?", ("work-policy:" + ident,)).fetchone()
        document = json.loads(previous[0]) if previous else dict(schema_version=1)
        document["rules"] = rules
        if "approval_lifetime" in body.model_fields_set:
            configured = body.approval_lifetime.model_dump() if body.approval_lifetime else None
            if configured and configured["default_days"] > configured["max_days"]:
                raise WebUIError("WEBUI_WORK_POLICY", "既定期間は最大期間以下にしてください。", 422)
            if configured and scopes[ident]["kind"] == "infrastructure":
                parent = effective(db, scopes, scopes[ident]["parent"])["approval_lifetime"]
                if configured["max_days"] > parent["max_days"]:
                    raise WebUIError("WEBUI_WORK_POLICY", "基盤では上位の最大承認期間を延長できません。", 422)
            document["approval_lifetime"] = configured
        if "acceptance_categories" in body.model_fields_set:
            categories = body.acceptance_categories
            allowed = {"health", "capability_unverified"}
            if scopes[ident]["kind"] == "infrastructure":
                allowed &= set(effective(db, scopes, scopes[ident]["parent"])["acceptance_categories"])
            if categories is not None and not set(categories) <= allowed:
                raise WebUIError("WEBUI_WORK_POLICY", "上位で許可された警告種別を選択してください。", 422)
            document["acceptance_categories"] = categories
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("work-policy:" + ident, json.dumps(document)))
        value = effective(db, scopes, ident)
        return value, dict(scope=ident, before=old, after=value)

    return iam.store._admin_mutation(
        token,
        body.current_password.get_secret_value(),
        body.reason,
        ip,
        "iam.work-policy",
        operation,
        authorize=lambda db, t, a: iam.store._session(db, t),
    )


def register_routes(app, iam, token, session, peer, management_reply):
    from fastapi import Request

    @app.get("/api/v1/iam/scopes/{scope_id}/work-policy")
    def get(scope_id: str, request: Request):
        return view(iam, token(request), scope_id)

    @app.post("/api/v1/iam/scopes/{scope_id}/work-policy")
    def post(scope_id: str, body: Body, request: Request):
        session(request)
        return management_reply(
            update(iam, token(request), scope_id, body, peer(request))
        )
