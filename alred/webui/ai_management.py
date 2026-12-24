"""System configuration and explicit project-owner delegation for AI."""

import json
import secrets
from typing import Literal
from fastapi import Header, Request
from pydantic import Field
from . import ai_keys, ai_registry, ai_preferences
from .ai_profiles import (
    Audience,
    ID,
    Proof,
    Limits,
    Strict,
    http_grant,
    cloud_grant,
    health_cap,
    health_limits,
    health_marker,
    survey_marker,
    survey_cap,
)
from .ai_registry import Confirm, Policy, Group, check_ids, match, admin, new_id
from .ai_store import denied
from .ai_subject import subject, grant_deadline
from .ai_tokens import TOOLS
from .config import WebUIError
from .iam import ancestors, roles_for
from .saved_results import SavedResults


class HttpApproval(Strict):
    model: ID
    provider_revision: int = Field(ge=1)
    model_revision: int = Field(ge=1)


class HealthApproval(HttpApproval):
    level: int = Field(ge=1, le=4)
    diagnostics: bool = False
    sanitized_evidence: bool = False
    policy_revision: int = Field(ge=1)


class SurveyApproval(HttpApproval):
    policy_revision: int = Field(ge=1)


class Grant(Confirm):
    survey_access: list[SurveyApproval] = Field(default_factory=list, max_length=100)
    health_access: list[HealthApproval] = Field(default_factory=list, max_length=100)
    non_expiring: bool = False
    cloud_questions: list[HttpApproval] = Field(default_factory=list, max_length=100)
    http_standard: list[HttpApproval] = Field(default_factory=list, max_length=100)
    subject: ID
    scope: ID
    expires: float | None = None
    local: bool = False
    cloud: bool = False
    free: bool = False
    manual: bool = False
    tools: list[Literal["scope_list", "health_list", "health_rows"]] = Field(
        default_factory=list, max_length=3
    )
    models: list[ID] = Field(default_factory=list, max_length=100)
    synthetic: list[ID] = Field(default_factory=list, max_length=100)
    revoke: bool = False


class RegisterGeneration(Confirm):
    job: ID
    generation: Proof
    remove: bool = False


def is_owner(jobs, db, user, p):
    scopes, grants = jobs.iam._graph(db, user)
    return scopes.get(p, {}).get("kind") == "project" and "owner" in roles_for(
        scopes, grants, p
    )


def auto_save(db):
    return bool(
        db.execute(
            "SELECT 1 FROM metadata WHERE key='ai_auto_save' AND value='1'"
        ).fetchone()
    )


def policy_view(db, store):
    cfg = dict(db.execute("SELECT * FROM ai_settings").fetchone())
    limits, kid = db.execute("SELECT limits,key_id FROM ai_control").fetchone()
    return dict(
        **cfg,
        history=ai_preferences.history_limits(db).model_dump(),
        save_configured=bool(
            db.execute("SELECT 1 FROM metadata WHERE key='ai_auto_save'").fetchone()
        ),
        auto_save=auto_save(db),
        planning=ai_preferences.planning_enabled(db),
        limits=Limits.model_validate_json(limits).model_dump(),
        has_key=bool(kid),
        active_tokens=[
            dict(row)
            for row in db.execute(
                "SELECT kind,expires-issued ttl,count(*) n FROM ai_token WHERE revoked IS NULL AND expires>? GROUP BY kind,ttl",
                (store.clock(),),
            )
        ],
        groups=[
            dict(id=g, name=n, members=json.loads(m), revision=r)
            for g, n, m, r in db.execute("SELECT * FROM ai_group ORDER BY name")
        ],
        users=[
            dict(x)
            for x in db.execute(
                "SELECT id,username FROM users WHERE enabled=1 ORDER BY username"
            )
        ],
        projects=[r[0] for r in db.execute("SELECT scope_id FROM project_identities")],
    )


