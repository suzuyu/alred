"""Owner-only encrypted snapshots. Recheck references outside the SQLite writer."""

from dataclasses import replace
from pydantic import Field
from fastapi import Request, Header, Query
from . import ai_keys, ai_turns, ai_provider, ai_health, ai_survey, ai_manual
from .ai_disclosure import display_rows, material, MANUAL, validate
from .ai_registry import ID, match, Strict, record, profile
from .ai_store import denied, unseal
from .ai_subject import capped_expiry, subject, recheck
from .audit_usage import require_capacity
from .config import WebUIError

from .ai_preferences import history_limits, history_route
from .ai_profiles import SANITIZED_MATERIALS

FAILED = {"failed", "interrupted", "aborted", "cancelled", "unknown"}


class Continue(Strict):
    request_key: ID


class Save(Strict):
    turn_id: ID


def verify_retry(store, db, c, tid):
    job = db.execute(
        "SELECT state, actor, project FROM jobs WHERE id=?", (tid,)
    ).fetchone()
    if (
        not job
        or job["actor"] != c["subject"]
        or job["project"] != c["project"]
        or job["state"] not in FAILED
    ):
        denied("AI_STALE", 409)
    if db.execute(
        "SELECT 1 FROM ai_turn WHERE id=? AND conversation=?", (tid, c["id"])
    ).fetchone():
        return
    row = fetch(store, db, c["subject"], tid)
    if any(row[k] != c[k] for k in ("scope", "project", "model", "purpose")):
        denied("AI_STALE", 409)


def save_expiry(db, s, now, sealed):
    limits = history_limits(db)
    n, size = db.execute(
        "SELECT count(*),coalesce(sum(length(body)),0) FROM ai_saved WHERE subject=?",
        (s.user,),
    ).fetchone()
    if n >= limits.questions or size + len(sealed) > limits.capacity:
        denied("AI_LIMIT", 429)
    return capped_expiry(s, now + limits.days * 86400)


def capture(store, db, tid, c, s, server, model, selected, preview, retry):
    """Save only accepted, already checked input, atomically with the job."""
    now = store.clock()
    db.execute("DELETE FROM ai_saved WHERE expires<=?", (now,))
    body = unseal(store, ai_turns.context(c, preview["id"]), preview["body"])
    thread = selected.get("thread", c["id"])
    if retry:
        old = db.execute(
            "SELECT body FROM ai_saved WHERE id=? AND subject=?", (retry, s.user)
        ).fetchone()
        if old:
            thread = ai_keys.decrypt(
                store, db, ai_keys.saved_context(s.user, retry), old[0]
            ).get("thread", retry)
    policy = db.execute(
        "SELECT revision FROM ai_policy WHERE subject=? AND project=? AND scope=?",
        (s.user, s.project, s.scope),
    ).fetchone()[0]
    survey = c["purpose"] == "survey"
    contents = dict(
        thread=thread,
        binding=s.binding,
        policy=policy,
        route=history_route(db, c["model"], c["binding"][len(s.binding) :]),
        selection=selected,
        restricted=False
        if survey
        else model.restricted(s)
        if c["purpose"] in MANUAL
        else model.synthetic_only(s, selected),
        salt=body.get("salt"),
        cloud_question=server.cloud and c["purpose"] in MANUAL,
        question=body["question"],
        template=body["template_id"],
        data=body["data"],
        answer=None,
        prior=body.get("prior"),
        version=ai_survey.VERSION,
    )
    contents["selection"].pop("continuation", None)
    sealed = ai_keys.encrypt(store, db, ai_keys.saved_context(s.user, tid), contents)
    expires = save_expiry(db, s, now, sealed)
    db.execute(
        "INSERT INTO ai_saved VALUES(?,?,?,?,?,?,?,?,1,?)",
        (
            tid,
            s.user,
            s.project,
            s.scope,
            c["model"],
            c["purpose"],
            now,
            expires,
            sealed,
        ),
    )
    store.audit(db, s.user, "ai.save", "success", tid)


