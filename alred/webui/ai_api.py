"""Session-only AI API. Do not expose the Web session to MCP."""

from typing import Literal, Annotated
import json
from fastapi import Request, Header
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.responses import Response
from . import ai_provider as provider, ai_turns as turns, ai_survey
from .ai_preferences import planning_enabled
from .ai_keys import read_credential
from .ai_profiles import chat_options, LOCAL_OUTPUT, SANITIZED_MATERIALS
from .ai_usage import response_steps
from .ai_store import denied, unseal, key
from .ai_subject import subject, recheck
from .ai_disclosure import HEALTH_QUESTIONS, SYNTHETIC_QUESTIONS, TEMPLATES, MANUAL, display_rows
from .ai_health import lookup, checklist
from .config import WebUIError

Handle = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
Key = Annotated[str, Field(pattern="^[a-zA-Z0-9_-]{8,64}$")]


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Focus = Literal["errors", "utilization", "bgp", "ntp", "evpn", "lldp", "vpc", "environment", "ospf"]


class ComparisonCandidate(Empty):
    scope_id: str = Field(min_length=1, max_length=128)
    model_id: str = Field(min_length=1, max_length=64)
    ref: Handle
    devices: list[Handle] = Field(min_length=1, max_length=128)
    focus: Focus | None = None
    candidates: list[Handle] = Field(min_length=1, max_length=5)


class OpenChat(Empty):
    refresh_results: bool = False
    agent: bool = False
    guided: bool = False
    scoped: bool = False
    related_ref: Handle | None = None
    related_devices: list[Handle] = Field(default_factory=list, max_length=128)
    focus: Focus | None = None
    parent_turn: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    saved_parent: bool = False
    materials: list[
        Literal[
            "sanitized_config",
            "related_config",
            "sanitized_show",
            "sanitized_logging",
            "counters",
            "past",
            "show",
            "logging",
            "port_config",
            "config",
            "neighbor",
            "previous",
        ]
    ] = Field(default_factory=list, max_length=12)
    evidence_devices: list[Handle] = Field(default_factory=list, max_length=128)
    evidence_commands: list[str] = Field(default_factory=list, max_length=64)
    evidence_page: int = Field(default=1, ge=1, le=10000)
    baseline: Handle | None = None
    answer_turn: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    health_level: int | None = Field(default=None, ge=0, le=4)
    health_fields: list[
        Literal["category", "values", "interface", "names", "peers"]
    ] = Field(default_factory=list, max_length=5)
    purpose: Literal[
        "help", "improve", "free", "inspect", "investigate", "compare", "survey"
    ] = "free"
    scope_id: str | None = Field(default=None, max_length=128)
    model_id: str = Field(min_length=1, max_length=64)
    refs: list[Handle] = Field(default_factory=list, max_length=2)
    row_ref: Handle | None = None
    devices: list[Annotated[str, Field(pattern="^[a-f0-9]{12}$")]] = Field(
        default_factory=list, max_length=32
    )
    save: Literal[False] = False
    request_key: Key


class SurveyPage(Empty):
    group_page: int = Field(default=0, ge=0, le=550)
    page: int = Field(default=0, ge=0, le=39)
    detail: int | None = Field(default=None, ge=0, le=24)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError
        return value


class Preview(Empty):
    output_limit: int | None = Field(default=None, ge=1, le=LOCAL_OUTPUT)
    thinking: Literal["auto", "off", "server"] = "auto"
    previous_turn: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    question: str | None = Field(default=None, min_length=1, max_length=2000)
    template_id: str | None = Field(default=None, max_length=32)


class Extension(Empty):
    expected: int = Field(ge=1, le=1800)
    timeout: int = Field(ge=1, le=1800)


class Turn(Empty):
    timeout: int | None = Field(default=None, ge=1, le=1800)
    auto_save: bool = False
    retry_of: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    survey_confirmed: bool = False
    health_confirmed: int = Field(default=0, ge=0, le=4)
    materials_confirmed: bool = False
    guided_confirmed: bool = False
    scoped_confirmed: bool = False
    plaintext_confirmed: bool = False
    cloud_confirmed: bool = False
    preview_id: Key
    request_key: Key