def policy_edit(store, db, body, revision):
    match(revision, db.execute("SELECT revision FROM ai_settings").fetchone()[0])
    keep = db.execute("SELECT chat FROM ai_settings").fetchone()[0] == body.chat
    before = ai_preferences.routes(db) if keep else {}
    if body.history is not None:
        db.execute(
            "INSERT OR REPLACE INTO metadata VALUES('ai_history_limits',?)",
            (body.history.model_dump_json(),),
        )
    if body.planning is not None:
        db.execute(
            "INSERT OR REPLACE INTO metadata VALUES('ai_planning',?)",
            (str(int(body.planning)),),
        )
    if body.auto_save is not None:
        db.execute(
            "INSERT OR REPLACE INTO metadata VALUES('ai_auto_save',?)",
            (str(int(body.auto_save)),),
        )
    body.limits.check_users(db)
    if "inherit" in body.limits.model_dump().values():
        denied("AI_INVALID_INPUT", 422)
    if body.chat or body.mcp:
        ai_keys.initialize(store, db)
    db.execute(
        "UPDATE ai_settings SET revision=revision+1,chat=?,mcp=?,pat_days=?,budget=?",
        (body.chat, body.mcp, body.pat_days, body.budget),
    )
    db.execute("UPDATE ai_control SET limits=?", (body.limits.model_dump_json(),))
    if keep:
        ai_preferences.carry(db, before)
    return {}, dict(
        history=ai_preferences.history_limits(db).model_dump(),
        auto_save=auto_save(db),
        planning=ai_preferences.planning_enabled(db),
        chat=body.chat,
        mcp=body.mcp,
        pat_days=body.pat_days,
        budget=body.budget,
        limits=body.limits.model_dump(),
    )


def change_group(db, body, revision):
    if (
        not body.name.isprintable()
        or not body.name.strip()
        or db.execute(
            "SELECT 1 FROM ai_group WHERE name=? AND id<>?", (body.name, body.id or "")
        ).fetchone()
    ):
        denied("AI_INVALID_INPUT", 422)
    if body.members:
        check_ids(db, Audience(mode="selected", users=body.members))
    ident = body.id or new_id()
    current = db.execute(
        "SELECT revision FROM ai_group WHERE id=?", (ident,)
    ).fetchone()
    if bool(body.id) != bool(current):
        denied("AI_NOT_FOUND", 404)
    match(revision, current[0] if current else 0)
    before = ai_preferences.routes(db)
    db.execute(
        """INSERT INTO ai_group VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
        members=excluded.members,revision=revision+1""",
        (ident, body.name, json.dumps(body.members)),
    )
    db.execute("UPDATE ai_settings SET revision=revision+1")
    ai_preferences.carry(db, before)
    return dict(id=ident), dict(id=ident, members=len(body.members))


def deadline_view(row):
    try:
        deadline = grant_deadline(row, frozenset(json.loads(row["permissions"])))
        return dict(non_expiring=deadline is None, expires=deadline)
    except WebUIError:
        # Keep an inconsistent legacy entry visible to its owner for revocation.
        return dict(non_expiring=False, expires=None, invalid=True)


