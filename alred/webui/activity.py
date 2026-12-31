"""User-specific projection of durable jobs. No execution or AI message content."""

from contextlib import closing
import hashlib
import json
from typing import Literal

from fastapi import Request, Query
from pydantic import BaseModel, ConfigDict, Field

from . import ai_wait, ai_turns, collection_progress, overlay_plan_status
from .ai_disclosure import MANUAL
from .ai_store import unseal
from .config import WebUIError
from .shutdown import poll_checkpoint
from .jobs import ACTIVE
from .overlay_operations import OverlayOperations
from .project_inventory import ProjectInventory
from .store import iso


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["read", "clear"]
    versions: list[str] = Field(min_length=1, max_length=200)


class Activity(BaseModel):
    id: str
    version: str
    kind: str
    target: Literal["job", "ai", "approval"]
    temporary: bool
    state: str
    updated: str
    read: bool
    running: bool
    ended: bool
    progress: int | None = None
    trial_pattern: str | None = None
    trial_passed: bool | None = None
    timing: dict | None = None
    ai_scope: str | None = None
    ai_expires: str | None = None


class Center(BaseModel):
    items: list[Activity]
    running: int
    unread: int


def progress(store, ident):
    try:
        value = collection_progress.read(store, ident)
    except (OSError, WebUIError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("hosts"), dict):
        return None
    parts = list(value["hosts"].values())
    if not parts or not all(
        isinstance(h, dict)
        and type(h.get("commands_total")) is int
        and type(h.get("commands_completed")) is int
        and 0 <= h["commands_completed"] <= h["commands_total"]
        for h in parts
    ):
        return None
    total = sum(h["commands_total"] for h in parts)
    return 100 * sum(h["commands_completed"] for h in parts) // total if total else None


def approval(jobs, db, actor, row, payload):
    if row["state"] != "succeeded" or payload.get("kind") != "overlay-plan":
        return False
    try:
        if actor["user_id"] != row["actor"]:
            OverlayOperations(ProjectInventory(jobs.iam, jobs), jobs).authorized(
                db, actor, row, payload
            )
        work = overlay_plan_status.current(jobs, db, actor, row["id"])
        return work["plan_job"] == row["id"] and work["state"] in {
            "PLANNED",
            "planned",
            "plan_ready",
        }
    except WebUIError as exc:
        if exc.status >= 500:
            raise
        return False


