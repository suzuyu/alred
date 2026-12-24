"""Admin-only registry. Compare the observed revision again after a network wait."""

import hashlib
import json
import secrets
from typing import Literal
from fastapi import Header, Request
from pydantic import Field, SecretStr, ValidationError
from starlette.responses import JSONResponse
from . import ai_keys, ai_provider, ai_wait, ai_preferences
from .ai_profiles import (
    Audience,
    Capability,
    LOCAL_DEFAULT,
    Endpoint,
    ID,
    Limits,
    Model,
    Proof,
    Route,
    Strict,
)
from .ai_store import denied
from .config import WebUIError


class Confirm(Strict):
    current_password: SecretStr = Field(min_length=1, max_length=128)


class HttpConfirmation(Strict):
    no_internet: bool
    plaintext_risk: bool


def confirm_http(server, confirmation):
    if server.standard_http:
        if (
            not confirmation
            or not confirmation.no_internet
            or not confirmation.plaintext_risk
        ):
            denied("AI_ROUTE_UNVERIFIED", 409)
        return dict(
            http_usage="standard", confirmation_version=1, **confirmation.model_dump()
        )
    if confirmation is not None:
        denied("AI_INVALID_INPUT", 422)
    return {}


class Activate(Confirm):
    cloud_confirmed: bool = False
    http_confirmation: HttpConfirmation | None = None
    provider_revision: int = Field(ge=1)
    test_id: ID
    route_confirmed: bool
    retention_confirmed: bool
    result_confirmed: bool
    attachment: Proof | None = None


class Policy(Confirm):
    history: ai_preferences.HistoryLimits | None = None
    auto_save: bool | None = None
    planning: bool | None = None
    chat: bool
    mcp: bool
    pat_days: Literal[0, 7, 30, 90, 180, 365]
    budget: int = Field(ge=0, le=10**15)
    limits: Limits


class Group(Confirm):
    id: ID | None = None
    name: str = Field(min_length=1, max_length=64)
    members: list[ID] = Field(max_length=100)


class InitialCredential(Strict):
    use: Literal["virtual", "bearer"]
    value: SecretStr = Field(min_length=1, max_length=4096)
    expires: float


class ProviderInput(Confirm):
    time_revision: int = Field(default=0, ge=0)
    time_only: bool = False
    http_confirmation: HttpConfirmation | None = None
    id: ID | None = None
    config: Route
    credential: InitialCredential | None = None


class ModelInput(Confirm):
    id: ID | None = None
    provider: ID
    config: Capability


class Secret(Confirm):
    value: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    expires: float | None = None
    use: Literal["virtual", "bearer", "revoke"]


class State(Confirm):
    action: Literal["verify", "enable", "disable", "delete"]
    evidence: Proof | None = None


def admin(actor):
    if not actor["system_admin"]:
        denied("WEBUI_ADMIN_REQUIRED")


def match(raw, revision):
    if raw not in (str(revision), f'"{revision}"'):
        denied("AI_STALE", 409)


def new_id():
    return secrets.token_hex(16)


class Changes:
    def __init__(self, jobs, session, peer, set_session):
        self.jobs, self.store, self.session, self.peer, self.set_session = (
            jobs,
            jobs.store,
            session,
            peer,
            set_session,
        )

    def run(self, request, body, action, operation, *, system=True):
        self.session(request)
        store = self.store
        token = request.cookies.get("alred_session", "")

        def authenticate(db, token, action):
            return store._session(db, token)

        def apply(db, actor):
            try:
                from .ai_usage import note

                result = operation(db, actor)
                note(
                    db,
                    actor["user_id"],
                    store.clock(),
                    action,
                    "success",
                    metadata=result[1],
                )
                return result
            except ValidationError:
                denied("AI_INVALID_INPUT", 422)

        cookie, data = store._admin_mutation(
            token,
            body.current_password.get_secret_value(),
            "ai-management",
            self.peer(request),
            "ai." + action,
            apply,
            None if system else authenticate,
        )
        reply = JSONResponse(
            dict(
                **data,
                user=store.user_info(store.session(cookie)),
                csrf_token=store.csrf(cookie),
            )
        )
        self.set_session(reply, cookie)
        return reply


