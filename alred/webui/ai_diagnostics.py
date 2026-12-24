"""Explicit administrator-only compatibility test. No user or project content."""

import hashlib
import json
import time
from http.cookies import SimpleCookie
from types import SimpleNamespace
from typing import Literal

from fastapi import Header, Request
from pydantic import Field
from starlette.responses import JSONResponse

from . import ai_keys, ai_provider, ai_usage, ai_wait
from .ai_profiles import ID, Strict
from .ai_registry import cloud_estimate, Confirm, admin, new_id, profile, record, write
from .ai_store import denied
from .backup_maintenance import active
from .config import WebUIError


class CloudTest(Strict):
    provider_revision: int = Field(ge=1)
    model_revision: int = Field(ge=1)
    policy_revision: int = Field(ge=1)
    calls: int = Field(ge=1, le=2)
    max_tokens: int = Field(ge=1)
    max_cost: int = Field(ge=1)


class DiagnosticRequest(Confirm):
    timeout: int | None = Field(default=None, ge=1, le=1800)
    cloud_confirmed: bool = False
    cloud_test: CloudTest | None = None
    scenario: Literal["activation", "manual"] = "activation"


def material(tools):
    return {
        "manual": None
        if tools
        else dict(
            id="sample",
            version="1",
            heading="合成マニュアル",
            text="試験結果は「結果一覧」で確認します。",
        ),
        "question": (
            "合成試験の結果を説明してください。引用は sample のみ。"
            if tools
            else "試験結果はどの画面で確認できますか？ 引用は sample のみ。"
        ),
        "items": [dict(row_ref="sample", status="PASS")],
        "truncated": False,
    }


