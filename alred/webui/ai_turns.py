"""Short-lived encrypted conversations. No text or credentials in jobs."""

import hashlib
import json
import secrets
from . import ai_provider as provider, ai_usage, ai_survey, ai_survey_plan
from .ai_disclosure import MANUAL, material
from .ai_health import confirm_sources
from .ai_profiles import for_question
from . import ai_wait
from .ai_manual import guidance, candidates
from .ai_store import denied, seal, unseal
from .ai_subject import capped_expiry, subject
from .audit_usage import require_capacity
from ..investigation import Investigation, MAX_STEPS
from .config import WebUIError
from .store import iso


def context(c, part):
    return json.dumps([1, c["subject"], c["id"], c["binding"], part])


def conversation(jobs, db, cid, actor=None):
    c = db.execute("SELECT * FROM ai_conversation WHERE id=?", (cid,)).fetchone()
    if (
        not c
        or c["expires"] <= jobs.store.clock()
        or (
            actor is not None
            and (actor["user_id"] != c["subject"] or actor["id"] != c["session"])
        )
    ):
        denied("AI_NOT_FOUND", 404)
    s = subject(jobs, db, c["subject"], c["project"], c["scope"], "chat", c["session"])
    spec = provider.resolve(db, s, c["model"])
    if c["purpose"] in ("survey", "investigate") and (
        (options := selection(jobs.store, c)).get("agent") or options.get("guided")
    ):
        from .ai_preferences import planning_enabled

        if not planning_enabled(db):
            denied("AI_STALE", 409)
    if c["binding"] != s.binding + spec[3] or not (
        spec[2]._survey
        if c["purpose"] == "survey"
        else c["purpose"] in spec[2].allowed(s)
    ):
        denied("AI_STALE", 409)
    return c, s, spec


def sent_facts(data):
    """Only the confirmed table, never duplicate diagnostic attachments."""
    return [{k: v for k, v in row.items() if k != "materials"} for row in data["items"]]


def selection(store, c):
    return unseal(store, context(c, "selection"), c["selection"])