def grant_view(db, jobs, p, user):
    if not is_owner(jobs, db, user, p):
        denied()
    items = []
    for row in db.execute("SELECT * FROM ai_policy WHERE project=?", (p,)):
        permissions = json.loads(row["permissions"])
        item = dict(row)
        item.pop("permissions")
        item.update(deadline_view(row))
        item["http_standard"] = []
        item["survey_access"] = []
        item["health_access"] = {}
        item["diagnostics"] = {}
        item["sanitized_evidence"] = {}
        item["cloud_questions"] = []
        item["_permissions"] = set(permissions)
        for flag in ("local", "cloud", "free", "manual"):
            item[flag] = flag in permissions
        for key, prefix in (
            ("models", "model:"),
            ("tools", "tool:"),
            ("synthetic", "synthetic:"),
        ):
            item[key] = [v.split(":")[1] for v in permissions if v.startswith(prefix)]
        items.append(item)
    scopes, _ = jobs.iam._graph(db, user)
    people = db.execute("""SELECT DISTINCT users.id,username,scope_id FROM users JOIN grants ON grants.user_id=users.id
        WHERE enabled=1 ORDER BY username""")
    users = {uid: name for uid, name, scope in people if p in ancestors(scopes, scope)}
    models = []
    policy = db.execute("SELECT revision FROM ai_settings").fetchone()[0]
    for r in db.execute("""SELECT m.id,m.config,p.config,p.id,p.revision,m.revision FROM ai_model m JOIN ai_provider p ON p.id=m.provider
        WHERE p.enabled=1 AND m.enabled=1"""):
        model, server = json.loads(r[1]), json.loads(r[2])
        if all(
            not x["audience"].get("projects") or p in x["audience"]["projects"]
            for x in (model, server)
        ):
            standard = (
                server.get("scheme") == "http"
                and server.get("http_usage") == "standard"
            )
            questions = server["deployment"] == "cloud" and model.get(
                "cloud_questions", False
            )
            if questions:
                for item in items:
                    if cloud_grant(r[0], r[3], r[4], r[5]) in item["_permissions"]:
                        item["cloud_questions"].append(r[0])
            if standard:
                marker = http_grant(r[0], r[3], r[4], r[5])
                for item in items:
                    if marker in item["_permissions"]:
                        item["http_standard"].append(r[0])
            try:
                from .ai_profiles import Endpoint, Model

                endpoint = Endpoint.model_validate(server)
                profile = Model.model_validate(model)
                survey = survey_cap(endpoint, profile)
                limits = health_limits(db, endpoint, profile)
                cap = min(limits.values())
            except ValueError:
                cap = 0
                limits = {"設定を確認できません": 0}
                survey = False
            for item in items:
                if (
                    survey
                    and survey_marker(r[0], r[3], r[4], r[5], policy)
                    in item["_permissions"]
                ):
                    item["survey_access"].append(r[0])
                for level in range(1, cap + 1):
                    if (
                        health_marker(r[0], r[3], r[4], r[5], policy, level)
                        in item["_permissions"]
                    ):
                        item["health_access"][r[0]] = level
                        marker = health_marker(r[0], r[3], r[4], r[5], policy, level)
                        item["sanitized_evidence"][r[0]] = level == 4 and "sanitized:" + marker in item["_permissions"]
                        item["diagnostics"][r[0]] = "diagnostics:" + marker in item["_permissions"]
            models.append(
                dict(
                    id=r[0],
                    name=model["name"],
                    provider=server["label"],
                    deployment=server["deployment"],
                    standard_http=standard,
                    survey_cap=survey,
                    health_cap=cap,
                    health_limits=limits,
                    policy_revision=policy,
                    cloud_questions=questions,
                    provider_revision=r[4],
                    model_revision=r[5],
                    purposes=model.get("purposes", []),
                )
            )
    for item in items:
        item.pop("_permissions")
    return dict(
        items=items,
        users=users,
        models=models,
        synthetic=[
            r[0]
            for r in db.execute("SELECT job FROM ai_synthetic WHERE project=?", (p,))
        ],
    )