def record(db, kind, ident, revision=None):
    if kind == "provider":
        row = db.execute("SELECT * FROM ai_provider WHERE id=?", (ident,)).fetchone()
    else:
        row = db.execute("SELECT * FROM ai_model WHERE id=?", (ident,)).fetchone()
    if not row:
        denied("AI_NOT_FOUND", 404)
    if revision is not None:
        match(revision, row["revision"])
    return row


def profile(row, kind):
    try:
        return (Endpoint if kind == "provider" else Model).model_validate_json(
            row["config"]
        )
    except ValidationError:
        denied("AI_MODEL_INVALID", 409)


def check_ids(db, audience: Audience):
    for values, table in [
        (audience.users, "users"),
        (audience.projects, "project"),
        (audience.groups, "group"),
    ]:
        query = {
            "users": "SELECT 1 FROM users WHERE id=? AND enabled=1",
            "project": "SELECT 1 FROM project_identities WHERE scope_id=?",
            "group": "SELECT 1 FROM ai_group WHERE id=?",
        }[table]
        if len(set(values)) != len(values) or any(
            not db.execute(query, (v,)).fetchone() for v in values
        ):
            denied("AI_INVALID_INPUT", 422)


def cloud_estimate(model, model_revision, provider_revision, policy_revision):
    calls = 2 if model.tools else 1
    return dict(
        model_revision=model_revision,
        provider_revision=provider_revision,
        policy_revision=policy_revision,
        calls=calls,
        max_tokens=calls * model.maximum,
        max_cost=calls * model.max_cost,
    )


def diagnostic(db, now, row, model, provider_revision, policy, *, cloud):
    """Only the latest successful attempt on the exact reviewed revisions."""
    if (
        not provider_revision
        or row["enabled"]
        or not model.last_test
        or not policy["chat"]
    ):
        return None
    test = db.execute(
        """SELECT at,subject,detail FROM ai_activity
           WHERE id=? AND model=? AND provider=? AND operation='model.test'
           AND channel='management' AND outcome='success' AND at BETWEEN ? AND ?""",
        (model.last_test, row["id"], row["provider"], now - 90 * 86400, now),
    ).fetchone()
    if not test:
        return None
    detail = json.loads(test["detail"])
    if detail.get("scenario", "activation") != "activation":
        return None
    expected = dict(
        provider_revision=provider_revision,
        model_revision=row["revision"],
        policy_revision=policy["revision"],
        version=model.version,
        tool_requested=model.tools,
        structured=model.structured,
        tools=int(model.tools),
        calls=2 if model.tools else 1,
    )
    if any(detail.get(k) != v for k, v in expected.items()):
        return None
    proof = {}
    if cloud:
        # Starting a test increments the model revision once to invalidate prior evidence.
        estimate = cloud_estimate(
            model, row["revision"] - 1, provider_revision, policy["revision"]
        )
        if (
            detail.get("cloud_test") != estimate
            or detail.get("cloud_confirmed") is not True
        ):
            return None
        proof = dict(cloud_test=estimate, cloud_confirmed=True)
    return dict(
        **proof,
        id=model.last_test,
        at=test["at"],
        tester=test["subject"],
        calls=detail["calls"],
        tools=model.tools,
        structured=model.structured,
        policy_revision=policy["revision"],
    )


