"""Authorized work-level history; original jobs and artifacts remain immutable."""

import json

from pydantic import BaseModel, ConfigDict, Field

from ..operation import OperationError, load_operation_metadata
from ..operation_retention import fingerprint
from .config import WebUIError
from .overlay_operations import OverlayOperations
from .store import iso

KEY = "overlay-history-policy"
DEFAULT = {"minimum_days": 365}


class HistoryPolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minimum_days: int = Field(ge=0, le=3650, strict=True)
    confirmation: str
    current_password: str
    reason: str = Field(min_length=1, max_length=500)


class PolicyReply(BaseModel):
    minimum_days: int
    confirmation: str
    automatic_deletion: bool


class PhaseReply(BaseModel):
    id: str
    action: str
    state: str
    updated_at: str


class WorkReply(BaseModel):
    id: str
    plan_job: str
    change_id: str
    scope: str
    state: str
    lifecycle: str | None
    started_at: str
    updated_at: str
    target_count: int
    phases: list[PhaseReply]
    retention: str
    completion_saved: bool | None = None
    completion_health: str | None = None


class HistoryReply(BaseModel):
    items: list[WorkReply]
    next_before: int | None
    policy: PolicyReply


def policy(db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone()
    value = json.loads(row[0]) if row else dict(DEFAULT)
    return {**value, "confirmation": fingerprint(value), "automatic_deletion": False}


def read_policy(store, token):
    with store.transaction() as db:
        _, failure = store._administrator(db, token, "overlay.history-policy.read")
        if failure:
            raise failure
        return policy(db)


def save_policy(store, token, body, ip):
    def update(db, actor):
        if policy(db)["confirmation"] != body.confirmation:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "保持設定が変更されています。再読込してください。",
                409,
            )
        value = {"minimum_days": body.minimum_days}
        db.execute(
            "INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
            (KEY, json.dumps(value)),
        )
        return {
            "status": "saved",
            "message": "作業実績の最低保持日数を保存しました。原本の自動削除は行いません。",
        }, value

    return store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "overlay.history-policy.update",
        update,
    )