def open_chat(jobs, db, s, spec, request):
    store = jobs.store
    now = store.clock()
    db.execute(
        "DELETE FROM ai_conversation WHERE expires<=? OR session NOT IN (SELECT id FROM sessions)",
        (now,),
    )
    c = db.execute(
        "SELECT * FROM ai_conversation WHERE subject=? AND request_key=?",
        (s.user, request["request_key"]),
    ).fetchone()
    if c:
        if (
            c["project"] != s.project
            or c["session"] != s.session
            or c["binding"] != s.binding + spec[3]
            or selection(store, c) != request
        ):
            denied("AI_KEY_CONFLICT", 409)
    else:
        if (
            db.execute(
                "SELECT count(*) FROM ai_conversation WHERE subject=?", (s.user,)
            ).fetchone()[0]
            >= 100
        ):
            denied("AI_LIMIT", 429)
        cid = secrets.token_hex(16)
        binding = s.binding + spec[3]
        expires = capped_expiry(
            s, now + (600 if request["purpose"] == "survey" else 1800)
        )
        data = seal(
            store,
            context(dict(subject=s.user, id=cid, binding=binding), "selection"),
            request,
        )
        db.execute(
            """INSERT INTO ai_conversation(id,subject,project,scope,session,purpose,model,binding,expires,request_key,selection)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cid,
                s.user,
                s.project,
                s.scope,
                s.session,
                request["purpose"],
                request["model_id"],
                binding,
                expires,
                request["request_key"],
                data,
            ),
        )
        store.audit(db, s.user, "ai.open", "success", cid)
        c = db.execute("SELECT * FROM ai_conversation WHERE id=?", (cid,)).fetchone()
    return dict(id=c["id"], revision=c["revision"], expires_at=iso(c["expires"]))


def preview(
    jobs,
    c,
    s,
    spec,
    question,
    template_id,
    *,
    prior=None,
    output_limit=None,
    thinking="auto",
):
    from .ai_management import auto_save

    store = jobs.store
    with store.read_snapshot() as db:
        saving = auto_save(db)
        server, time_revision = ai_wait.policy(db, spec[0], spec[1])
        model = for_question(server, spec[2], c["purpose"], output_limit, thinking)
        current, _, _ = conversation(jobs, db, c["id"])
        if current["revision"] != c["revision"]:
            denied("AI_STALE", 409)
        previous = db.execute(
            "SELECT 1 FROM ai_preview WHERE conversation=?", (c["id"],)
        ).fetchone()
    if previous:
        with store.transaction("ai_preview") as db:
            current, _, _ = conversation(jobs, db, c["id"])
            if current["revision"] != c["revision"]:
                denied("AI_STALE", 409)
            db.execute("DELETE FROM ai_preview WHERE conversation=?", (c["id"],))
    selected = selection(store, c)
    restricted = spec[2].restricted(s)
    if (
        selected["purpose"] in MANUAL
        and not restricted
        and template_id is None
        and {"manual", "free"} <= s.permits
    ):
        tip = guidance(question)
        if tip:
            return tip
    pid = secrets.token_hex(16)
    problems = {}
    data = (
        ai_survey.material(jobs, s, selected, question, template_id, prior)
        if c["purpose"] == "survey"
        else material(
            jobs,
            s,
            selected,
            restricted
            if c["purpose"] in MANUAL
            else spec[2].synthetic_only(s, selected),
            question,
            template_id,
            salt=pid,
            problems=problems,
            cloud_question=spec[2]._cloud_authorized and c["purpose"] in MANUAL,
        )
    )
    if not data:
        hits = candidates(question)
        return dict(
            state="unverified",
            reason="複数の資料が該当します。調べたい項目を選んでください。"
            if hits
            else "該当する資料がありません。ヘルプから探すか、操作名を具体的に入力してください。",
            suggestions=[c["terms"][0] + "について教えてください" for c in hits[:5]],
        )
    provider.credential(store, spec[0], spec[1])
    investigation = Investigation.approved(data) if selected.get("guided") else None
    provider.request(server, model, c["purpose"], data, investigation=investigation)
    if investigation and selected.get("scoped"):
        # Reserve room for a useful first read without serializing the entire scope.
        investigation.read([1])
        provider.request(server, model, c["purpose"], data, investigation=investigation)
    elif investigation:
        # Check the cumulative request before the first billable call. No network I/O.
        ids = list(investigation.catalog)
        if len(ids) > (MAX_STEPS - 1) * 64:
            denied("AI_NARROW_SCOPE", 422)
        for start in range(0, len(ids), 64):
            investigation.select(ids[start:start + 64])
        provider.request(server, model, c["purpose"], data, investigation=investigation)
    elif c["purpose"] not in MANUAL and c["purpose"] != "survey":
        provider.request(server, model, c["purpose"], data, "x" * 128)
    expires = min(store.clock() + 300, c["expires"])
    body = seal(
        store,
        context(c, pid),
        dict(
            output_limit=model.output,
            thinking=model.reasoning_effort,
            time_revision=time_revision,
            prior=prior,
            question=question,
            template_id=template_id,
            data=data,
            expires=expires,
            salt=pid,
        ),
    )
    with store.transaction("ai_preview") as db:
        current, _, _ = conversation(jobs, db, c["id"])
        if c["revision"] != current["revision"]:
            denied("AI_STALE", 409)
        confirm_sources(jobs, db, s, data["sources"])
        db.execute("DELETE FROM ai_preview WHERE conversation=?", (c["id"],))
        db.execute(
            "INSERT INTO ai_preview VALUES(?,?,?,?,?)",
            (pid, c["id"], c["revision"], expires, body),
        )
        store.audit(db, s.user, "ai.preview", "success", pid)
    calls = 1 if c["purpose"] in MANUAL or c["purpose"] == "survey" else 2
    if investigation:
        calls = MAX_STEPS
    maximum = model.maximum * calls
    return dict(
        state="ready",
        preview_id=pid,
        expires_at=iso(expires),
        destination=spec[1].host,
        upstream=spec[1].upstream,
        deployment=spec[1].deployment,
        scheme=spec[1].scheme,
        http_usage=spec[1].http_usage,
        port=spec[1].port,
        model=spec[2].name,
        timeout=server.timeout,
        max_timeout=server.ceiling,
        output_limit=model.output,
        output_max=spec[2].output,
        thinking=model.reasoning_effort,
        auto_save=saving,
        max_tokens=maximum,
        max_cost=calls * model.max_cost,
        **({"guided_steps": calls} if investigation else {}),
        **(dict(data, evidence_slice=dict(data["evidence_slice"], problems=problems)) if problems else data),
    )


def validate(jobs, c, s, spec, body):
    selected = selection(jobs.store, c)
    current = (
        ai_survey.material(
            jobs, s, selected, body["question"], body["template_id"], body["prior"]
        )
        if c["purpose"] == "survey"
        else material(
            jobs,
            s,
            selected,
            spec[2].restricted(s)
            if c["purpose"] in MANUAL
            else spec[2].synthetic_only(s, selected),
            body["question"],
            body["template_id"],
            pinned=True,
            salt=body.get("salt"),
            cloud_question=spec[2]._cloud_authorized and c["purpose"] in MANUAL,
        )
    )
    if current != body["data"]:
        denied("AI_STALE", 409)
    return current


def enqueue(jobs, db, c, pid, key, match, *, timeout=None, save=False, retry=None):
    store = jobs.store
    now = store.clock()
    old = db.execute(
        "SELECT * FROM ai_turn WHERE conversation=? AND request_key=?", (c["id"], key)
    ).fetchone()
    if old:
        if old["preview"] != pid:
            denied("AI_KEY_CONFLICT", 409)
        return dict(turn_id=old["id"], job_id=old["id"])
    row = db.execute(
        "SELECT * FROM ai_preview WHERE id=? AND conversation=? AND expires>? AND revision=?",
        (pid, c["id"], now, c["revision"]),
    ).fetchone()
    if not row or match != str(c["revision"]):
        denied("AI_STALE", 409)
    confirmed = unseal(store, context(c, pid), row["body"])
    if c["purpose"] == "survey":
        prior = confirmed["prior"]
        ai_survey.previous(store, db, c, prior["turn"] if prior else None)
    busy, total = db.execute(
        """SELECT count(*) FILTER(WHERE actor=?),count(*) FROM jobs WHERE
    state IN ('queued','running','cancel_requested') AND json_extract(payload,'$.kind')='ai-turn'""",
        (c["subject"],),
    ).fetchone()
    if busy or total >= 4:
        denied("AI_BUSY", 429)
    require_capacity(store, additional_bytes=1024**2)
    tid = secrets.token_hex(16)
    payload = dict(kind="ai-turn", project=c["project"], scope_id=c["scope"], turn=tid)
    db.execute(
        "INSERT INTO ai_turn(id,conversation,request_key,preview,body) VALUES(?,?,?,?,?)",
        (tid, c["id"], key, pid, row["body"]),
    )
    db.execute("DELETE FROM ai_preview WHERE id=?", (pid,))
    db.execute("UPDATE ai_conversation SET revision=revision+1 WHERE id=?", (c["id"],))
    db.execute(
        """INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated)
        VALUES(?,?,?,?,?,?,'queued',?,?)""",
        (
            tid,
            c["subject"],
            c["project"],
            "ai:" + tid,
            hashlib.sha256(pid.encode()).hexdigest(),
            json.dumps(payload),
            now,
            now,
        ),
    )
    _, s, (pid, server, model, _) = conversation(jobs, db, c["id"])
    from . import ai_history, ai_management

    server, time_revision = ai_wait.policy(db, pid, server)
    if confirmed.get("time_revision", 0) != time_revision:
        denied("AI_STALE", 409)
    selection_data = selection(store, c)
    if selection_data.get("materials"):
        confirm_sources(jobs, db, s, confirmed["data"]["sources"])
    timeout = timeout or server.timeout
    if timeout > server.ceiling:
        denied("AI_INVALID_INPUT", 422)
    if retry:
        ai_history.verify_retry(store, db, c, retry)
    if save:
        if not ai_management.auto_save(db):
            denied("AI_STALE", 409)
        ai_history.capture(
            store, db, tid, c, s, server, model, selection_data, row, retry
        )
    maximum = server.ceiling if server.allow_extension else timeout
    # Include the confirmation/queue window and time to inspect the result.
    expires = max(c["expires"], capped_expiry(s, row["expires"] + maximum + 120))
    db.execute("UPDATE ai_conversation SET expires=? WHERE id=?", (expires, c["id"]))
    level = selection_data.get("health_level") or 0
    ai_usage.begin(
        db,
        tid,
        s,
        now,
        c["purpose"],
        dict(
            output_limit=confirmed.get("output_limit", model.output),
            output_max=model.output,
            thinking=confirmed.get("thinking", model.reasoning_effort),
            initial_timeout=timeout,
            timeout=timeout,
            extend_to=maximum,
            selectable=server.ceiling,
            retry_of=retry,
            kind=server.kind,
            api=server.api,
            deployment=server.deployment,
            scheme=server.scheme,
            http_usage=server.http_usage,
            plaintext_confirmed=server.standard_http,
            version=model.version,
            tools=0,
            guided=bool(selection_data.get("guided")),
            health_level=level,
            health_fields=selection_data.get("health_fields", []),
            materials=selection_data.get("materials", []),
            materials_confirmed=bool(selection_data.get("materials")),
            disclosure="survey_v1"
            if c["purpose"] == "survey"
            else f"health_v1_L{level}"
            if level
            else "cloud_question"
            if server.cloud and c["purpose"] in MANUAL
            else "synthetic"
            if model.synthetic_only(s, selection_data)
            else "local",
            scope=s.scope,
            confirmed=True,
        ),
        pid,
        c["model"],
    )
    store.audit(db, c["subject"], "ai.queued", "success", tid)
    return dict(job_id=tid, turn_id=tid, expires_at=iso(expires))


def load(jobs, db, tid, actor=None):
    turn = db.execute("SELECT * FROM ai_turn WHERE id=?", (tid,)).fetchone()
    if not turn:
        denied("AI_NOT_FOUND", 404)
    c, s, spec = conversation(jobs, db, turn["conversation"], actor)
    job = db.execute("SELECT * FROM jobs WHERE id=?", (tid,)).fetchone()
    if not job or job["actor"] != s.user or job["project"] != s.project:
        denied()
    return job, turn, c, s, spec


def eligible(jobs, db, row):
    try:
        load(jobs, db, row["id"])
        return True
    except WebUIError:
        return False


def execute(jobs, tid, checkpoint):
    """Run inference and return a writer for the worker's success transaction."""
    store = jobs.store
    from .ai_wait import Budget

    with store.read_snapshot() as db:
        _, turn, c, s, spec = load(jobs, db, tid)
    body = unseal(store, context(c, turn["preview"]), turn["body"])
    if store.clock() >= body["expires"]:
        denied("AI_STALE", 409)
    _, server, model, _ = spec
    # Only use the authenticated preview for generation. Keep the original
    # authorization snapshot intact for the in-flight route checks.
    if "output_limit" in body:
        model = model.model_copy(
            update={
                "output": body["output_limit"],
                "reasoning_effort": body["thinking"],
            }
        )
        model.check(server)
    effective = (spec[0], server, model, spec[3])
    budget = Budget(store, tid, server)
    call = None

    def check():
        checkpoint()
        budget.deadline()

    guided = body["data"].get("evidence_slice", {}).get("investigation")
    investigation = Investigation.approved(body["data"]) if guided else None
    for step in range(1, (MAX_STEPS if investigation else 2) + 1):
        check()
        data = validate(jobs, c, s, spec, body)
        survey = c["purpose"] == "survey"
        tool = not investigation and not survey and c["purpose"] not in MANUAL and step == 1
        allowed = (
            {data["manual"]["id"]}
            if data["manual"]
            else {r["row_ref"] for r in data["items"]}
        )
        payload = provider.request(server, model, c["purpose"], data, call, investigation=investigation)
        secret = provider.credential(store, spec[0], server)
        require_capacity(store, additional_bytes=1024**2)
        check()
        with store.transaction("ai_reserve") as db:
            if store.clock() >= body["expires"]:
                denied("AI_STALE", 409)
            if load(jobs, db, tid)[0]["state"] != "running":
                denied()
            confirm_sources(jobs, db, s, data["sources"])
            provider.reserve(store, db, s, tid, step, c["model"], effective)
            db.execute(
                """UPDATE ai_activity SET detail=json_set(detail,'$.sources',?,'$.rows',?,
              '$.tools',?,'$.step',?,'$.phase','connecting') WHERE id=?""",
                (len(data["sources"]), len(data["items"]),
                 len(investigation.rounds) if investigation else step - 1, step, tid),
            )
        counts = raw = None
        not_sent = False
        try:
            # The transport checks once before sending and then while waiting.
            # A second tool round must independently meet the preview deadline.
            before_send = True
            reported_wait = False

            def check_send():
                nonlocal before_send, reported_wait
                check()
                if not before_send and not reported_wait:
                    reported_wait = True
                    ai_wait.mark_waiting(store, tid, step)
                if before_send and (
                    survey or any("materials" in r for r in data["items"])
                ):
                    validate(jobs, c, s, spec, body)
                with store.read_snapshot() as db:
                    current_job, _, _, _, current_spec = load(jobs, db, tid)
                    if (
                        current_job["state"] != "running"
                        or current_spec != spec
                        or before_send
                        and store.clock() >= body["expires"]
                    ):
                        denied("AI_STALE", 409)
                    confirm_sources(jobs, db, s, data["sources"])
                provider.credential(store, spec[0], server)
                before_send = False

            # Only the receive socket may wait until the authorized ceiling.
            check_send.receive_until = budget.started + budget.maximum
            raw = provider.exchange(
                server, secret, payload, budget.deadline(), check_send
            )
            counts = provider.usage(raw, server.responses)
        except WebUIError as exc:
            not_sent = exc.code in provider.UNSENT_ERRORS
            raise
        finally:
            with store.transaction("ai_settle") as db:
                state = provider.settle(
                    store,
                    db,
                    s,
                    tid,
                    step,
                    model,
                    counts,
                    raw=raw,
                    responses=server.responses,
                    not_sent=not_sent,
                )
        check()
        if state != "confirmed":
            if provider.finish_reason(raw, server.responses) == "length":
                denied("AI_OUTPUT_LIMIT", 502)
            denied("AI_UNKNOWN_OUTCOME", 409)
        result = (
            dict(
                plan=ai_survey_plan.parse(
                    raw, model, data["question"], data["previous"], agent=data.get("agent", False)
                )
            )
            if survey
            else provider.parse(
                raw, server.responses, tool, allowed, general=data.get("general", False), investigation=investigation
            )
        )
        if investigation and result is None:
            continue
        if tool:
            call = result
            continue
        validate(jobs, c, s, spec, body)
        result = provider.reviewed_answer(c["purpose"], result)
        answer = seal(store, context(c, tid), result)

        def publish(db):
            # An interrupted Job must never leave an answer in either history.
            if load(jobs, db, tid)[0]["state"] != "running":
                denied()
            confirm_sources(jobs, db, s, data["sources"])
            db.execute("UPDATE ai_turn SET answer=? WHERE id=?", (answer, tid))
            from .ai_history import update_answer

            update_answer(store, db, s, tid, result)

        return publish
    denied("AI_INVALID_RESPONSE", 502)
