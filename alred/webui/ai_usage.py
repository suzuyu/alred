"""No message bodies, prompt arguments or credentials in usage reporting."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hmac
import json
import secrets
from typing import Literal

from fastapi import Request, Header
from pydantic import Field

from .ai_profiles import (
    ID,
    Strict,
    Limits,
    INPUT,
    INPUT_MAX,
    LOCAL_OUTPUT,
    Prices,
)
from .ai_registry import Confirm, admin, match
from .ai_store import denied, meter_terms
from .ai_subject import subject
from .ai_provider import resolve
from .config import WebUIError
from .reference_access import controls

DAY = 86400


def begin(db, ident, s, now, operation, detail, provider=None, model=None):
    db.execute(
        """INSERT INTO ai_activity(id,subject,project,at,channel,operation,outcome,provider,model,detail)
        VALUES(?,?,?,?,?,?,'active',?,?,?)""",
        (
            ident,
            s.user,
            s.project,
            now,
            s.channel,
            operation,
            provider,
            model,
            json.dumps(detail),
        ),
    )


def finish(db, ident, now, outcome, **detail):
    row = db.execute(
        "SELECT at,detail FROM ai_activity WHERE id=?", (ident,)
    ).fetchone()
    if row:
        data = json.loads(row[1])
        data.update(detail)
        if "started" in data:
            data["inference_ms"] = max(0, round((now - data["started"]) * 1000))
        db.execute(
            "UPDATE ai_activity SET outcome=?,elapsed=?,detail=? WHERE id=?",
            (outcome, max(0, round((now - row[0]) * 1000)), json.dumps(data), ident),
        )


def note(db, actor, at, action, outcome, code=None, metadata=None):
    # Only IDs and operation type. Never log a raw request or the returned credential.
    metadata = metadata or {}
    detail = {
        k: metadata[k]
        for k in (
            "id",
            "client",
            "subject",
            "scope",
            "turn",
            "step",
            "operation",
            "timing",
            "use",
            "scheme",
            "enabled",
            "count",
        )
        if k in metadata
    }
    if code:
        detail["code"] = code
    db.execute(
        """INSERT INTO ai_activity(id,subject,project,at,channel,operation,outcome,provider,detail)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            secrets.token_hex(16),
            actor,
            metadata.get("project", ""),
            at,
            "rejection" if code else "management",
            action,
            outcome,
            metadata.get("provider"),
            json.dumps(detail),
        ),
    )


def response_steps(db, ident):
    row = db.execute("SELECT detail FROM ai_activity WHERE id=?", (ident,)).fetchone()
    return json.loads(row[0]).get("responses", []) if row else []


def meters(db, ident, *, include_terms=True):
    rows = [
        dict(r)
        for r in db.execute(
            """SELECT u.step,u.state,u.at,u.tokens,u.cost,m.input,m.output,m.maximum,m.rate,m.price_version
         FROM ai_usage u LEFT JOIN ai_meter m USING(turn,step) WHERE u.turn=? ORDER BY u.step""",
            (ident,),
        )
    ]
    if not include_terms:
        return rows
    for row in rows:
        terms = meter_terms(db, ident, row["step"])
        if terms:
            row.update(
                input_limit=terms[0],
                prices=json.loads(terms[1]) if terms[1] else None,
                cached=terms[2],
            )
    return rows


def metrics(row, amounts, detail):
    result = Counter(
        requests=1,
        questions=int(row["channel"] == "chat"),
        inference=len(amounts),
        tools=int(detail.get("tools", 0)),
        unknown=0,
        unavailable=int(row["channel"] == "mcp"),
        tokens=0,
        cost=0,
        reserved=0,
        pending=0,
        input=0,
        output=0,
    )
    for charge in amounts:
        if charge["state"] == "confirmed":
            result.update(
                tokens=charge["tokens"],
                cost=charge["cost"],
                input=charge["input"] or 0,
                output=charge["output"] or 0,
            )
        else:
            result.update(unknown=1, pending=charge["tokens"], reserved=charge["cost"])
    return result