def update_answer(store, db, s, tid, result):
    # Never recreate deleted history if a response arrives after deletion.
    row = db.execute(
        "SELECT body FROM ai_saved WHERE id=? AND subject=? AND expires>?",
        (tid, s.user, store.clock()),
    ).fetchone()
    if not row:
        return
    aad = ai_keys.saved_context(s.user, tid)
    contents = ai_keys.decrypt(store, db, aad, row[0])
    contents["answer"] = result
    sealed = ai_keys.encrypt(store, db, aad, contents)
    size = db.execute(
        "SELECT coalesce(sum(length(body)),0) FROM ai_saved WHERE subject=? AND id<>?",
        (s.user, tid),
    ).fetchone()[0]
    if size + len(sealed) > history_limits(db).capacity:
        db.execute(
            "UPDATE ai_activity SET detail=json_set(detail,'$.answer_missing',1) WHERE id=?",
            (tid,),
        )
        store.audit(db, s.user, "ai.save", "failure", tid)
        return
    db.execute(
        "UPDATE ai_saved SET body=?, revision=revision+1 WHERE id=?", (sealed, tid)
    )


def summary(db, row, contents, s, now, job):
    ident = row["id"]
    state = job["state"] if job else "unknown"
    code = job["error"] if job and job["error"] else ""
    if code == "AI_PROVIDER_TIMEOUT":
        state = "timeout"
    if state == "succeeded" and not contents["answer"]:
        state = "incomplete"
    answered = state == "succeeded"
    if (
        answered
        and row["purpose"] == "survey"
        and "receipt" not in contents["answer"]
        and not contents["selection"].get("agent")
    ):
        state = "confirmation"
        answered = False
    title = contents.get("title") or contents["data"]["question"][:50]
    live = bool(
        db.execute(
            """SELECT 1 FROM ai_turn t JOIN ai_conversation c ON t.conversation=c.id
        WHERE t.id=? AND c.session=? AND c.subject=? AND c.expires>?""",
            (ident, s.session, s.user, now),
        ).fetchone()
    )
    return dict(
        id=ident,
        created=row["created"],
        expires=row["expires"],
        purpose=row["purpose"],
        revision=row["revision"],
        thread=contents.get("thread", ident),
        title=title,
        pinned=contents.get("pinned", False),
        state=state,
        answered=answered,
        live=job is not None and live and contents["binding"] == s.binding,
        error=code if code.startswith("AI_") and code.isidentifier() else "",
        **(ai_provider.decision_feedback(db, ident) if code == "AI_INVALID_SCHEMA" else {}),
        question=contents["data"]["question"],
    )


class ThreadDelete(Strict):
    revisions: dict[ID, int] = Field(min_length=1, max_length=1000)


class Label(Strict):
    title: str = Field(min_length=1, max_length=80)
    pinned: bool