def registry(db, store):
    entries = []
    policy = db.execute("SELECT chat,revision FROM ai_settings").fetchone()
    revisions = {}
    cloud_ids = set()
    available = None
    for kind, query in (
        ("provider", "SELECT * FROM ai_provider ORDER BY id"),
        ("model", "SELECT * FROM ai_model ORDER BY id"),
    ):
        for row in db.execute(query):
            item = dict(row)
            item["type"] = kind
            try:
                obj = profile(row, kind)
            except WebUIError:
                item.update(config=None, state="legacy")
                if kind == "provider" and blocked_http(row):
                    item["state"] = "blocked_http"
            else:
                if kind == "provider":
                    obj, item["time_revision"] = ai_wait.policy(db, row["id"], obj)
                item.update(
                    config=obj.model_dump(),
                    state="enabled"
                    if row["enabled"]
                    else "verified"
                    if obj.verified
                    else "draft",
                )
                if kind == "provider" and obj.cloud:
                    cloud_ids.add(row["id"])
                if kind == "model":
                    pid = row["provider"]
                    if pid in cloud_ids and pid in revisions and not row["enabled"]:
                        if available is None:
                            available = ai_provider.remaining_budget(db)
                        item["remaining_budget"] = available
                        item["cloud_test"] = cloud_estimate(
                            obj, row["revision"], revisions[pid], policy["revision"]
                        )
                    item["diagnostic"] = diagnostic(
                        db,
                        store.clock(),
                        row,
                        obj,
                        revisions.get(row["provider"]),
                        policy,
                        cloud=pid in cloud_ids,
                    )
            if kind == "provider":
                secret = db.execute(
                    "SELECT id,updated,expires,actor FROM ai_secret WHERE provider=?",
                    (row["id"],),
                ).fetchone()
                item["credential"] = (
                    dict(secret, expired=secret["expires"] <= store.clock())
                    if secret
                    else None
                )
                cfg = item["config"]
                if cfg and (
                    cfg["credential_kind"] == "none"
                    or (
                        secret
                        and secret["id"] == cfg["key_ref"]
                        and not item["credential"]["expired"]
                    )
                ):
                    revisions[row["id"]] = row["revision"]
                item["dependents"] = db.execute(
                    "SELECT count(*) FROM ai_model WHERE provider=?", (row["id"],)
                ).fetchone()[0]
            entries.append(item)
    return entries


def blocked_http(row):
    try:
        config = json.loads(row["config"])
    except ValueError:
        return False
    return isinstance(config, dict) and config.get("scheme") == "http"


def stop_invalid_http(db, row, *, revoke=False):
    # Keep the rejected address and provenance for correction. Never use it to connect.
    config = json.loads(row["config"])
    config.update(
        verified=False, checked_at=None, evidence=None, candidates=[], contexts={}
    )
    config.pop("revisions", None)
    if revoke:
        db.execute("DELETE FROM ai_secret WHERE provider=?", (row["id"],))
        config["key_ref"] = None
    db.execute(
        "UPDATE ai_provider SET enabled=0,revision=revision+1,config=? WHERE id=?",
        (json.dumps(config), row["id"]),
    )
    invalidate_models(db, row["id"])


def invalidate_models(db, provider):
    db.execute(
        """UPDATE ai_model SET enabled=0,revision=revision+1,
       config=json_set(config,'$.verified',json('false'),'$.evidence',NULL,
                       '$.last_test',NULL) WHERE provider=?""",
        (provider,),
    )


def write(db, kind, ident, config, enabled=False):
    if kind == "provider":
        db.execute(
            "UPDATE ai_provider SET enabled=?,revision=revision+1,config=? WHERE id=?",
            (enabled, config.model_dump_json(), ident),
        )
        if not enabled:
            invalidate_models(db, ident)
    else:
        db.execute(
            "UPDATE ai_model SET enabled=?,revision=revision+1,config=? WHERE id=?",
            (enabled, config.model_dump_json(), ident),
        )


def operational_edit(db, kind, row, old, submitted, allowed, **confirmation):
    # Copy only validated editable fields onto the server-owned evidence.
    values = submitted.model_dump()
    if any(
        getattr(submitted, k) != getattr(old, k)
        for k in type(submitted).model_fields
        if k not in allowed
    ):
        return None
    ident = row["id"]
    scope = {kind: ident}
    before = ai_preferences.routes(db, **scope)
    updated = type(old).model_validate({**old.model_dump(), **values})
    if kind == "provider":
        ai_wait.clear_policy(db, ident)
        db.execute(
            "UPDATE ai_provider SET revision=revision+1,config=? WHERE id=?",
            (updated.model_dump_json(), ident),
        )
    else:
        write(db, kind, ident, updated, bool(row["enabled"]))
    ai_preferences.carry(db, before, **scope)
    return {"id": ident}, {
        "id": ident,
        "operation": "preferences",
        "revision": row["revision"] + 1,
        "provider": ident if kind == "provider" else row["provider"],
        "changed": sorted(
            k for k in allowed if getattr(old, k) != getattr(submitted, k)
        ),
        **confirmation,
    }