def delegate(jobs, db, p, actor, body, revision):
    if not is_owner(jobs, db, actor["user_id"], p):
        denied()
    ids = (body.subject, p, body.scope)
    old = db.execute(
        "SELECT revision,expires,permissions FROM ai_policy WHERE subject=? AND project=? AND scope=?",
        ids,
    ).fetchone()
    match(revision, old[0] if old else 0)
    detail = dict(
        subject=body.subject,
        project=p,
        scope=body.scope,
        previous=deadline_view(old) if old else None,
    )
    if body.revoke:
        if not old:
            denied("AI_NOT_FOUND", 404)
        db.execute(
            "DELETE FROM ai_policy WHERE subject=? AND project=? AND scope=?", ids
        )
        return {}, dict(**detail, operation="revoke")
    survey = {entry.model: entry for entry in body.survey_access}
    if len(survey) != len(body.survey_access) or not survey.keys() <= set(body.models):
        denied("AI_INVALID_INPUT", 422)
    access = {entry.model: entry for entry in body.health_access}
    if len(access) != len(body.health_access) or not access.keys() <= set(body.models):
        denied("AI_INVALID_INPUT", 422)
    questions = {entry.model: entry for entry in body.cloud_questions}
    if (
        len(questions) != len(body.cloud_questions)
        or not questions.keys() <= set(body.models)
        or questions
        and (body.scope != p or not body.cloud or body.non_expiring)
    ):
        denied("AI_INVALID_INPUT", 422)
    approvals = {entry.model: entry for entry in body.http_standard}
    if (
        len(approvals) != len(body.http_standard)
        or not approvals.keys() <= set(body.models)
        or len(set(body.models)) != len(body.models)
    ):
        denied("AI_INVALID_INPUT", 422)
    if body.non_expiring:
        if (
            body.expires is not None
            or not body.local
            or body.cloud
            or body.tools
            or not body.models
        ):
            denied("AI_INVALID_INPUT", 422)
    elif body.expires is None or not jobs.store.clock() < body.expires < 253402300800:
        denied("AI_INVALID_INPUT", 422)
    scopes, roles = jobs.iam._graph(db, body.subject)
    if (
        p not in ancestors(scopes, body.scope)
        or not roles_for(scopes, roles, body.scope)
        or body.scope not in {x["id"] for x in jobs.store.scopes(body.subject, db=db)}
        or not (body.models or body.tools)
        or bool(body.models) != bool(body.local or body.cloud)
        or body.free
        and not body.local
        or body.manual
        and not body.free
    ):
        denied("AI_INVALID_INPUT", 422)
    perms = {"ai_read", "ai_release"}
    if body.non_expiring:
        perms.add("non_expiring")
    if body.models:
        perms.add("chat")
        perms.update(
            name for name in ("local", "cloud", "free", "manual") if getattr(body, name)
        )
        for ident in body.models:
            model = ai_registry.record(db, "model", ident)
            server = ai_registry.record(db, "provider", model["provider"])
            if (
                not model["enabled"]
                or not server["enabled"]
                or json.loads(server["config"])["deployment"] not in perms
            ):
                denied("AI_MODEL_UNAVAILABLE", 409)
            route = ai_registry.profile(server, "provider")
            question = questions.get(ident)
            approval = approvals.get(ident)
            if question:
                if approval or not route.cloud:
                    denied("AI_INVALID_INPUT", 422)
                approval = question
            if route.standard_http or question:
                cfg = ai_registry.profile(model, "model")
                cfg.check(route)
                if not (
                    approval
                    and (
                        cfg.cloud_questions
                        if question
                        else body.free and body.local and cfg.free
                    )
                    and cfg.verified
                    and cfg.evidence
                    and route.verified
                    and route.evidence
                    and route.checked_at
                    and cfg.name in route.candidates
                ):
                    denied("AI_ROUTE_UNVERIFIED", 409)
                if (
                    approval.provider_revision != server["revision"]
                    or approval.model_revision != model["revision"]
                ):
                    denied("AI_STALE", 409)
                ai_keys.read_credential(jobs.store, db, server["id"], route)
                perms.add(
                    (cloud_grant if question else http_grant)(
                        ident, server["id"], server["revision"], model["revision"]
                    )
                )
            elif approval:
                denied("AI_INVALID_INPUT", 422)
            if ident in access:
                entry = access[ident]
                cfg = ai_registry.profile(model, "model")
                cfg.check(route)
                if (
                    entry.provider_revision != server["revision"]
                    or entry.model_revision != model["revision"]
                    or entry.policy_revision
                    != db.execute("SELECT revision FROM ai_settings").fetchone()[0]
                ):
                    denied("AI_STALE", 409)
                if (
                    entry.level > health_cap(db, route, cfg)
                    or not set(cfg.purposes).intersection(
                        {"inspect", "investigate", "compare"}
                    )
                    or not route.cloud
                    and not (cfg.free and body.free)
                    or not (
                        cfg.verified
                        and route.verified
                        and route.ready()
                        and route.checked_at
                        and cfg.name in route.candidates
                    )
                ):
                    denied("AI_DISCLOSURE_DENIED", 422)
                marker = health_marker(
                    ident, server["id"], entry.provider_revision, entry.model_revision,
                    entry.policy_revision, entry.level,
                )
                perms.add(marker)
                if entry.sanitized_evidence:
                    if entry.level != 4:
                        denied("AI_INVALID_INPUT", 422)
                    perms.add("sanitized:" + marker)
                if entry.diagnostics or entry.level == 4:
                    if entry.level < 2:
                        denied("AI_INVALID_INPUT", 422)
                    perms.add("diagnostics:" + marker)
            if entry := survey.get(ident):
                cfg = ai_registry.profile(model, "model")
                if not (body.free and body.local and survey_cap(route, cfg)):
                    denied("AI_INVALID_INPUT", 422)
                if (
                    entry.provider_revision != server["revision"]
                    or entry.model_revision != model["revision"]
                    or entry.policy_revision
                    != db.execute("SELECT revision FROM ai_settings").fetchone()[0]
                ):
                    denied("AI_STALE", 409)
                perms.add(
                    survey_marker(
                        ident,
                        server["id"],
                        server["revision"],
                        model["revision"],
                        entry.policy_revision,
                    )
                )
            perms.add("model:" + ident)
    if body.tools:
        perms.update(("mcp", "ai_mcp"))
        perms.update("tool:" + name for name in body.tools)
    for job in body.synthetic:
        row = db.execute(
            "SELECT generation FROM ai_synthetic WHERE project=? AND job=?", (p, job)
        ).fetchone()
        if not row:
            denied()
        perms.add("synthetic:" + job + ":" + row[0])
    # A new generation cannot match an earlier grant after deleting and recreating it.
    revision = int.from_bytes(secrets.token_bytes(6), "big") + 1
    db.execute(
        """INSERT INTO ai_policy VALUES(?,?,?,?,?,?) ON CONFLICT(subject,project,scope)
        DO UPDATE SET revision=excluded.revision,expires=excluded.expires,permissions=excluded.permissions""",
        (
            *ids,
            0 if body.non_expiring else body.expires,
            revision,
            json.dumps(sorted(perms)),
        ),
    )
    return dict(revision=revision), dict(
        **detail,
        operation="grant",
        revision=revision,
        expires=body.expires,
        non_expiring=body.non_expiring,
        survey_access=[v.model_dump() for v in body.survey_access],
        health_access=[v.model_dump() for v in body.health_access],
        http_standard=[v.model_dump() for v in body.http_standard],
        models=body.models,
        tools=body.tools,
    )