def save(jobs, a, cid, tid, revision):
    store = jobs.store
    with store.read_snapshot() as db:
        job, turn, c, s, spec = ai_turns.load(jobs, db, tid, a)
        survey = c["purpose"] == "survey"
        failed = job["state"] in FAILED
        if (
            survey
            and not ai_turns.selection(store, c).get("agent")
            and not failed
            and (
                not turn["answer"]
                or "receipt"
                not in unseal(store, ai_turns.context(c, tid), turn["answer"])
            )
        ):
            denied()
        match(revision, c["revision"])
        route = history_route(db, c["model"], spec[3])
        if c["id"] != cid or (
            not failed and (job["state"] != "succeeded" or not turn["answer"])
        ):
            denied("AI_NOT_FOUND", 404)
        policy = db.execute(
            "SELECT revision FROM ai_policy WHERE subject=? AND project=? AND scope=?",
            (s.user, s.project, s.scope),
        ).fetchone()[0]
    body = unseal(store, ai_turns.context(c, turn["preview"]), turn["body"])
    data = ai_turns.validate(jobs, c, s, spec, body)
    contents = dict(
        thread=ai_turns.selection(store, c).get("thread", cid),
        binding=s.binding,
        policy=policy,
        route=route,
        selection=ai_turns.selection(store, c),
        restricted=False
        if survey
        else spec[2].restricted(s)
        if c["purpose"] in MANUAL
        else spec[2].synthetic_only(s, ai_turns.selection(store, c)),
        salt=body.get("salt"),
        cloud_question=spec[2]._cloud_authorized and c["purpose"] in MANUAL,
        question=body["question"],
        template=body["template_id"],
        data=data,
        answer=None
        if failed
        else unseal(store, ai_turns.context(c, tid), turn["answer"]),
    )
    if survey:
        contents["prior"] = body["prior"]
        contents["selection"].pop("continuation", None)
        contents["version"] = ai_survey.VERSION
    require_capacity(store, additional_bytes=1024**2)
    with store.transaction() as db:
        _, _, latest, _, _ = ai_turns.load(jobs, db, tid, a)
        match(revision, latest["revision"])
        ai_health.confirm_sources(jobs, db, s, data["sources"])
        old = db.execute(
            "SELECT expires FROM ai_saved WHERE id=? AND subject=?", (tid, s.user)
        ).fetchone()
        if old:
            return dict(id=tid, expires=old[0])
        now = store.clock()
        db.execute("DELETE FROM ai_saved WHERE expires<=?", (now,))
        sealed = ai_keys.encrypt(
            store, db, ai_keys.saved_context(s.user, tid), contents
        )
        expires = save_expiry(db, s, now, sealed)
        db.execute(
            "INSERT INTO ai_saved VALUES(?,?,?,?,?,?,?,?,1,?)",
            (
                tid,
                s.user,
                s.project,
                s.scope,
                c["model"],
                c["purpose"],
                now,
                expires,
                sealed,
            ),
        )
        store.audit(db, s.user, "ai.save", "success", tid)
    return dict(id=tid, expires=expires)


def fetch(store, db, uid, ident):
    row = db.execute(
        "SELECT * FROM ai_saved WHERE id=? AND subject=? AND expires>?",
        (ident, uid, store.clock()),
    ).fetchone()
    if not row:
        denied("AI_NOT_FOUND", 404)
    return row


def authorized_history(db, s, row):
    # Stopping inference preserves read access, changing the audience does not.
    target = record(db, "model", row["model"])
    model = profile(target, "model")
    parent = record(db, "provider", target["provider"])
    server = profile(parent, "provider")
    if not (server.audience.allows(db, s) and model.audience.allows(db, s)):
        denied()


def resume_settings(store, db, s, row, contents):
    """Derive a fresh draft ceiling. Never use the saved grant as authority."""
    try:
        pid, server, model, signature = ai_provider.resolve(db, s, row["model"])
        if history_route(db, row["model"], signature) != contents["route"]:
            return None
        ai_keys.read_credential(store, db, pid, server)
    except WebUIError:
        return None
    purpose = row["purpose"]
    if purpose == "survey":
        from .ai_preferences import planning_enabled

        if contents["selection"].get("agent") and not planning_enabled(db):
            return None
        return {} if model._survey else None
    if purpose not in model.allowed(s):
        return None
    if purpose in MANUAL:
        return {} if not server.cloud or model._cloud_authorized else None

    selected = contents["selection"]
    if selected.get("scoped"):
        from .ai_preferences import planning_enabled

        if not planning_enabled(db):
            return None
    level = selected.get("health_level")
    if not level:
        # Implicit Local L1 and explicitly synthetic conversations stay distinct.
        if model.synthetic_only(s, selected) != contents["restricted"]:
            return None
        if contents["question"] and model.restricted(s):
            return None
        return {}
    if not model._health:
        return None
    materials = selected.get("materials", [])
    if (
        level > model._health
        or (materials and not model._diagnostics)
        or (
            SANITIZED_MATERIALS.intersection(materials)
            and not model._sanitized_evidence
        )
        or (contents["question"] and model.restricted(s))
    ):
        return dict(reset_level=min(level, model._health))
    return {}