def snapshot(jobs, actor, project, scope, *, with_progress=True):
    uid = actor["user_id"]
    items = []
    collecting = {}
    # An interrupted scan can outlive Connection.close() via a traceback.
    # Finalize its statement before releasing the snapshot to other writers.
    with jobs.store.read_snapshot() as db, closing(db.cursor()) as rows:
        # Active jobs and requests are independent of the recent history window.
        rows.execute(
            """
        WITH recent AS (
          SELECT id FROM jobs WHERE actor=? AND (project=? OR project IS NULL)
            AND state NOT IN ('queued','running','cancel_requested')
          ORDER BY updated DESC, id DESC LIMIT 100
        ), candidates AS (
          SELECT id FROM recent
          UNION SELECT id FROM jobs WHERE actor=? AND (project=? OR project IS NULL)
            AND state IN ('queued','running','cancel_requested')
          UNION SELECT j.id FROM metadata m JOIN jobs j ON j.id=substr(m.key,17)
            WHERE j.project=? AND j.state='succeeded' AND m.key GLOB 'overlay-request:*'
            AND CASE WHEN json_valid(m.value) THEN json_extract(m.value,'$.state') END='requested'
        )
        SELECT j.id,j.actor,j.project,j.payload,j.updated,j.revision,j.state,
          CASE WHEN json_extract(j.payload,'$.smoke_id') IS NOT NULL THEN j.result END AS trial_result,
          m.value AS request, r.value AS mark, recent.id AS recent
        FROM candidates JOIN jobs j ON j.id=candidates.id
        LEFT JOIN recent ON recent.id=j.id
        LEFT JOIN metadata m ON m.key='overlay-request:'||j.id
        LEFT JOIN metadata r ON r.key='activity:'||?||':'||j.id
        ORDER BY j.updated DESC,j.id DESC
        """,
            (uid, project, uid, project, project, uid),
        )
        for row in rows:
            poll_checkpoint()
            payload = json.loads(row["payload"])
            kind = payload.get("kind", "inventory-export")
            state, target, updated = row["state"], "job", row["updated"]
            ai_scope = ai_expires = None
            if kind == "ai-turn":
                if row["actor"] != uid or row["project"] != project:
                    continue
                try:
                    # Always reauthorize the original scope, even when the bell
                    # requests all of this user's activities in the project.
                    _, turn, chat, _, _ = ai_turns.load(jobs, db, row["id"], actor)
                    if chat["project"] != project or chat["scope"] != payload.get(
                        "scope_id"
                    ):
                        continue
                    if chat["purpose"] not in MANUAL or chat["scope"] != project:
                        ai_scope = chat["scope"]
                        if scope and ai_scope != scope:
                            continue
                    ai_expires = iso(chat["expires"])
                    if chat["purpose"] == "survey" and state == "succeeded":
                        answer = unseal(
                            jobs.store,
                            ai_turns.context(chat, row["id"]),
                            turn["answer"],
                        )
                        if (
                            "receipt" not in answer
                            and answer["plan"]["source"] != "none"
                        ):
                            state = "confirmation"
                except WebUIError as exc:
                    if exc.status >= 500:
                        raise
                    continue
            elif not jobs.readable(db, uid, payload):
                continue
            request = json.loads(row["request"] or "{}")
            if request.get("state") == "requested" and approval(
                jobs, db, actor, row, payload
            ):
                state, target, updated = "approval", "approval", request["at"]
            elif row["actor"] != uid or (not row["recent"] and state not in ACTIVE):
                continue
            elif kind == "ai-turn":
                target = "ai"
            version = hashlib.sha256(
                json.dumps([uid, row["id"], row["revision"], state, updated]).encode()
            ).hexdigest()
            if row["mark"] == "clear:" + version:
                continue
            if (
                with_progress
                and state == "running"
                and kind in {"managed-health", "health-snapshot"}
            ):
                collecting[row["id"]] = row["payload"]
            trial = payload.get("smoke_id") and kind == "clab-server-setup"
            summary = json.loads(row["trial_result"] or "{}") if trial else {}
            items.append(
                Activity(
                    trial_pattern=(summary.get("pattern") or payload["setup"].get("pattern","linux")) if trial else None,
                    trial_passed=summary.get("passed") if trial and state == "succeeded" else None,
                    id=row["id"],
                    kind=kind,
                    target=target,
                    timing=ai_wait.status(db, row["id"], jobs.store.clock())
                    if target == "ai" and state == "running"
                    else None,
                    ai_scope=ai_scope,
                    ai_expires=ai_expires,
                    state=state,
                    updated=iso(updated),
                    version=version,
                    temporary=bool(payload.get("temporary")),
                    read=row["mark"] == "read:" + version,
                    running=state in ACTIVE,
                    ended=state not in ACTIVE
                    and state not in {"approval", "confirmation"},
                )
            )
    if collecting:
        # Do not hold a SQLite reader during file I/O. Recheck scope afterwards.
        for item in items:
            if item.id in collecting:
                item.progress = progress(jobs.store, item.id)
        with jobs.store.read_snapshot() as db:
            for ident, expected in collecting.items():
                row = db.execute(
                    "SELECT actor,payload FROM jobs WHERE id=?", (ident,)
                ).fetchone()
                if (
                    not row
                    or row["actor"] != uid
                    or row["payload"] != expected
                    or not jobs.readable(db, uid, json.loads(expected))
                ):
                    raise WebUIError(
                        "WEBUI_ACTIVITY_STALE",
                        "参照範囲が変わりました。通知を更新してください。",
                        409,
                    )
    items.sort(key=lambda v: (v.ended, not v.running, v.read))
    return Center(
        items=items,
        running=sum(i.running for i in items),
        unread=sum(not i.read for i in items),
    )


def install(app, jobs, session):
    path = "/api/v1/activity"

    @app.get(path)
    def get_activity(
        request: Request,
        project: str = Query("", max_length=128),
        scope: str = Query("", max_length=128),
    ) -> Center:
        actor = session(request)
        result = snapshot(jobs, actor, project, scope)
        session(request)
        return result

    @app.post(path)
    def mark_activity(
        request: Request,
        body: Mark,
        project: str = Query("", max_length=128),
        scope: str = Query("", max_length=128),
    ) -> dict:
        actor = session(request)
        uid = actor["user_id"]
        versions = set(body.versions)
        matches = [
            item
            for item in snapshot(jobs, actor, project, scope, with_progress=False).items
            if item.version in versions and (body.action == "read" or item.ended)
        ]
        if len(matches) != len(versions):
            raise WebUIError(
                "WEBUI_ACTIVITY_STALE",
                "通知が変わりました。最新の状態を確認してください。",
                409,
            )
        with jobs.store.transaction("activity-mark") as db:
            _, failure = jobs.store._session(
                db, request.cookies.get("alred_session"), readonly=True
            )
            if failure:
                raise failure
            for item in matches:
                key = "activity:" + uid + ":" + item.id
                db.execute(
                    """INSERT INTO metadata(key,value) VALUES(?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value!=?""",
                    (key, body.action + ":" + item.version, "clear:" + item.version),
                )
        return dict(count=len(matches))