def listing(inventory, jobs, token, project=None, scope=None, before=None):
    service = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        rows = db.execute(
            """SELECT rowid AS cursor,* FROM jobs WHERE rowid<? AND
            json_extract(payload,'$.kind')='overlay-plan' AND
            json_extract(payload,'$.preparation_job') IS NULL AND
            (? IS NULL OR project=?) ORDER BY rowid DESC LIMIT 100""",
            (before or 2**63 - 1, project, project),
        ).fetchall()
        items = []
        from .iam import ancestors

        scopes, _ = jobs.iam._graph(db, actor["user_id"])
        for row in rows:
            p = json.loads(row["payload"])
            if not jobs.readable(db, actor["user_id"], p):
                continue
            if (
                scope
                and p.get("scope_id") != scope
                and not (
                    p.get("required_scopes")
                    and all(
                        any(scope in ancestors(scopes, s) for s in group)
                        for group in p["required_scopes"]
                    )
                )
            ):
                continue
            record = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + row["id"],)
            ).fetchone()
            related = list(
                db.execute(
                    """SELECT * FROM jobs WHERE project=? AND
                (json_extract(payload,'$.preparation_job')=? OR json_extract(payload,'$.overlay_work')=?)
                ORDER BY created,rowid""",
                    (row["project"], row["id"], row["id"]),
                )
            )
            plans = [row] + [
                r
                for r in related
                if json.loads(r["payload"]).get("kind") == "overlay-plan"
            ]
            phases = []
            for plan in plans:
                phases.extend(
                    db.execute(
                        "SELECT * FROM jobs WHERE project=? AND json_extract(payload,'$.plan_job')=? ORDER BY created,rowid",
                        (row["project"], plan["id"]),
                    )
                )
            # Preserve job ownership as well as scope authorization for phase logs.
            visible = lambda r: (
                (
                    r["actor"] == actor["user_id"]
                    or actor["system_admin"]
                    or json.loads(r["payload"]).get("kind") == "overlay-plan"
                )
                and jobs.readable(db, actor["user_id"], json.loads(r["payload"]))
            )
            if not record and not any(visible(r) for r in phases):
                continue
            for plan in plans:
                ref = json.loads(plan["payload"]).get("before_ref", {}).get("id")
                if ref:
                    saved_before = db.execute(
                        "SELECT * FROM jobs WHERE id=?", (ref,)
                    ).fetchone()
                    if saved_before and saved_before["project"] == row["project"]:
                        related.append(saved_before)
            events = sorted(
                {r["id"]: r for r in related + phases if visible(r)}.values(),
                key=lambda r: (r["created"], r["id"]),
            )
            if not events and not visible(row):
                continue
            current = next(
                (
                    r
                    for r in reversed(plans)
                    if r["state"] == "succeeded"
                    and jobs.readable(db, actor["user_id"], json.loads(r["payload"]))
                    and not jobs.overlay_withdrawn(db, actor, r["id"])
                ),
                row,
            )
            state, lifecycle, transition_at = "unavailable", None, None
            try:
                _, _, _, ws = service.resolve(db, actor, current["id"])
                spec = load_operation_metadata(ws.operation_root)["spec"]
                state, lifecycle = (
                    spec["workflow_state"]
                    or ("PLANNED" if p.get("preparation_input") else "unavailable"),
                    spec["lifecycle"],
                )
                if lifecycle == "cancelled":
                    state = "cancelled"
                transition_at = spec.get("last_transition", {}).get("at")
            except (WebUIError, OperationError, OSError):
                pass  # Keep history visible; never infer success from a missing artifact.
            completion_saved, completion_health = None, None
            if (
                state == "completed"
                and spec.get("last_transition", {}).get("reason")
                == "completed_without_save"
            ):
                try:
                    from ..collection_catalog import encoded, sha
                    from .config import read_private
                    completed = json.loads(
                        read_private(ws.operation_root / "work-completion.json", 1024**2)
                    )
                    digest = completed.pop("sha256", None) if isinstance(completed, dict) else None
                    if (
                        isinstance(completed, dict)
                        and digest == sha(encoded(completed))
                        and completed.get("saved") is False
                        and completed.get("change_id") == ws.change_id
                        and completed.get("schema_version") == 1
                    ):
                        completion_saved = False
                        if completed.get("health_result") in {"PASS", "WARN", "FAIL", "UNKNOWN"}:
                            completion_health = completed["health_result"]
                except (WebUIError, ValueError, OSError):
                    pass
            details = []
            for r in events:
                payload = json.loads(r["payload"])
                details.append(
                    dict(
                        id=r["id"],
                        action=payload.get("action")
                        or (
                            "plan"
                            if payload.get("kind") == "overlay-plan"
                            else payload.get("purpose", "before")
                        ),
                        state=r["state"],
                        updated_at=iso(r["updated"]),
                    )
                )
            updated = max([row["updated"]] + [r["updated"] for r in events])
            from datetime import datetime

            if transition_at:
                updated = max(
                    updated, datetime.fromisoformat(transition_at).timestamp()
                )
            days = policy(db)["minimum_days"]
            terminal = lifecycle in {"completed", "cancelled"} and state in {
                "completed",
                "rollback_closed",
                "cancelled",
            }
            result = json.loads(current["result"]) if current["result"] else {}
            scope_name = db.execute(
                "SELECT name FROM scopes WHERE id=?", (p.get("scope_id"),)
            ).fetchone()
            work = json.loads(record[0]) if record else {}
            items.append(
                dict(
                    id=row["id"],
                    plan_job=current["id"],
                    change_id=result.get("overlay_plan", {}).get("change_id", ""),
                    scope=scope_name[0] if scope_name else "",
                    state=state,
                    lifecycle=lifecycle,
                    started_at=work.get("started_at") or iso(events[0]["created"])
                    if events
                    else work.get("started_at") or iso(row["created"]),
                    updated_at=iso(updated),
                    target_count=len(p["rows"]),
                    phases=details,
                    completion_saved=completion_saved,
                    completion_health=completion_health,
                    retention="expired_preserved"
                    if terminal
                    and days
                    and jobs.store.clock() - updated >= days * 86400
                    else "protected"
                    if not terminal
                    else "retained",
                )
            )
        jobs.store.audit(db, actor["user_id"], "overlay.history.read", "success")
        return dict(
            items=items,
            next_before=rows[-1]["cursor"] if len(rows) == 100 else None,
            policy=policy(db),
        )