def read(
    jobs, a, ident, *, detail=False, token=None, page=0, index=None, group=0, pins=None
):
    store = jobs.store
    uid = a["user_id"]
    with store.read_snapshot() as db:
        row = fetch(store, db, uid, ident)
        s = subject(jobs, db, uid, row["project"], row["scope"], "chat", a["id"])
        survey = row["purpose"] == "survey"
        authorized_history(db, s, row)
        contents = ai_keys.decrypt(
            store, db, ai_keys.saved_context(uid, ident), row["body"]
        )
        job = db.execute(
            "SELECT state,error FROM jobs WHERE id=? AND actor=? AND project=?",
            (ident, uid, s.project),
        ).fetchone()
        info = summary(db, row, contents, s, store.clock(), job)
    # Earlier workers could persist an answer before the Job committed.
    # A stored body alone cannot authorize citations, follow-ups or a plan.
    if not job or job["state"] != "succeeded":
        contents["answer"] = None
    if survey:
        if not token or contents.get("version") != ai_survey.VERSION:
            denied("AI_STALE", 409)
        item = dict(
            info,
            narrowed=bool(contents["prior"]),
            relation=(contents["answer"] or {}).get("plan", {}).get("relation"),
        )
        pin = contents["selection"]["pin"]
        if detail and info["answered"] and contents["selection"].get("agent"):
            ai_survey.snapshot(jobs, s, token, pin)
            item.update(
                agent=contents["answer"]["plan"], question=contents["data"]["question"]
            )
        elif detail and info["answered"]:
            report, _ = ai_survey.compute(
                jobs,
                s,
                token,
                ident,
                pin,
                contents["answer"],
                contents["prior"],
                page,
                index,
                group,
            )
            item.update(report=report)
        elif pins is None:
            ai_survey.snapshot(jobs, s, token, pin)
        else:
            # One authenticated inventory snapshot per scope and listing.
            if s.binding not in pins:
                pins[s.binding], _, _ = ai_survey.snapshot(jobs, s, token)
            if pin != pins[s.binding]:
                denied("AI_STALE", 409)
    else:
        original = replace(s, evidence_binding=contents["binding"])
        item = read_answer(jobs, original, contents, info, detail)
    with store.read_snapshot() as db:
        fetch(store, db, uid, ident)
        recheck(jobs, db, s)
        authorized_history(db, s, row)
        if not survey:
            ai_health.confirm_sources(jobs, db, original, contents["data"]["sources"])
        settings = resume_settings(store, db, s, row, contents) if job else None
        item["can_resume"] = settings is not None
        if settings is not None:
            item.update(settings)
    return item, contents, s


def read_answer(jobs, original, contents, info, detail):
    selected = contents["selection"]
    expected = contents["data"]
    chapter = expected.get("manual")
    if chapter and chapter["index"] != ai_manual.DIGEST:
        # Reproduce the entire chapter from the verified current catalog below.
        # Only the catalog digest may differ. Never rewrite the saved snapshot.
        expected = dict(expected, manual=dict(chapter, index=ai_manual.DIGEST))
        parent = selected.get("parent_manual")
        if parent and parent["index"] == chapter["index"]:
            selected = dict(
                selected, parent_manual=dict(parent, index=ai_manual.DIGEST)
            )
    data = material(
        jobs,
        original,
        selected,
        contents["restricted"],
        contents["question"],
        contents["template"],
        pinned=True,
        salt=contents.get("salt"),
        cloud_question=contents.get("cloud_question", False),
    )
    # Only reproduce the former fixed question for an existing encrypted snapshot.
    # A new preview (including a resumed conversation) uses the current question.
    previous = "保存時の異常の根拠、原因候補と次の確認を、断定せずに説明してください。"
    if (
        data
        and contents["template"] == "investigate"
        and not selected.get("health_level")
        and contents["data"]["question"] == previous
    ):
        data["question"] = previous
    if not data or expected != data:
        denied("AI_STALE", 409)
    facts = display_rows(jobs, original, data) if detail else None
    item = dict(
        info,
        followup=bool(contents["answer"]),
        single_row=bool(selected.get("row_ref")),
    )
    if detail:
        item.update(
            question=data["question"],
            answer=ai_provider.reviewed_answer(info["purpose"], contents["answer"]),
            manual=data["manual"],
            general=data.get("general", False),
            facts=facts,
            sent_facts=ai_turns.sent_facts(data),
            summary=data.get("summary"),
            truncated=data["truncated"],
        )
    return item