def cleanup(db, now):
    db.execute("DELETE FROM ai_saved WHERE expires<=?", (now,))
    db.execute("DELETE FROM ai_conversation WHERE expires<=?", (now,))
    db.execute("DELETE FROM ai_preview WHERE expires<=?", (now,))
    db.execute(
        "DELETE FROM ai_token WHERE coalesce(revoked,expires)<=?", (now - 7 * DAY,)
    )
    db.execute("DELETE FROM ai_request_log WHERE at<?", (now - DAY,))
    db.execute(
        "UPDATE ai_activity SET outcome='unknown' WHERE (channel='mcp' OR operation='model.test' AND at+coalesce(json_extract(detail,'$.timeout'),600)<?) AND outcome='active' AND at<?",
        (now - 90, now - 90),
    )
    rows = db.execute(
        """SELECT * FROM ai_activity WHERE at<? AND outcome<>'active'
           AND NOT EXISTS(SELECT 1 FROM ai_usage WHERE turn=ai_activity.id AND state<>'confirmed')
           ORDER BY at LIMIT 200""",
        (now - 90 * DAY,),
    ).fetchall()
    for row in rows:
        when = datetime.fromtimestamp(row["at"], timezone.utc).date().isoformat()
        key = (
            when,
            row["subject"],
            row["project"],
            row["provider"] or "",
            row["model"] or "",
            row["channel"],
            row["outcome"],
        )
        prev = db.execute(
            """SELECT metrics FROM ai_daily WHERE
              (day,subject,project,provider,model,channel,outcome)=(?,?,?,?,?,?,?)""",
            key,
        ).fetchone()
        totals = metrics(
            row, meters(db, row["id"], include_terms=False), json.loads(row["detail"])
        )
        if prev:
            totals.update(json.loads(prev[0]))
        db.execute(
            "INSERT OR REPLACE INTO ai_daily VALUES(?,?,?,?,?,?,?,?)",
            (*key, json.dumps(totals)),
        )
        db.execute("DELETE FROM ai_activity WHERE id=?", (row["id"],))
    db.execute(
        "DELETE FROM ai_daily WHERE day<?",
        (datetime.fromtimestamp(now - 365 * DAY, timezone.utc).date().isoformat(),),
    )
    return len(rows) == 200


class Filter(Strict):
    subject: ID | None = None
    project: ID | None = None
    provider: ID | None = None
    model: ID | None = None
    channel: Literal["chat", "mcp", "rejection", "management"] | None = None
    outcome: ID | None = None
    kind: Literal["ollama", "splash", "litellm", "openai"] | None = None
    disclosure: (
        Literal[
            "local",
            "synthetic",
            "external",
            "cloud_question",
            "health_v1_L1",
            "health_v1_L2",
            "health_v1_L3",
            "health_v1_L4",
        ]
        | None
    ) = None
    client: ID | None = None
    tool: bool | None = None
    operation: str | None = Field(default=None, max_length=128)
    since: int = Field(default=0, ge=0, le=253402300799)
    until: int = Field(default=253402300799, ge=0, le=253402300799)
    group: Literal["provider", "model", "subject", "project", "channel", "day"] = (
        "provider"
    )
    cursor: str | None = Field(default=None, max_length=180)


class Export(Confirm):
    filters: Filter


class Settle(Confirm):
    turn: ID
    step: int = Field(ge=1, le=5)
    input: int = Field(ge=0, le=INPUT_MAX)
    cached: int = Field(default=0, ge=0, le=INPUT_MAX)
    output: int = Field(ge=0, le=LOCAL_OUTPUT)
    evidence: str = Field(pattern=r"^[a-f0-9]{64}$")