def save_profile(db, body, revision, store, actor):
    config = body.config
    check_ids(db, config.audience)
    config.limits.check_users(db)
    ident = body.id or new_id()
    kind = "provider" if isinstance(body, ProviderInput) else "model"
    if body.id:
        row = record(db, kind, ident, revision)
    else:
        match(revision, 0)
    confirmation = {}
    if kind == "provider":
        confirmation = confirm_http(config, body.http_confirmation)
        if db.execute(
            "SELECT 1 FROM ai_provider WHERE json_extract(config,'$.label')=? AND id<>?",
            (config.label, ident),
        ).fetchone():
            denied("AI_DUPLICATE", 409)
        server = Endpoint(**config.model_dump())
        key = body.credential
        if key and (body.id or key.use != server.credential_kind):
            denied("AI_INVALID_INPUT", 422)
        if not body.id and (body.time_only or body.time_revision):
            denied("AI_INVALID_INPUT", 422)
        if body.id:
            old = json.loads(row["config"])
            # An omitted field must not silently opt a pinned endpoint into DNS.
            if old.get("ip") is not None and "ip" not in config.model_fields_set:
                denied("AI_INVALID_INPUT", 422)
            try:
                before = Endpoint.model_validate(old)
            except ValidationError:
                # Invalid legacy endpoints still require a full repair.
                before = None
            if before is not None:
                before, version = ai_wait.policy(db, ident, before)
                if version != body.time_revision:
                    denied("AI_STALE", 409)
                fields = set(Route.model_fields) - {
                    "timeout",
                    "max_timeout",
                    "allow_extension",
                }
                unchanged = all(
                    getattr(before, k) == getattr(server, k) for k in fields
                )
                times = (before.timeout, before.ceiling, before.allow_extension)
                if unchanged and (
                    body.time_only
                    or times != (server.timeout, server.ceiling, server.allow_extension)
                ):
                    timing = ai_wait.save_policy(db, ident, server, version)
                    return {"id": ident, "time_revision": timing["revision"]}, {
                        "id": ident,
                        "provider": ident,
                        "operation": "timing",
                        "timing": timing,
                        **confirmation,
                    }
            if body.time_only:
                denied("AI_STALE", 409)
            if before is not None:
                kept = operational_edit(
                    db,
                    kind,
                    row,
                    before,
                    config,
                    {
                        "label",
                        "limits",
                        "audience",
                        "timeout",
                        "max_timeout",
                        "allow_extension",
                    },
                    **confirmation,
                )
                if kept:
                    return kept
            ai_wait.clear_policy(db, ident)
            if old.get(
                "http_usage", "synthetic" if old.get("scheme") == "http" else None
            ) != server.http_usage or any(
                old.get(k, "https" if k == "scheme" else None) != getattr(server, k)
                for k in (
                    "host",
                    "ip",
                    "port",
                    "kind",
                    "deployment",
                    "upstream",
                    "scheme",
                    "credential_kind",
                )
            ):
                db.execute("DELETE FROM ai_secret WHERE provider=?", (ident,))
            else:
                server.key_ref = old.get("key_ref")
            write(db, kind, ident, server)
        else:
            db.execute(
                "INSERT INTO ai_provider VALUES(?,1,0,?)",
                (ident, server.model_dump_json()),
            )
            if key:
                server.key_ref = ai_keys.write_credential(
                    store,
                    db,
                    actor["user_id"],
                    ident,
                    server,
                    key.value.get_secret_value(),
                    key.expires,
                )
                db.execute(
                    "UPDATE ai_provider SET config=? WHERE id=?",
                    (server.model_dump_json(), ident),
                )
                store.audit(db, actor["user_id"], "ai.secret.change", "success", ident)
    else:
        parent = record(db, "provider", body.provider)
        server = profile(parent, "provider")
        if body.id:
            if row["provider"] != body.provider:
                denied()
            # Older clients may not round-trip newly introduced options.
            old = profile(row, "model")
            for field in {
                "output",
                "input_limit",
                "reasoning_effort",
                "prices",
                "price_version",
            } - config.model_fields_set:
                setattr(config, field, getattr(old, field))
            if config.prices:
                config.rate = config.prices.flat_ceiling
            changed = old.prices != config.prices or old.rate != config.rate
            if changed and config.price_version == old.price_version:
                config.price_version = "auto"
        elif "output" not in config.model_fields_set:
            config.output = min(LOCAL_DEFAULT, config.context - config.input_limit)
        if config.price_version == "auto":
            config.price_version = "price-" + secrets.token_hex(8)
        config.check(server)
        if db.execute(
            """SELECT 1 FROM ai_model WHERE provider=? AND json_extract(config,'$.name')=?
            AND json_extract(config,'$.version')=? AND id<>?""",
            (body.provider, config.name, config.version, ident),
        ).fetchone():
            denied("AI_DUPLICATE", 409)
        model = Model(**config.model_dump())
        if body.id:
            kept = operational_edit(
                db,
                kind,
                row,
                old,
                config,
                {"limits", "audience", "output", "prices", "rate", "price_version"},
            )
            if kept:
                return kept
            write(db, kind, ident, model)
        else:
            db.execute(
                "INSERT INTO ai_model VALUES(?,?,1,0,?)",
                (ident, body.provider, model.model_dump_json()),
            )
    return {"id": ident}, {
        "id": ident,
        "scheme": server.scheme,
        "provider": ident if kind == "provider" else body.provider,
        "operation": "update" if body.id else "create",
        "revision": row["revision"] + 1 if body.id else 1,
        **confirmation,
    }