def resume(jobs, a, ident, *, requested_refs=None, token=None, refresh=False):
    item, contents, s = read(jobs, a, ident, token=token)
    if not item["can_resume"]:
        denied("AI_MODEL_UNAVAILABLE", 409)
    selected = contents["selection"]
    draft = dict(
        model=selected["model_id"],
        purpose=item["purpose"],
        question=contents["data"]["question"],
        scope=s.scope,
        project=s.project,
        refs=[],
        devices=[],
        focus=selected.get("focus"),
        seed=None,
        health_level=selected.get("health_level"),
        health_fields=selected.get("health_fields", []),
    )
    if "reset_level" in item:
        # Keep only the target. A free-form L4 question may itself name devices.
        draft.update(question="", health_level=item["reset_level"], health_fields=[])
    if item["state"] in FAILED | {"timeout"}:
        draft["retry"] = ident
    if item["purpose"] == "survey":
        # Re-evaluate as a fresh question only when no prior target restriction is lost.
        if contents["prior"]:
            denied("AI_STALE", 409)
        if selected.get("agent"):
            draft.update(
                agent=True,
                question=contents["data"]["question"],
                proposal=(contents["answer"] or {}).get("plan"),
            )
        return dict(draft, purpose="inspect", survey=True)
    if item["answered"]:
        chapter = contents["data"].get("manual")
        draft.update(
            parent_turn=ident,
            parent_revision=item["revision"],
            thread=item["thread"],
            parent_row=None,
            parent_manual=dict(id=chapter["id"], index=ai_manual.DIGEST)
            if chapter
            else None,
        )
    if selected["refs"]:
        # Fresh handles are bound to the current session. Translate only exact
        # generation and row matches, never a position in a newer collection.
        if requested_refs is None:
            current, _ = ai_health.lookup(jobs, s)
            refs = {(r["job"], r.get("fabric")): r["ref"] for r in current}
        else:
            # A valid handle can span several one-minute list refreshes. Verify
            # it against the original job and Fabric before remapping row IDs.
            refs = {}
            for requested in requested_refs:
                job, fabric, _ = ai_health.lookup(jobs, s, requested, refresh=refresh)
                refs[job, fabric] = requested
        for ref in selected["refs"]:
            original = replace(s, evidence_binding=contents["binding"])
            old_rows = ai_health.checklist(jobs, original, ref, pinned=True)
            new_ref = refs.get((old_rows[0]["job"], old_rows[0].get("fabric")))
            if not new_ref:
                denied("AI_STALE", 409)
            rows = ai_health.checklist(
                jobs, s, new_ref, synthetic=contents["restricted"], refresh=refresh
            )
            if len(rows) != len(old_rows):
                denied("AI_STALE", 409)
            draft["refs"].append(new_ref)
            for old, new in zip(old_rows, rows):
                if old["artifact"] != new["artifact"] or old["status"] != new["status"]:
                    denied("AI_STALE", 409)
                if (
                    old["device"] in selected["devices"]
                    and new["device"] not in draft["devices"]
                ):
                    draft["devices"].append(new["device"])
                if old["row_ref"] == selected["row_ref"]:
                    if item["answered"]:
                        draft["parent_row"] = new["row_ref"]
                    draft["seed"] = dict(
                        id=new["job"],
                        artifact=new["artifact"],
                        fabric=new.get("fabric"),
                        position=new["position"],
                        status=new["status"],
                    )
        if (
            "reset_level" not in item
            and not selected["row_ref"]
            and selected.get("materials")
        ):
            from .ai_saved_evidence import catalog

            ids = selected.get("evidence_devices", [])
            if ids:
                fresh = catalog(jobs, s, rows)["devices"]
                secret = ai_health.key(jobs.store)
                mapped = {
                    ai_health.handle(secret, original, "additional", ref, d["name"]): d[
                        "id"
                    ]
                    for d in fresh
                }
                if not set(ids) <= mapped.keys():
                    denied("AI_STALE", 409)
                ids = [mapped[i] for i in ids]
            draft.update(
                scoped=bool(selected.get("scoped")),
                materials=[k for k in selected["materials"] if k != "previous"],
                evidence_devices=ids,
                evidence_page=selected["evidence_page"],
                evidence_commands=selected.get("evidence_commands", []),
            )
        related = selected.get("related_ref")
        if related and "reset_level" not in item and requested_refs is None:
            job, fabric, _ = ai_health.lookup(jobs, original, related, pinned=True)
            new_ref = refs.get((job, fabric))
            if not new_ref:
                denied("AI_STALE", 409)
            other = ai_health.checklist(jobs, s, new_ref)
            mapped = {
                ai_health.handle(
                    ai_health.key(jobs.store),
                    original,
                    "additional",
                    related,
                    d["name"],
                ): d["id"]
                for d in catalog(jobs, s, other)["devices"]
            }
            if not set(selected["related_devices"]) <= mapped.keys():
                denied("AI_STALE", 409)
            draft.update(
                related_ref=new_ref,
                related_devices=[mapped[i] for i in selected["related_devices"]],
            )
        if selected["row_ref"] and not draft["seed"]:
            denied("AI_STALE", 409)
    with jobs.store.read_snapshot() as db:
        row = fetch(jobs.store, db, s.user, ident)
        recheck(jobs, db, s)
        current = resume_settings(jobs.store, db, s, row, contents)
        if current is None or current.get("reset_level") != item.get("reset_level"):
            denied("AI_STALE", 409)
    return draft