def reconcile(store, db, body, revision):
    row = db.execute(
        """SELECT u.*,m.rate,m.maximum FROM ai_usage u JOIN ai_meter m USING(turn,step)
        WHERE u.turn=? AND u.step=? AND u.state='unknown'""",
        (body.turn, body.step),
    ).fetchone()
    if not row:
        denied("AI_STALE", 409)
    match(revision, row["tokens"])
    tokens = body.input + body.output
    terms = meter_terms(db, body.turn, body.step)
    limit = terms[0] if terms else INPUT
    if (
        body.input > limit
        or body.output > row["maximum"] - limit
        or body.cached > body.input
        or (body.cached and not (terms and terms[1]))
    ):
        denied("AI_LIMIT", 422)
    cost = tokens * row["rate"]
    if terms and terms[1]:
        cost = Prices.model_validate_json(terms[1]).cost(
            body.input, body.output, body.cached
        )
        db.execute(
            "UPDATE ai_meter_terms SET cached=? WHERE turn=? AND step=?",
            (body.cached, body.turn, body.step),
        )
    db.execute(
        "UPDATE ai_usage SET tokens=?,cost=?,state='confirmed' WHERE turn=? AND step=?",
        (tokens, cost, body.turn, body.step),
    )
    db.execute(
        "UPDATE ai_meter SET input=?,output=? WHERE turn=? AND step=?",
        (body.input, body.output, body.turn, body.step),
    )
    return {}, body.model_dump(exclude={"current_password"})


def visible(jobs, db, a, item):
    try:
        scope = json.loads(item["detail"]).get("scope", item["project"])
        user = subject(
            jobs,
            db,
            a["user_id"],
            item["project"],
            scope,
            item["channel"],
            a["id"] if item["channel"] == "chat" else "",
        )
        if item["model"] and resolve(db, user, item["model"])[0] != item["provider"]:
            return False
        return True
    except WebUIError:
        return False