def change_state(store, db, kind, ident, revision, body):
    row = record(db, kind, ident, revision)
    action = body.action
    if action == "delete":
        if row["enabled"]:
            denied("AI_BUSY", 409)
        if kind == "provider":
            if db.execute(
                "SELECT 1 FROM ai_model WHERE provider=?", (ident,)
            ).fetchone():
                denied("AI_BUSY", 409)
            ai_wait.clear_policy(db, ident)
            db.execute("DELETE FROM ai_provider WHERE id=?", (ident,))
        else:
            if db.execute(
                """SELECT 1 FROM ai_conversation WHERE model=? UNION ALL
                   SELECT 1 FROM ai_saved WHERE model=? UNION ALL
                   SELECT 1 FROM ai_policy,json_each(permissions) WHERE value=?""",
                (ident, ident, "model:" + ident),
            ).fetchone():
                denied("AI_BUSY", 409)
            db.execute("DELETE FROM ai_model WHERE id=?", (ident,))
    else:
        try:
            cfg = profile(row, kind)
        except WebUIError:
            if kind != "provider" or action != "disable" or not blocked_http(row):
                raise
            stop_invalid_http(db, row)
            return {"id": ident}, {"id": ident, "operation": action}
        if action == "disable":
            cfg.verified = False
            cfg.evidence = None
            if kind == "provider":
                cfg.checked_at = None
                cfg.candidates = []
                cfg.contexts = {}
                cfg.revisions = {}
            else:
                cfg.last_test = None
        else:
            pid = ident if kind == "provider" else row["provider"]
            parent = record(db, "provider", pid)
            server = profile(parent, "provider")
            if server.standard_http:
                denied("AI_ROUTE_UNVERIFIED", 409)
            ai_keys.read_credential(store, db, pid, server)
            if not server.ready() or not server.checked_at or row["enabled"]:
                denied("AI_ROUTE_UNVERIFIED", 409)
            if kind == "model":
                cfg.check(server)
                if (
                    not cfg.purposes
                    or cfg.name not in server.candidates
                    or not parent["enabled"]
                    or not server.verified
                ):
                    denied("AI_MODEL_UNAVAILABLE", 409)
            if action == "verify":
                if not body.evidence:
                    denied("AI_ROUTE_UNVERIFIED", 422)
                cfg.evidence = body.evidence
                cfg.verified = True
            elif not cfg.verified or not cfg.evidence:
                denied("AI_ROUTE_UNVERIFIED", 409)
        write(db, kind, ident, cfg, action == "enable")
    return {"id": ident}, {"id": ident, "operation": action, "evidence": body.evidence}