def install(app, jobs, session, peer, set_session):
    changes = ai_registry.Changes(jobs, session, peer, set_session)
    ai_registry.install(app, changes)
    from . import ai_clients, ai_history, ai_usage

    ai_history.install(app, jobs, session)
    ai_usage.install(app, changes)

    ai_clients.install(app, changes)
    store = jobs.store
    base = "/api/v1/ai"
    project = "/api/v1/projects/{project}/ai"

    @app.get(base + "/management")
    def management(request: Request, project: str = "", scope: str = "") -> dict:
        a = session(request)
        uid = a["user_id"]
        with store.read_snapshot() as db:
            grants = {}
            for channel in ("mcp", "chat"):
                try:
                    s = subject(
                        jobs,
                        db,
                        uid,
                        project,
                        scope or project,
                        channel,
                        a["id"] if channel == "chat" else "",
                    )
                except WebUIError:
                    continue
                grants[channel] = dict(
                    expires=s.expires,
                    non_expiring=s.expires is None,
                    tools=[name for name in TOOLS if "tool:" + name in s.permits],
                )
            return dict(
                grants=grants,
                owner=is_owner(jobs, db, uid, project),
                clients=bool(
                    db.execute(
                        "SELECT 1 FROM ai_client WHERE subject=?", (uid,)
                    ).fetchone()
                ),
                history=bool(
                    db.execute(
                        "SELECT 1 FROM ai_saved WHERE subject=? AND expires>?",
                        (uid, store.clock()),
                    ).fetchone()
                ),
                usage=bool(
                    db.execute(
                        "SELECT 1 FROM ai_activity WHERE subject=?", (uid,)
                    ).fetchone()
                ),
            )

    @app.get(base + "/policy")
    def policy(request: Request) -> dict:
        admin(session(request))
        with store.read_snapshot() as db:
            return policy_view(db, store)

    @app.post(base + "/policy")
    def update(request: Request, body: Policy, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "policy",
            lambda db, a: policy_edit(store, db, body, if_match),
        )

    @app.post(base + "/keys/rotate")
    def rotate(request: Request, body: Confirm, if_match: str = Header()):
        def apply(db, a):
            match(
                if_match, db.execute("SELECT revision FROM ai_settings").fetchone()[0]
            )
            if not db.execute("SELECT key_id FROM ai_control").fetchone()[0]:
                ai_keys.initialize(store, db)
            else:
                ai_keys.rotate(store, db)
            db.execute("UPDATE ai_settings SET revision=revision+1")
            return {}, {}

        return changes.run(request, body, "keys.rotate", apply)

    @app.post(base + "/groups")
    def group(request: Request, body: Group, if_match: str = Header()):
        return changes.run(
            request, body, "group", lambda db, a: change_group(db, body, if_match)
        )

    @app.get(project + "/grants")
    def grants(request: Request, project: ID) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            return grant_view(db, jobs, project, a["user_id"])

    @app.post(project + "/grants")
    def change(request: Request, project: ID, body: Grant, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "delegation",
            lambda db, a: delegate(jobs, db, project, a, body, if_match),
            system=False,
        )

    @app.post(project + "/synthetic")
    def generation(
        request: Request,
        project: ID,
        body: RegisterGeneration,
        if_match: str = Header(),
    ):
        def apply(db, a):
            match(
                if_match, db.execute("SELECT revision FROM ai_settings").fetchone()[0]
            )
            if body.remove:
                db.execute(
                    "DELETE FROM ai_synthetic WHERE project=? AND job=? AND generation=?",
                    (project, body.job, body.generation),
                )
                for row in db.execute(
                    "SELECT rowid,permissions FROM ai_policy WHERE project=?",
                    (project,),
                ).fetchall():
                    perms = json.loads(row["permissions"])
                    permission = "synthetic:" + body.job + ":" + body.generation
                    if permission in perms:
                        perms.remove(permission)
                        db.execute(
                            "UPDATE ai_policy SET permissions=?,revision=revision+1 WHERE rowid=?",
                            (json.dumps(perms), row["rowid"]),
                        )
            else:
                row = db.execute(
                    "SELECT * FROM jobs WHERE id=? AND project=? AND state='succeeded'",
                    (body.job, project),
                ).fetchone()
                if (
                    not row
                    or not SavedResults(jobs, project, project).allowed(db, a, row)
                    or json.loads(row["result"] or "{}").get("artifacts_sha256")
                    != body.generation
                ):
                    denied()
                from .ai_store import protected

                # Separate, operator-provisioned manifest. An HTTP caller cannot
                # relabel a production result, even with both application roles.
                proof = f"{project} {body.job} {body.generation}".encode()
                if proof not in protected(store, "synthetic.allow", 65536).splitlines():
                    denied()
                current = db.execute(
                    "SELECT generation FROM ai_synthetic WHERE job=?", (body.job,)
                ).fetchone()
                if current and current[0] != body.generation:
                    denied("AI_STALE", 409)
                db.execute(
                    "INSERT OR IGNORE INTO ai_synthetic VALUES(?,?,?)",
                    (project, body.job, body.generation),
                )
            db.execute("UPDATE ai_settings SET revision=revision+1")
            return {}, dict(project=project, job=body.job, removed=body.remove)

        return changes.run(request, body, "synthetic", apply)
