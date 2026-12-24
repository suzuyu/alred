"""One inference budget per job, shared by the worker, chat and notifications."""

import json
import math
import sqlite3
import time

from pydantic import Field, ValidationError
from .ai_profiles import Strict, LOCAL_TIMEOUT_MAX
from .ai_store import denied


class TimePolicy(Strict):
    revision: int = Field(ge=1)
    timeout: int = Field(ge=1, le=LOCAL_TIMEOUT_MAX)
    max_timeout: int = Field(ge=1, le=LOCAL_TIMEOUT_MAX)
    allow_extension: bool


def policy(db, ident, server):
    # Keep the original route bytes intact: existing evidence, permissions and
    # encrypted conversation bindings refer to them, including older defaults.
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("ai_time:" + ident,)
    ).fetchone()
    if not row:
        return server, 0
    try:
        item = TimePolicy.model_validate_json(row[0])
    except ValidationError:
        denied("AI_MODEL_INVALID", 409)
    if item.timeout > item.max_timeout:
        denied("AI_MODEL_INVALID", 409)
    return server.model_copy(
        update=item.model_dump(exclude={"revision"})
    ), item.revision


def save_policy(db, ident, route, revision):
    item = TimePolicy(
        revision=revision + 1,
        timeout=route.timeout,
        max_timeout=route.ceiling,
        allow_extension=route.allow_extension,
    )
    db.execute(
        "INSERT OR REPLACE INTO metadata VALUES(?,?)",
        ("ai_time:" + ident, item.model_dump_json()),
    )
    return item.model_dump()


def clear_policy(db, ident):
    db.execute("DELETE FROM metadata WHERE key=?", ("ai_time:" + ident,))


def details(db, tid):
    row = db.execute("SELECT detail FROM ai_activity WHERE id=?", (tid,)).fetchone()
    return json.loads(row[0]) if row else {}


def mark_waiting(store, tid, step):
    """One best-effort progress update on a slow exchange, never delay a reply for a writer."""
    try:
        with store.transaction(timeout=0) as db:
            db.execute(
                """UPDATE ai_activity SET detail=json_set(detail,'$.phase','waiting')
                WHERE id=? AND outcome='active' AND json_extract(detail,'$.step')=?""",
                (tid, step),
            )
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 not in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            raise


def status(db, tid, now):
    data = details(db, tid)
    if "initial_timeout" not in data:
        return None
    elapsed = max(0, now - data["started"]) if "started" in data else None
    remaining = (
        None if elapsed is None else max(0, math.ceil(data["timeout"] - elapsed))
    )
    saved = bool(
        db.execute(
            "SELECT 1 FROM ai_saved WHERE id=? AND expires>?", (tid, now)
        ).fetchone()
    )
    return dict(
        step=data.get("step"),
        **({"guided": True} if data.get("guided") else {}),
        phase=data.get("phase"),
        inference_ms=data.get("inference_ms"),
        output_limit=data.get("output_limit"),
        output_max=data.get("output_max"),
        thinking=data.get("thinking"),
        timeout=data["timeout"],
        initial=data["initial_timeout"],
        maximum=data["extend_to"],
        selectable=data.get("selectable", data["extend_to"]),
        remaining=remaining,
        extensions=data.get("extensions", 0),
        answer_missing=saved and bool(data.get("answer_missing")),
        saved=saved,
    )


def extend(jobs, db, actor, tid, expected, timeout):
    from .ai_turns import load

    job, _, _, s, _ = load(jobs, db, tid, actor)
    now = jobs.store.clock()
    current = status(db, tid, now)
    if (
        job["state"] != "running"
        or not current
        or not current["remaining"]
        or current["timeout"] != expected
        or current["maximum"] <= current["initial"]
    ):
        denied("AI_STALE", 409)
    if not expected < timeout <= current["maximum"]:
        denied("AI_INVALID_INPUT", 422)
    db.execute(
        """UPDATE ai_activity SET detail=json_set(detail,'$.timeout',?,
              '$.extensions',?,'$.extended_seconds',?) WHERE id=?""",
        (timeout, current["extensions"] + 1, timeout - current["initial"], tid),
    )
    jobs.store.audit(
        db,
        s.user,
        "ai.extend",
        "success",
        json.dumps(dict(turn=tid, old=expected, timeout=timeout)),
    )
    return status(db, tid, now)


class Budget:
    def __init__(self, store, tid, server):
        self.store, self.tid = store, tid
        self.started = time.monotonic()
        with store.transaction() as db:
            data = details(db, tid)
            now = store.clock()
            db.execute(
                """UPDATE ai_activity SET detail=json_set(detail,'$.started',?,
                       '$.queue_ms',MAX(0,round((?-at)*1000))) WHERE id=?""",
                (now, now, tid),
            )
        self.seconds = data.get("timeout", server.timeout)
        self.maximum = data.get("extend_to", self.seconds)

    def deadline(self):
        if (
            self.seconds < self.maximum
            and time.monotonic() >= self.started + self.seconds
        ):
            with self.store.read_snapshot() as db:
                self.seconds = min(
                    self.maximum, details(db, self.tid).get("timeout", self.seconds)
                )
        end = self.started + self.seconds
        if time.monotonic() >= end:
            denied("AI_PROVIDER_TIMEOUT", 504)
        return end