def page(jobs, db, a, f, administrative, limit=25):
    store = jobs.store
    permissions = {}
    uid = a["user_id"]
    if administrative:
        admin(a)
    elif f.subject or f.group == "subject" or f.channel in ("management", "rejection"):
        denied()
    if not administrative and any(
        v is not None for v in (f.kind, f.disclosure, f.client, f.tool)
    ):
        denied()
    if f.until <= f.since:
        denied("AI_INVALID_INPUT", 422)
    key = bytes.fromhex(
        db.execute("SELECT value FROM metadata WHERE key='csrf_key'").fetchone()[0]
    )
    from .ai_subject import grant_deadline

    config = []
    for grant in db.execute(
        "SELECT project,scope,revision,expires,permissions FROM ai_policy WHERE subject=? ORDER BY project,scope",
        (uid,),
    ):
        expiry = grant_deadline(grant, frozenset(json.loads(grant["permissions"])))
        if expiry is None or expiry > store.clock():
            config.append(tuple(grant)[:4])
    policy = db.execute("SELECT revision FROM ai_settings").fetchone()[0]
    routes = [
        tuple(r)
        for sql in (
            "SELECT id,revision FROM ai_group ORDER BY id",
            "SELECT id,revision FROM ai_provider ORDER BY id",
            "SELECT id,revision FROM ai_model ORDER BY id",
        )
        for r in db.execute(sql)
    ]
    binding = json.dumps(
        [
            routes,
            a["id"],
            administrative,
            controls(db, uid),
            config,
            policy,
            f.model_dump(exclude={"cursor"}),
        ]
    )

    def cursor(end, skip):
        values = f"{end}-{skip}"
        return (
            values + "-" + hmac.digest(key, (binding + values).encode(), "sha256").hex()
        )

    skip = 0
    end = db.execute("SELECT coalesce(max(rowid),0) FROM ai_activity").fetchone()[0]
    if f.cursor:
        try:
            first, second, _ = f.cursor.split("-")
            end, skip = int(first), int(second)
        except ValueError:
            denied("AI_STALE", 409)
        if not hmac.compare_digest(cursor(end, skip).encode(), f.cursor.encode()):
            denied("AI_STALE", 409)
    # Personal destination filters apply only after masking inaccessible IDs.
    params = f.model_dump()
    if not administrative:
        params.update(
            subject=uid, project=None, provider=None, model=None, operation=None
        )
    rows = db.execute(
        """SELECT * FROM ai_activity
       WHERE at>=:since AND at<:until AND rowid<=:end
       AND (:admin OR channel IN ('chat','mcp'))
       AND (:subject IS NULL OR subject=:subject)
       AND (:project IS NULL OR project=:project)
       AND (:provider IS NULL OR provider=:provider)
       AND (:model IS NULL OR model=:model)
       AND (:operation IS NULL OR operation=:operation)
       AND (:channel IS NULL OR channel=:channel)
       AND (:outcome IS NULL OR outcome=:outcome)
       AND (:kind IS NULL OR json_extract(detail,'$.kind')=:kind)
       AND (:disclosure IS NULL OR json_extract(detail,'$.disclosure')=:disclosure)
       AND (:client IS NULL OR json_extract(detail,'$.client')=:client)
       AND (:tool IS NULL OR (coalesce(json_extract(detail,'$.tools'),0)>0)=:tool)
       ORDER BY at DESC,id LIMIT 10001""",
        dict(params, end=end, admin=administrative),
    )
    totals = Counter()
    grouped = defaultdict(Counter)
    trials = defaultdict(Counter)
    items = []
    count = 0
    for index, row in enumerate(rows):
        if index >= 10000:
            denied("AI_NARROW_SCOPE", 422)
        detail = json.loads(row["detail"])
        if not administrative:
            key_scope = (
                row["channel"],
                row["project"],
                row["model"],
                row["provider"],
                detail.get("scope"),
            )
            if key_scope not in permissions:
                permissions[key_scope] = visible(jobs, db, a, row)
            if not permissions[key_scope]:
                row = dict(
                    row, project="", provider=None, model=None, operation="hidden"
                )
            if any(
                getattr(f, k) and row[k] != getattr(f, k)
                for k in ("project", "provider", "model", "operation")
            ):
                continue
        charges = (
            meters(
                db,
                row["id"],
                include_terms=administrative and skip <= count < skip + limit,
            )
            if row["channel"] == "chat" or row["operation"] == "model.test"
            else []
        )
        if administrative and row["operation"] == "model.test":
            condition = detail.get("test_conditions")
            if condition:
                trials[condition][row["outcome"]] += 1
        m = metrics(row, charges, detail)
        totals.update(m)
        day = datetime.fromtimestamp(row["at"], timezone.utc).date().isoformat()
        group = day if f.group == "day" else row[f.group] or "—"
        if f.group == "model":
            group = (row["provider"] or "—") + " / " + group
        grouped[group].update(m)
        if skip <= count < skip + limit:
            item = {
                k: row[k]
                for k in (
                    "at",
                    "channel",
                    "project",
                    "operation",
                    "outcome",
                    "provider",
                    "model",
                    "elapsed",
                )
            }
            item["metrics"] = dict(m)
            if row["operation"] != "hidden":
                code = detail.get("error") or detail.get("code")
                if code in (
                    "AI_CONNECT_FAILED",
                    "AI_TLS_FAILED",
                    "AI_SEND_UNCERTAIN",
                    "AI_RECEIVE_INTERRUPTED",
                    "AI_DNS_FAILED",
                    "AI_DNS_UNSAFE",
                    "AI_PROVIDER_TIMEOUT",
                    "AI_UNKNOWN_OUTCOME",
                    "AI_INVALID_RESPONSE",
                ):
                    item["transport_error"] = code
            if row["operation"] != "hidden" and "responses" in detail:
                item["responses"] = detail["responses"]
            if row["operation"] != "hidden" and "initial_timeout" in detail:
                item["timing"] = {
                    k: detail[k]
                    for k in (
                        "queue_ms",
                        "inference_ms",
                        "initial_timeout",
                        "timeout",
                        "extensions",
                    )
                    if k in detail
                }
            if administrative:
                item.update(
                    id=row["id"],
                    subject=row["subject"],
                    detail=detail,
                    charges=charges,
                )
            items.append(item)
        count += 1
    # Only report trials from this authorized filter, including other pages.
    if administrative:
        for item in items:
            condition = item["detail"].pop("test_conditions", None)
            if condition and item["operation"] == "model.test":
                item["test_counts"] = dict(trials[condition])
    more = skip + limit < count
    return dict(
        items=items,
        total=count,
        metrics=dict(totals),
        groups={k: dict(v) for k, v in grouped.items()},
        next=cursor(end, skip + limit) if more else None,
    )