def models(store, db, s):
    result = []
    for (ident,) in db.execute("SELECT id FROM ai_model WHERE enabled=1 ORDER BY id"):
        try:
            provider_id, server, model, _ = provider.resolve(db, s, ident)
            if server.key_ref:
                # A pending commit blocks new readers until this snapshot closes.
                read_credential(store, db, provider_id, server)
        except WebUIError:
            continue
        free = not model.restricted(s)
        result.append(
            dict(
                id=ident,
                name=model.name,
                provider=server.label,
                provider_id=provider_id,
                deployment=server.deployment,
                scheme=server.scheme,
                http_usage=server.http_usage,
                purposes=model.allowed(s),
                survey=model._survey,
                generation=chat_options(server, model),
                kind=server.kind,
                free=free,
                model_free=model.free,
                health_level=model._health,
                diagnostics=model._diagnostics,
                sanitized_evidence=model._sanitized_evidence,
                legacy_health=free and model._legacy_health,
                free_granted="free" in s.permits,
                manual_granted="manual" in s.permits,
                manual_purposes=[p for p in model.purposes if p in MANUAL],
                manual=model._cloud_authorized or free and "manual" in s.permits,
                cloud_questions=model._cloud_authorized,
            )
        )
    return result


def install(app, jobs, session):
    from . import ai_wait, ai_management

    store = jobs.store
    base = "/api/v1/projects/{project_id}/ai"
    prefix = "/api/v1/ai"

    def principal(db, a, p, scope):
        return subject(jobs, db, a["user_id"], p, scope, "chat", a["id"])

    @app.get("/api/v1/help/reader")
    def help_reader(request: Request) -> dict:
        from .ai_manual import reader

        session(request)
        return reader()

    @app.get("/api/v1/help/manual")
    def manual(request: Request) -> dict:
        from .ai_manual import catalog

        session(request)
        return catalog()

    @app.get(base + "/options")
    def options(request: Request, project_id: str, scope_id: str | None = None) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            try:
                s = principal(db, a, project_id, scope_id or project_id)
            except WebUIError:
                return dict(enabled=False)
            available = models(store, db, s)
            saving = ai_management.auto_save(db)
            planning = planning_enabled(db)
            scopes, _ = jobs.iam._graph(db, s.user)
            title = (
                scopes[s.project]["name"]
                + " ／ "
                + (scopes[s.scope]["name"] if s.scope != s.project else "Project 全体")
            )
        try:
            key(store)
        except WebUIError:
            return dict(
                enabled=True, models=[], results=[], reason="保護鍵が未設定です。"
            )
        results, clipped = lookup(jobs, s, mark_synthetic=True)
        with store.read_snapshot() as db:
            recheck(jobs, db, s)
        return dict(
            enabled=True,
            models=available,
            auto_save=saving,
            planning=planning,
            scope_title=title,
            results=results,
            truncated=clipped,
            templates=TEMPLATES,
            health_questions={k: list(v) for k, v in HEALTH_QUESTIONS.items()},
            synthetic_questions={k: list(v) for k, v in SYNTHETIC_QUESTIONS.items()},
        )

    @app.get(base + "/rows")
    def rows(
        request: Request,
        project_id: str,
        scope_id: str,
        ref: Handle,
        offset: int = 0,
        generation: Handle | None = None,
        evidence_model: str | None = None,
        finding: Handle | None = None,
        refresh_results: bool = False,
    ) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            s = principal(db, a, project_id, scope_id)
        if offset < 0:
            denied("AI_INVALID_INPUT", 422)
        data = checklist(jobs, s, ref, expected_sha=generation, refresh=refresh_results)
        if evidence_model is not None:
            from .ai_saved_evidence import catalog, choices

            with store.read_snapshot() as db:
                spec = provider.resolve(db, s, evidence_model)
                if not spec[2]._sanitized_evidence or "investigate" not in spec[2].allowed(s):
                    denied()
            if finding is None:
                result = catalog(jobs, s, data)
                with store.read_snapshot() as db:
                    recheck(jobs, db, s)
                    if provider.resolve(db, s, evidence_model) != spec:
                        denied("AI_STALE", 409)
                return result
            if offset >= len(data) or data[offset]["row_ref"] != finding:
                denied("AI_STALE", 409)
            return choices(jobs, s, data[offset])
        return dict(
            items=[
                {k: v for k, v in r.items() if k != "resource_key"}
                for r in data[offset : offset + 50]
            ],
            total=len(data),
            devices=sorted({row["device"] for row in data}),
        )

    @app.post(base + "/comparison-candidate")
    def comparison(request: Request, project_id: str, body: ComparisonCandidate) -> dict:
        from .ai_saved_evidence import comparison_candidate

        a = session(request)
        with store.read_snapshot() as db:
            s = principal(db, a, project_id, body.scope_id)
            spec = provider.resolve(db, s, body.model_id)
            model = spec[2]
            if (not planning_enabled(db) or "investigate" not in model.allowed(s)
                    or model._health < 4 or not model._diagnostics or not model._sanitized_evidence):
                denied()
        result = comparison_candidate(jobs, s, body)
        with store.read_snapshot() as db:
            recheck(jobs, db, s)
            if not planning_enabled(db) or provider.resolve(db, s, body.model_id) != spec:
                denied("AI_STALE", 409)
        return result

    @app.post(base + "/conversations", status_code=201)
    def create(request: Request, project_id: str, body: OpenChat) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            s = principal(db, a, project_id, body.scope_id or project_id)
            spec = provider.resolve(db, s, body.model_id)
            from .ai_investigation import validate_selection

            previous = validate_selection(jobs, db, a, s, spec, body)
            if body.scoped and (not body.guided or body.evidence_page != 1):
                denied("AI_INVALID_INPUT", 422)
            if body.guided and (body.row_ref or body.purpose != "investigate"
                                or not body.materials or body.health_level != 4):
                denied("AI_INVALID_INPUT", 422)
            if (body.agent or body.guided) and not planning_enabled(db):
                denied()
        parent = None
        if body.agent and (body.purpose != "survey" or body.parent_turn):
            denied("AI_INVALID_INPUT", 422)
        if body.focus and (
            body.purpose in MANUAL or body.purpose == "survey" or body.row_ref
        ):
            denied("AI_INVALID_INPUT", 422)
        if body.saved_parent:
            from . import ai_history

            if not body.parent_turn:
                denied("AI_INVALID_INPUT", 422)
            parent = ai_history.resume(
                jobs, a, body.parent_turn, requested_refs=body.refs, refresh=body.refresh_results
            )
        if body.purpose == "survey":
            if not spec[2]._survey:
                denied()
            if (
                not body.scope_id
                or body.refs
                or body.devices
                or body.row_ref
                or body.health_level is not None
                or body.health_fields
            ):
                denied("AI_INVALID_INPUT", 422)
            pin, _, _ = ai_survey.snapshot(
                jobs, s, request.cookies.get("alred_session", "")
            )
        elif body.purpose not in spec[2].allowed(s):
            denied("AI_INVALID_INPUT", 422)
        elif body.purpose in MANUAL:
            if (
                body.health_level is not None
                or body.health_fields
                or body.devices
                or body.refs
                or body.row_ref
                or "scope_id" in body.model_fields_set
                or spec[1].cloud
                and not spec[2]._cloud_authorized
            ):
                denied("AI_INVALID_INPUT", 422)
        else:
            if (
                not body.scope_id
                or len(set(body.refs)) != len(body.refs)
                or len(body.refs) != (2 if body.purpose == "compare" else 1)
                or body.purpose == "compare"
                and body.row_ref
            ):
                denied("AI_INVALID_INPUT", 422)
            level = body.health_level or 0
            fields = set(body.health_fields)
            if (
                len(fields) != len(body.health_fields)
                or level < 2
                and fields
                or level < 3
                and fields.intersection({"names", "peers"})
                or "peers" in fields
                and "names" not in fields
            ):
                denied("AI_DISCLOSURE_DENIED", 422)
            synthetic = spec[2].synthetic_only(s, body.model_dump())
            ids = {lookup(jobs, s, ref, synthetic=synthetic, refresh=body.refresh_results)[0]
                   for ref in body.refs}
            if len(ids) != len(body.refs):
                denied("AI_INVALID_INPUT", 422)
        with store.transaction("ai_open") as db:
            recheck(jobs, db, s)
            if provider.resolve(db, s, body.model_id) != spec:
                denied("AI_STALE", 409)
            selected = body.model_dump()
            if not body.refresh_results:
                selected.pop("refresh_results")
            if body.scoped or SANITIZED_MATERIALS.intersection(body.materials):
                selected["excerpt_version"] = 3
            if not body.scoped:
                selected.pop("scoped")
            if not body.guided:
                selected.pop("guided")
            if not body.agent:
                selected.pop("agent")
            if not body.related_ref:
                selected.pop("related_ref")
                selected.pop("related_devices")
            if not body.evidence_commands:
                selected.pop("evidence_commands")
            if (body.purpose == "investigate" and not body.row_ref
                    and body.health_level == 4 and "names" in body.health_fields
                    and spec[2]._sanitized_evidence and not spec[1].cloud
                    and not spec[2].restricted(s)):
                selected["local_investigation"] = True
            # Preserve the request-key identity of conversations opened before 03.17.
            if not SANITIZED_MATERIALS.intersection(body.materials):
                selected.pop("evidence_devices")
                selected.pop("evidence_page")
            if body.parent_turn:
                from .ai_investigation import parent_thread

                thread, chapter = parent_thread(jobs, db, a, s, body, parent)
                selected["thread"] = thread
                if chapter:
                    selected["parent_manual"] = dict(
                        id=chapter["id"], index=chapter["index"]
                    )
                if not spec[1].cloud and not spec[2].restricted(s):
                    selected["local_followup"] = True
            if previous:
                selected["prior_answer"] = previous
            if body.purpose == "survey":
                selected["pin"] = pin
            if body.refs:
                selected["fit_input"] = True
                selected["input_bytes"] = spec[2].input_limit
            return turns.open_chat(jobs, db, s, spec, selected)

    @app.post(prefix + "/conversations/{cid}/preview")
    def preview(request: Request, cid: str, body: Preview) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            c, s, spec = turns.conversation(jobs, db, cid, a)
            prior = None
            if c["purpose"] == "survey":
                prior = ai_survey.previous(store, db, c, body.previous_turn)
            elif body.previous_turn:
                denied("AI_INVALID_INPUT", 422)
        return turns.preview(
            jobs,
            c,
            s,
            spec,
            body.question,
            body.template_id,
            prior=prior,
            output_limit=body.output_limit,
            thinking=body.thinking,
        )

    @app.post(prefix + "/turns/{tid}/survey")
    def survey(request: Request, tid: str, body: SurveyPage) -> dict:
        return ai_survey.report(
            jobs,
            session(request),
            request.cookies.get("alred_session", ""),
            tid,
            body.page,
            body.detail,
            body.group_page,
        )

    @app.post(prefix + "/conversations/{cid}/turns", status_code=202)
    def start(request: Request, cid: str, body: Turn, if_match: str = Header()) -> dict:
        a = session(request)
        with store.transaction("ai_enqueue") as db:
            c, _, spec = turns.conversation(jobs, db, cid, a)
            server = spec[1]
            selection = turns.selection(store, c)
            level = selection.get("health_level") or 0
            cloud_question = server.cloud and (c["purpose"] in MANUAL or bool(level))
            if (
                body.survey_confirmed != (c["purpose"] == "survey")
                or body.health_confirmed != level
                or body.scoped_confirmed != bool(selection.get("scoped"))
                or body.guided_confirmed != bool(selection.get("guided"))
                or body.materials_confirmed != bool(selection.get("materials"))
                or body.plaintext_confirmed != server.standard_http
                or body.cloud_confirmed != cloud_question
            ):
                denied("AI_DISCLOSURE_DENIED", 422)
            return turns.enqueue(
                jobs,
                db,
                c,
                body.preview_id,
                body.request_key,
                if_match.strip('"'),
                timeout=body.timeout,
                save=body.auto_save,
                retry=body.retry_of,
            )

    @app.post(prefix + "/conversations/{cid}/close")
    def close(
        request: Request, cid: str, body: Empty, if_match: str = Header()
    ) -> dict:
        a = session(request)
        with store.transaction() as db:
            c, _, _ = turns.conversation(jobs, db, cid, a)
            if (
                if_match.strip('"') != str(c["revision"])
                or db.execute(
                    """SELECT 1 FROM ai_turn t JOIN jobs j ON j.id=t.id
            WHERE t.conversation=? AND j.state IN ('queued','running','cancel_requested')""",
                    (cid,),
                ).fetchone()
            ):
                denied("AI_STALE", 409)
            db.execute("DELETE FROM ai_conversation WHERE id=?", (cid,))
            store.audit(db, c["subject"], "ai.close", "success", cid)
            return dict(state="closed")

    @app.post(prefix + "/turns/{tid}/extend")
    def extend(request: Request, tid: str, body: Extension) -> dict:
        actor = session(request)
        with store.transaction() as db:
            return ai_wait.extend(jobs, db, actor, tid, body.expected, body.timeout)

    @app.post(prefix + "/turns/{tid}/cancel", status_code=202)
    def cancel(request: Request, tid: str, body: Empty) -> dict:
        a = session(request)
        with store.transaction() as db:
            job, *_ = turns.load(jobs, db, tid, a)
            state = job["state"]
            if state in ("queued", "running"):
                state = "cancelled" if state == "queued" else "cancel_requested"
                jobs.transition(db, job, state, a["user_id"])
            return dict(state=state)

    @app.get(prefix + "/turns/{tid}/resume")
    def resume_activity(request: Request, tid: str, revise: bool = False) -> dict:
        from .store import iso

        actor = session(request)
        with store.read_snapshot() as db:
            job, turn, c, s, spec = turns.load(jobs, db, tid, actor)
            timing = ai_wait.status(db, tid, store.clock())
        survey = c["purpose"] == "survey"
        # A status read has no dependency on the saved collection index. A survey
        # that finishes during this request is picked up by the normal turn poll.
        status_only = survey and job["state"] != "succeeded"
        if revise:
            if job["state"] not in {
                "cancelled",
                "failed",
                "interrupted",
                "aborted",
                "unknown",
            }:
                denied("AI_STALE", 409)
            status_only = False
        draft = dict(
            project=c["project"],
            scope=c["scope"],
            model=c["model"],
            question="",
            purpose="inspect" if survey else c["purpose"],
            refs=[],
            devices=[],
            survey=survey,
            agent=survey and bool(turns.selection(store, c).get("agent")),
            live=dict(
                turn=tid,
                path="ai/conversations/" + c["id"] + "/",
                revision=c["revision"],
                expires=iso(c["expires"]),
                elapsed=max(0, store.clock() - job["created"]),
                timeout=timing["timeout"] if timing else spec[1].timeout,
                saved=bool(timing and timing["saved"]),
                status_only=status_only,
                count=None,
                aggregated=False,
                previous=None,
            ),
        )
        if status_only:
            return draft
        body = unseal(store, turns.context(c, turn["preview"]), turn["body"])
        data = turns.validate(jobs, c, s, spec, body)
        if survey:
            ai_survey.snapshot(
                jobs,
                s,
                request.cookies.get("alred_session"),
                turns.selection(store, c)["pin"],
            )
        answer = (
            unseal(store, turns.context(c, tid), turn["answer"])
            if survey and turn["answer"]
            else {}
        )
        with store.read_snapshot() as db:
            _, latest, current, _, _ = turns.load(jobs, db, tid, actor)
            if revise and survey:
                prior = ai_survey.previous(
                    store, db, current, (body.get("prior") or {}).get("turn")
                )
                if prior != body.get("prior"):
                    denied("AI_STALE", 409)
            if (
                latest["answer"] != turn["answer"]
                or current["revision"] != c["revision"]
            ):
                denied("AI_STALE", 409)
        if not survey and c["purpose"] not in MANUAL:
            selected = turns.selection(store, c)
            draft.update(
                refs=selected["refs"],
                focus=selected.get("focus"),
                devices=selected["devices"],
                health_level=selected.get("health_level"),
                health_fields=selected.get("health_fields", []),
            )
            if not selected.get("row_ref") and selected.get("materials"):
                draft.update(scoped=bool(selected.get("scoped")),
                             materials=[k for k in selected["materials"] if k != "previous"],
                             related_ref=selected.get("related_ref"),
                             related_devices=selected.get("related_devices", []),
                             evidence_devices=selected["evidence_devices"],
                             evidence_commands=selected.get("evidence_commands", []),
                             evidence_page=selected["evidence_page"])
            if selected.get("row_ref"):
                row = data["sources"][0]
                draft["seed"] = dict(
                    id=row["job"],
                    artifact=row["artifact"],
                    fabric=row.get("fabric"),
                    position=row["position"],
                    status=row["status"],
                )
        draft["question"] = data["question"]
        draft["live"].update(
            count=data.get("count"),
            aggregated="receipt" in answer,
            previous=(body.get("prior") or {}).get("turn"),
        )
        return draft

    @app.get(prefix + "/turns/{tid}")
    def result(request: Request, tid: str) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            job, turn, c, s, spec = turns.load(jobs, db, tid, a)
            timing = ai_wait.status(db, tid, store.clock())
            feedback = provider.decision_feedback(db, tid) if job["error"] == "AI_INVALID_SCHEMA" else {}
            steps = {r["step"]: r for r in response_steps(db, tid)}
            usage = [
                {**dict(r), **steps.get(r["step"], {})}
                for r in db.execute(
                    """SELECT u.step,u.tokens,u.cost,u.state,m.input,m.output FROM ai_usage u
                    LEFT JOIN ai_meter m USING(turn,step) WHERE u.turn=? ORDER BY u.step""",
                    (tid,),
                )
            ]
        state = {
            "succeeded": "completed",
            "cancel_requested": "cancelling",
            "queued": "received",
        }.get(job["state"], job["state"])
        reply = dict(
            turn_id=tid, timing=timing, state=state, usage=usage, error=job["error"], **feedback
        )
        if state == "completed":
            body = unseal(store, turns.context(c, turn["preview"]), turn["body"])
            data = turns.validate(jobs, c, s, spec, body)
            if c["purpose"] == "survey":
                answer = unseal(store, turns.context(c, tid), turn["answer"])
                with store.read_snapshot() as db:
                    turns.load(jobs, db, tid, a)
                return dict(**reply, plan=answer["plan"])
            facts = display_rows(jobs, s, data)
            answer = unseal(store, turns.context(c, tid), turn["answer"])
            with store.read_snapshot() as db:
                turns.load(jobs, db, tid, a)
                turns.confirm_sources(jobs, db, s, data["sources"])
            reply.update(
                **provider.reviewed_answer(c["purpose"], answer),
                manual=data["manual"],
                general=data.get("general", False),
                facts=facts,
                sent_facts=turns.sent_facts(data),
                summary=data.get("summary"),
                truncated=data["truncated"],
            )
        return reply

    @app.get(prefix + "/evidence/{evidence}")
    def evidence(request: Request, evidence: str, turn_id: str) -> dict:
        reply = result(request, turn_id)
        if evidence not in reply.get("citations", []):
            denied("AI_NOT_FOUND", 404)
        if reply["manual"]:
            return dict(kind="manual", **reply["manual"])
        for row in reply["facts"]:
            if row["row_ref"] == evidence:
                return dict(kind="health", **row)
        denied("AI_NOT_FOUND", 404)

    @app.get(prefix + "/turns/{tid}/events")
    def events(request: Request, tid: str):
        a = session(request)
        with store.read_snapshot() as db:
            job, *_ = turns.load(jobs, db, tid, a)
            seq = job["revision"]
        event = "completed" if job["state"] == "succeeded" else "progress"
        data = json.dumps(dict(state=job["state"]))
        line = (
            f"id: {seq}\nevent: {event}\ndata: {data}\n\n"
            if request.headers.get("last-event-id") != str(seq)
            else ": alive\n\n"
        )
        return Response("retry: 2000\n" + line, media_type="text/event-stream")