def install(app, jobs, session):
    base = "/api/v1/ai/conversations"
    store = jobs.store

    @app.post(base + "/{cid}/save")
    def save_answer(
        request: Request, cid: ID, body: Save, if_match: str = Header()
    ) -> dict:
        return save(jobs, session(request), cid, body.turn_id, if_match)

    @app.post(base + "/{ident}/label")
    def label(
        request: Request, ident: ID, body: Label, if_match: str = Header()
    ) -> dict:
        actor = session(request)
        _, _, s = read(jobs, actor, ident, token=request.cookies.get("alred_session"))
        validate(body.title)
        if not body.title.isprintable() or not body.title.strip():
            denied("AI_INVALID_INPUT", 422)
        with store.transaction() as db:
            recheck(jobs, db, s)
            row = fetch(store, db, s.user, ident)
            match(if_match, row["revision"])
            aad = ai_keys.saved_context(s.user, ident)
            contents = ai_keys.decrypt(store, db, aad, row["body"])
            contents.update(title=body.title.strip(), pinned=body.pinned)
            value = ai_keys.encrypt(store, db, aad, contents)
            size = db.execute(
                "SELECT sum(length(body)) FROM ai_saved WHERE subject=?", (s.user,)
            ).fetchone()[0]
            if size + len(value) - len(row["body"]) > history_limits(db).capacity:
                denied("AI_LIMIT", 429)
            db.execute(
                "UPDATE ai_saved SET body=?,revision=revision+1 WHERE id=?",
                (value, ident),
            )
            store.audit(db, s.user, "ai.history.label", "success", ident)
        return dict(updated=True)

    @app.get(base)
    def listing(
        request: Request,
        project: ID,
        scope: ID,
        purpose: str = "",
        since: float = 0,
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=50),
        threads: bool = False,
    ) -> dict:
        a = session(request)
        with store.read_snapshot() as db:
            limits = history_limits(db).model_dump()
            ids = [
                r[0]
                for r in db.execute(
                    """SELECT id FROM ai_saved WHERE subject=? AND project=? AND scope=?
             AND expires>? AND created>=? AND (?='' OR purpose=?) ORDER BY created DESC,rowid DESC LIMIT 1000""",
                    (
                        a["user_id"],
                        project,
                        scope,
                        store.clock(),
                        since,
                        purpose,
                        purpose,
                    ),
                )
            ]
        items = []
        # All rows use one authenticated user and one requested scope. Take
        # one fresh inventory snapshot per listing, not one per follow-up.
        pins = {}
        for ident in ids:
            try:
                item, _, s = read(
                    jobs,
                    a,
                    ident,
                    token=request.cookies.get("alred_session"),
                    pins=pins,
                )
                if not threads:
                    for key in ("question", "title"):
                        item.pop(key, None)
                items.append((item, s))
            except WebUIError as exc:
                # A transient failure to verify a question must not turn the
                # whole listing into an apparently successful empty result.
                if exc.status >= 500 or exc.status in (401, 429) or exc.code == "AI_BUSY":
                    raise
                continue
        with store.read_snapshot() as db:
            for item, s in items:
                recheck(jobs, db, s)
                authorized_history(db, s, fetch(store, db, s.user, item["id"]))
        if threads:
            return dict(items=[i for i, _ in items], total=len(items), history=limits)
        return dict(
            items=[i for i, _ in items[offset : offset + limit]], total=len(items)
        )

    @app.get(base + "/{ident}")
    def details(
        request: Request,
        ident: ID,
        page: int = Query(0, ge=0, le=39),
        index: int | None = Query(None, ge=0, le=24),
        group: int = Query(0, ge=0, le=550),
    ) -> dict:
        return read(
            jobs,
            session(request),
            ident,
            detail=True,
            token=request.cookies.get("alred_session"),
            page=page,
            index=index,
            group=group,
        )[0]

    @app.post(base + "/{ident}/continue")
    def continue_survey(request: Request, ident: ID, body: Continue) -> dict:
        actor = session(request)
        item, contents, s = read(
            jobs, actor, ident, detail=True, token=request.cookies.get("alred_session")
        )
        if (
            not item["can_resume"]
            or item["purpose"] != "survey"
            or not item.get("report", {}).get("matched")
        ):
            denied("AI_STALE", 409)
        selected = dict(
            contents["selection"],
            request_key=body.request_key,
            thread=item["thread"],
            continuation=contents["answer"]["receipt"],
        )
        with store.transaction() as db:
            fetch(store, db, s.user, ident)
            recheck(jobs, db, s)
            spec = ai_provider.resolve(db, s, selected["model_id"])
            if (
                not spec[2]._survey
                or history_route(db, contents["selection"]["model_id"], spec[3])
                != contents["route"]
            ):
                denied("AI_STALE", 409)
            c = ai_turns.open_chat(jobs, db, s, spec, selected)
        return dict(
            project=s.project,
            scope=s.scope,
            model=selected["model_id"],
            purpose="inspect",
            question="",
            survey=True,
            refs=[],
            devices=[],
            continuation=dict(
                path="ai/conversations/" + c["id"] + "/",
                revision=c["revision"],
                expires=c["expires_at"],
                previous=ident,
                count=item["report"]["matched"],
            ),
        )

    @app.post(base + "/{ident}/retry")
    def retry_survey(request: Request, ident: ID, body: Continue) -> dict:
        actor = session(request)
        item, contents, s = read(
            jobs, actor, ident, detail=True, token=request.cookies.get("alred_session")
        )
        if (
            not item["can_resume"]
            or item["purpose"] != "survey"
            or item["answered"]
            or item["state"] in {"queued", "running", "cancel_requested"}
        ):
            denied("AI_STALE", 409)
        prior = contents["prior"]
        selected = dict(
            contents["selection"],
            request_key=body.request_key,
            thread=item["thread"],
            continuation=prior,
        )
        with store.transaction() as db:
            fetch(store, db, s.user, ident)
            recheck(jobs, db, s)
            spec = ai_provider.resolve(db, s, selected["model_id"])
            if (
                not spec[2]._survey
                or history_route(db, contents["selection"]["model_id"], spec[3])
                != contents["route"]
            ):
                denied("AI_STALE", 409)
            c = ai_turns.open_chat(jobs, db, s, spec, selected)
        return dict(
            project=s.project,
            scope=s.scope,
            model=selected["model_id"],
            purpose="inspect",
            question=item["question"],
            survey=True,
            agent=bool(selected.get("agent")),
            refs=[],
            devices=[],
            continuation=dict(
                path="ai/conversations/" + c["id"] + "/",
                revision=c["revision"],
                expires=c["expires_at"],
                previous=prior["turn"] if prior else "",
                count=contents["data"]["count"],
                retry=ident
                if item["state"]
                in {
                    "failed",
                    "timeout",
                    "interrupted",
                    "aborted",
                    "cancelled",
                    "unknown",
                }
                else None,
            ),
        )

    @app.get(base + "/{ident}/check")
    def check_survey(request: Request, ident: ID) -> dict:
        item, _, _ = read(
            jobs, session(request), ident, token=request.cookies.get("alred_session")
        )
        if item["purpose"] != "survey":
            denied()
        return dict(valid=True)

    @app.get(base + "/{ident}/resume")
    def draft(request: Request, ident: ID) -> dict:
        return resume(
            jobs, session(request), ident, token=request.cookies.get("alred_session")
        )

    @app.post(base + "/{ident}/delete")
    def delete(request: Request, ident: ID, if_match: str = Header()) -> dict:
        uid = session(request)["user_id"]
        with store.transaction() as db:
            row = fetch(store, db, uid, ident)
            match(if_match, row["revision"])
            db.execute("DELETE FROM ai_saved WHERE id=?", (ident,))
            store.audit(db, uid, "ai.history.delete", "success", ident)
        return dict(deleted=True)

    @app.post(base + "/{ident}/delete-thread")
    def delete_thread(
        request: Request, ident: ID, body: ThreadDelete, if_match: str = Header()
    ) -> dict:
        uid = session(request)["user_id"]
        with store.transaction() as db:
            initial = fetch(store, db, uid, ident)
            match(if_match, initial["revision"])
            if ident not in body.revisions:
                denied("AI_STALE", 409)
            thread = None
            for tid, revision in body.revisions.items():
                row = fetch(store, db, uid, tid)
                match(str(revision), row["revision"])
                current = ai_keys.decrypt(
                    store, db, ai_keys.saved_context(uid, tid), row["body"]
                ).get("thread", tid)
                if thread is not None and current != thread:
                    denied("AI_STALE", 409)
                thread = current
            for tid in body.revisions:
                db.execute("DELETE FROM ai_saved WHERE id=? AND subject=?", (tid, uid))
                store.audit(db, uid, "ai.history.delete", "success", tid)
        return dict(deleted=len(body.revisions))

    @app.post(base + "/clear")
    def clear(request: Request) -> dict:
        uid = session(request)["user_id"]
        with store.transaction() as db:
            db.execute("DELETE FROM ai_saved WHERE subject=?", (uid,))
            store.audit(db, uid, "ai.history.clear", "success")
        return dict(deleted=True)