def digest(data):
    canonical = json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def activate(store, db, actor, ident, revision, body):
    from .backup_maintenance import active

    if not (
        body.route_confirmed and body.retention_confirmed and body.result_confirmed
    ):
        denied("AI_INVALID_INPUT", 422)
    row = record(db, "model", ident, revision)
    pid = row["provider"]
    parent = record(db, "provider", pid, str(body.provider_revision))
    server = profile(parent, "provider")
    model = profile(row, "model")
    confirmation = confirm_http(server, body.http_confirmation)
    if server.standard_http and not model.free:
        denied("AI_MODEL_UNAVAILABLE", 409)
    if (
        active(store)
        or server.cloud != body.cloud_confirmed
        or not server.ready()
        or not server.checked_at
        or (parent["enabled"] and not (server.verified and server.evidence))
    ):
        denied("AI_ROUTE_UNVERIFIED", 409)
    if not model.purposes or model.name not in server.candidates:
        denied("AI_MODEL_UNAVAILABLE", 409)
    model.check(server)
    ai_keys.read_credential(store, db, pid, server)
    policy = db.execute("SELECT chat,revision FROM ai_settings").fetchone()
    now = store.clock()
    test = diagnostic(
        db, now, row, model, parent["revision"], policy, cloud=server.cloud
    )
    if not test or test["id"] != body.test_id:
        denied("AI_STALE", 409)

    if server.cloud:
        confirmation.update(cloud_confirmed=body.cloud_confirmed)
    review = dict(
        version=1,
        provider=pid,
        provider_revision=parent["revision"],
        model=ident,
        model_revision=row["revision"],
        configuration=digest(
            [server.model_dump(mode="json"), model.model_dump(mode="json")]
        ),
        scheme=server.scheme,
        credential_kind=server.credential_kind,
        checked_at=server.checked_at,
        candidate_matched=True,
        isolated=server.isolated,
        fixed_route=server.fixed_route,
        retention=server.retention,
        test=test,
        approved_by=actor["user_id"],
        approved_at=now,
        route_confirmed=body.route_confirmed,
        retention_confirmed=body.retention_confirmed,
        result_confirmed=body.result_confirmed,
        attachment=body.attachment,
        provider_activated=not parent["enabled"],
        **confirmation,
    )
    evidence = digest(review)
    if not parent["enabled"]:
        server.verified = True
        server.evidence = evidence
        write(db, "provider", pid, server, True)
    model.verified = True
    model.evidence = evidence
    write(db, "model", ident, model, True)
    return {"id": ident, "evidence": evidence}, {
        "id": ident,
        "provider": pid,
        "operation": "activate",
        "scheme": server.scheme,
        "review": review,
        "evidence": evidence,
    }