def install(app, changes):
    store = changes.store
    base = "/api/v1/admin/ai"

    @app.get("/api/v1/ai/usage")
    @app.get("/api/v1/ai/usage/requests")
    @app.get(base + "/usage")
    @app.get(base + "/requests")
    def report(request: Request) -> dict:
        a = changes.session(request)
        administrative = request.url.path.startswith(base + "/")
        from pydantic import ValidationError

        try:
            filters = Filter.model_validate_strings(dict(request.query_params))
        except ValidationError:
            denied("AI_INVALID_INPUT", 422)
        if len(request.query_params.multi_items()) != len(request.query_params):
            denied("AI_INVALID_INPUT", 422)
        with store.read_snapshot() as db:
            result = page(changes.jobs, db, a, filters, administrative)
            if not administrative:
                limits = Limits.model_validate_json(
                    db.execute("SELECT limits FROM ai_control").fetchone()[0]
                )
                now = store.clock()
                start = datetime.fromtimestamp(now, timezone.utc).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                used = db.execute(
                    """SELECT coalesce(sum(tokens) FILTER(WHERE at>=?),0),coalesce(sum(tokens) FILTER(WHERE at>=?),0),
                    coalesce(sum(cost),0) FROM ai_usage WHERE subject=?""",
                    (start.timestamp(), start.replace(day=1).timestamp(), a["user_id"]),
                ).fetchone()
                result["remaining"] = {
                    k: None if not isinstance(cap, int) else max(0, cap - v)
                    for k, cap, v in zip(
                        ("daily", "monthly", "budget"),
                        (
                            limits.effective(k, a["user_id"])
                            for k in ("daily", "monthly", "budget")
                        ),
                        used,
                    )
                }
        if administrative:
            with store.transaction() as db:
                store.audit(db, a["user_id"], "ai.report", "success")
        return result

    @app.get(base + "/daily")
    def daily(request: Request) -> dict:
        a = changes.session(request)
        admin(a)
        with store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM ai_daily ORDER BY day DESC LIMIT 501"
            ).fetchall()
            store.audit(db, a["user_id"], "ai.daily", "success")
            return dict(
                items=[dict(r, metrics=json.loads(r["metrics"])) for r in rows[:500]],
                truncated=len(rows) > 500,
            )

    @app.get(base + "/unsettled")
    def pending(request: Request) -> dict:
        a = changes.session(request)
        admin(a)
        with store.transaction() as db:
            rows = db.execute(
                "SELECT * FROM ai_usage WHERE state='unknown' ORDER BY at LIMIT 501"
            ).fetchall()
            store.audit(db, a["user_id"], "ai.unsettled", "success")
            items = []
            for row in rows[:500]:
                terms = meter_terms(db, row["turn"], row["step"])
                items.append(dict(row, split=bool(terms and terms[1])))
            return dict(items=items, truncated=len(rows) > 500)

    @app.post(base + "/reconcile")
    def resolve(request: Request, body: Settle, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "reconcile",
            lambda db, a: reconcile(store, db, body, if_match),
        )

    @app.post(base + "/requests/export")
    def export(request: Request, body: Export):
        def apply(db, a):
            report = page(changes.jobs, db, a, body.filters, True, 500)
            if report["next"] or body.filters.cursor:
                denied("AI_NARROW_SCOPE", 422)
            return dict(export=report["items"]), {"count": report["total"]}

        return changes.run(request, body, "export", apply)