def _test_conditions(parent, ident, server, model, scenario, timeout):
    # A new test itself bumps the model revision. Compare the inference
    # settings instead. Bump the fixture version when its contract changes.
    fields = (
        "e32-v2"
        if server.kind == "splash" and model.tools and scenario == "activation"
        else "e32-v1",
        parent["id"],
        parent["revision"],
        ident,
        model.name,
        model.version,
        server.api,
        scenario,
        model.context,
        model.input_limit,
        model.output,
        model.reasoning_effort,
        model.tools,
        model.structured,
        timeout,
    )
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def install(app, changes):
    store = changes.store

    @app.post("/api/v1/ai/models/{ident}/test")
    def test_model(
        request: Request, ident: ID, body: DiagnosticRequest, if_match: str = Header()
    ):
        tid = new_id()
        supplemental = body.scenario == "manual"

        def prepare(db, actor):
            row = record(db, "model", ident, if_match)
            model = profile(row, "model")
            parent = record(db, "provider", row["provider"])
            server, _ = ai_wait.policy(db, parent["id"], profile(parent, "provider"))
            if (
                (row["enabled"] and not supplemental)
                or (server.cloud and supplemental)
                or not db.execute("SELECT chat FROM ai_settings").fetchone()[0]
                or not server.ready()
                or not server.checked_at
                or model.name not in server.candidates
                or active(store)
            ):
                denied("AI_ROUTE_UNVERIFIED", 409)
            if (body.timeout or server.timeout) > server.ceiling:
                denied("AI_INVALID_INPUT", 422)
            model.check(server)
            ai_keys.read_credential(store, db, parent["id"], server)
            policy_revision = db.execute("SELECT revision FROM ai_settings").fetchone()[
                0
            ]
            s = SimpleNamespace(user=actor["user_id"], project="", channel="management")
            confirmation = {}
            if server.cloud:
                if not body.cloud_confirmed or not body.cloud_test:
                    denied("AI_ROUTE_UNVERIFIED", 409)
                estimate = cloud_estimate(
                    model, row["revision"], parent["revision"], policy_revision
                )
                if body.cloud_test.model_dump() != estimate:
                    denied("AI_STALE", 409)
                ai_provider.check_capacity(
                    db,
                    s,
                    ident,
                    (parent["id"], server, model, None),
                    store.clock(),
                    estimate["calls"],
                )
                confirmation = dict(cloud_test=estimate, cloud_confirmed=True)
            elif body.cloud_confirmed or body.cloud_test:
                denied("AI_INVALID_INPUT", 422)
            if not supplemental:
                model.last_test = tid
                model.verified = False
                model.evidence = None
                write(db, "model", ident, model)
            ai_usage.begin(
                db,
                tid,
                s,
                store.clock(),
                "model.test",
                dict(
                    **confirmation,
                    test_conditions=_test_conditions(
                        parent,
                        ident,
                        server,
                        model,
                        body.scenario,
                        body.timeout or server.timeout,
                    ),
                    timeout=body.timeout or server.timeout,
                    scheme=server.scheme,
                    kind=server.kind,
                    api=server.api,
                    version=model.version,
                    disclosure="synthetic",
                    tool_requested=model.tools and not supplemental,
                    scenario=body.scenario,
                    structured=model.structured,
                ),
                parent["id"],
                ident,
            )
            return {
                "test_id": tid,
                "timeout": body.timeout or server.timeout,
                "model_revision": row["revision"] + int(not supplemental),
                "provider_revision": parent["revision"],
                "policy_revision": policy_revision,
                "provider": parent["id"],
            }, dict(id=ident, provider=parent["id"], scheme=server.scheme, turn=tid)

        reply = changes.run(request, body, "model.test.start", prepare)
        data = json.loads(reply.body)
        cookie = SimpleCookie(reply.headers["set-cookie"])["alred_session"].value
        pid = data["provider"]
        subject = SimpleNamespace(user=data["user"]["id"], project="")

        def current(db):
            actor, error = store._session(db, cookie, readonly=True)
            if error or actor["user_id"] != subject.user or active(store):
                denied()
            admin(actor)
            if not db.execute(
                "SELECT 1 FROM ai_settings WHERE chat=1 AND revision=?",
                (data["policy_revision"],),
            ).fetchone():
                denied("AI_STALE", 409)
            server = profile(
                record(db, "provider", pid, str(data["provider_revision"])), "provider"
            )
            model = profile(
                record(db, "model", ident, str(data["model_revision"])), "model"
            )
            return server, model, ai_keys.read_credential(store, db, pid, server)

        def check():
            with store.read_snapshot() as db:
                current(db)

        calls = 0
        tool_id = None
        try:
            with store.read_snapshot() as db:
                server, model, _ = current(db)
            deadline = time.monotonic() + data["timeout"]
            tools = model.tools and not supplemental
            for step in range(1, 3 if tools else 2):
                payload = ai_provider.request(
                    server,
                    model,
                    "inspect" if tools else "help",
                    material(tools),
                    tool_id,
                )
                with store.transaction() as db:
                    _, _, key = current(db)
                    ai_provider.reserve(
                        store, db, subject, tid, step, ident, (pid, server, model, None)
                    )
                counts = raw = None
                not_sent = False
                try:
                    calls += 1
                    raw = ai_provider.exchange(server, key, payload, deadline, check)
                    counts = ai_provider.usage(raw, server.responses)
                except WebUIError as exc:
                    not_sent = exc.code in ai_provider.UNSENT_ERRORS
                    raise
                finally:
                    with store.transaction() as db:
                        state = ai_provider.settle(
                            store,
                            db,
                            subject,
                            tid,
                            step,
                            model,
                            counts,
                            raw=raw,
                            responses=server.responses,
                            not_sent=not_sent,
                        )
                if server.cloud and state != "confirmed":
                    denied("AI_UNKNOWN_OUTCOME", 409)
                check()
                want_tool = tools and step == 1
                parsed = ai_provider.parse(raw, server.responses, want_tool, {"sample"})
                if want_tool:
                    tool_id = parsed
            with store.transaction() as db:
                current(db)
                ai_usage.finish(
                    db,
                    tid,
                    store.clock(),
                    "success",
                    provider_revision=data["provider_revision"],
                    model_revision=data["model_revision"],
                    policy_revision=data["policy_revision"],
                    tools=int(bool(tool_id)),
                    calls=calls,
                )
                data["responses"] = ai_usage.response_steps(db, tid)
                store.audit(db, subject.user, "ai.model.test", "success", tid)
            data.update(calls=calls, tools=tools, structured=model.structured)
        except WebUIError as exc:
            diagnostic = (
                {"tool_issue": exc.reason}
                if isinstance(exc, ai_provider.InvalidToolResponse)
                else {}
            )
            with store.transaction() as db:
                ai_usage.finish(
                    db,
                    tid,
                    store.clock(),
                    "failed",
                    code=exc.code,
                    **diagnostic,
                    tools=int(bool(tool_id)),
                    calls=calls,
                )
                data["responses"] = ai_usage.response_steps(db, tid)
                store.audit(
                    db,
                    subject.user,
                    "ai.model.test",
                    "failed",
                    json.dumps([tid, exc.code]),
                )
            data.update(error=exc.code, calls=calls, **diagnostic)
        # Reauthentication rotated the session, including on a provider error.
        if body.cloud_test:
            with store.read_snapshot() as db:
                data["charges"] = [
                    dict(r)
                    for r in db.execute(
                        "SELECT step,state,tokens,cost FROM ai_usage WHERE turn=? ORDER BY step",
                        (tid,),
                    )
                ]
        data["scenario"] = body.scenario
        updated = JSONResponse(data)
        updated.headers["set-cookie"] = reply.headers["set-cookie"]
        return updated