def install(app, changes):
    from . import ai_diagnostics

    ai_diagnostics.install(app, changes)
    store = changes.store
    base = "/api/v1/ai"

    @app.get(base + "/providers")
    def providers(request: Request) -> dict:
        admin(changes.session(request))
        with store.read_snapshot() as db:
            return {"items": registry(db, store)}

    @app.post(base + "/providers")
    def save_provider(request: Request, body: ProviderInput, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "provider.save",
            lambda db, a: save_profile(db, body, if_match, store, a),
        )

    @app.post(base + "/models")
    def save_model(request: Request, body: ModelInput, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "model.save",
            lambda db, a: save_profile(db, body, if_match, store, a),
        )

    @app.post(base + "/models/{ident}/activate")
    def activate_model(
        request: Request, ident: ID, body: Activate, if_match: str = Header()
    ):
        return changes.run(
            request,
            body,
            "model.activate",
            lambda db, a: activate(store, db, a, ident, if_match, body),
        )

    @app.post(base + "/providers/{ident}/state")
    def server_state(
        request: Request, ident: ID, body: State, if_match: str = Header()
    ):
        return changes.run(
            request,
            body,
            "provider.state",
            lambda db, a: change_state(store, db, "provider", ident, if_match, body),
        )

    @app.post(base + "/models/{ident}/state")
    def model_state(request: Request, ident: ID, body: State, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "model.state",
            lambda db, a: change_state(store, db, "model", ident, if_match, body),
        )

    @app.post(base + "/providers/{ident}/secret")
    def secret(request: Request, ident: ID, body: Secret, if_match: str = Header()):
        def apply(db, a):
            row = record(db, "provider", ident, if_match)
            try:
                server = profile(row, "provider")
            except WebUIError:
                if body.use != "revoke" or not blocked_http(row):
                    raise
                stop_invalid_http(db, row, revoke=True)
                return {"secret_ref": None}, {"id": ident, "use": body.use}
            if body.use == "revoke":
                db.execute("DELETE FROM ai_secret WHERE provider=?", (ident,))
                server.key_ref = None
            else:
                if (
                    not body.value
                    or not body.expires
                    or body.use != server.credential_kind
                ):
                    denied("AI_INVALID_INPUT", 422)
                server.key_ref = ai_keys.write_credential(
                    store,
                    db,
                    a["user_id"],
                    ident,
                    server,
                    body.value.get_secret_value(),
                    body.expires,
                )
            server.verified = False
            server.checked_at = None
            server.evidence = None
            server.candidates = []
            server.contexts = {}
            server.revisions = {}
            write(db, "provider", ident, server)
            return {"secret_ref": server.key_ref}, {"id": ident, "use": body.use}

        return changes.run(request, body, "secret.change", apply)

    @app.post(base + "/providers/{ident}/probe")
    def probe(request: Request, ident: ID, body: Confirm, if_match: str = Header()):
        from .ai_usage import note
        from .backup_maintenance import active

        def prepare(db, a):
            row = record(db, "provider", ident, if_match)
            cfg = profile(row, "provider")
            if row["enabled"] or not cfg.ready() or active(store):
                denied("AI_ROUTE_UNVERIFIED", 409)
            ai_keys.read_credential(store, db, ident, cfg)
            if cfg.checked_at or cfg.verified:
                cfg.checked_at = cfg.evidence = None
                cfg.candidates = []
                cfg.contexts = {}
                cfg.revisions = {}
                cfg.verified = False
                write(db, "provider", ident, cfg)
            return {
                "revision": record(db, "provider", ident)["revision"],
                "scheme": cfg.scheme,
            }, {
                "id": ident,
                "scheme": cfg.scheme,
                "provider": ident,
            }

        response = changes.run(request, body, "probe.start", prepare)
        # Always return the rotated cookie, even on transport failure.
        actor = json.loads(response.body)["user"]["id"]

        if_match = str(json.loads(response.body)["revision"])
        from http.cookies import SimpleCookie

        cookie = SimpleCookie(response.headers["set-cookie"])["alred_session"].value

        def check():
            admin(store.session(cookie))
            if active(store):
                denied()
            with store.read_snapshot() as db:
                cfg = profile(record(db, "provider", ident, if_match), "provider")
                if not db.execute(
                    "SELECT 1 FROM users WHERE id=? AND enabled=1 AND system_admin=1",
                    (actor,),
                ).fetchone():
                    denied()
                return cfg, ai_keys.read_credential(store, db, ident, cfg)

        try:
            server, secret_value = check()
            names, clipped, contexts = ai_provider.probe(server, secret_value, check)
            check()
            with store.transaction() as db:
                record(db, "provider", ident, if_match)
                server.checked_at = store.clock()
                server.verified = False
                server.evidence = None
                server.candidates = names
                server.contexts = contexts
                write(db, "provider", ident, server)
                detail = dict(provider=ident, scheme=server.scheme, count=len(names))
                store.audit(db, actor, "ai.probe", "success", json.dumps(detail))
                note(db, actor, store.clock(), "probe", "success", metadata=detail)
            data = dict(candidates=names, truncated=clipped, contexts=contexts)
        except WebUIError as exc:
            with store.transaction() as db:
                detail = dict(
                    provider=ident,
                    scheme=json.loads(response.body)["scheme"],
                    operation=exc.code,
                )
                store.audit(db, actor, "ai.probe", "failed", json.dumps(detail))
                note(db, actor, store.clock(), "probe", "failed", metadata=detail)
            data = dict(error=exc.code)
        updated = JSONResponse(dict(**json.loads(response.body), **data))
        updated.headers["set-cookie"] = response.headers["set-cookie"]
        return updated
