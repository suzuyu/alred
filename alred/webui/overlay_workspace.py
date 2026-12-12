"""Read-only workspace projection over authorized, immutable job records."""

import json

from .overlay_operations import OverlayOperations, fail
from . import overlay_advance
from .temporary_analysis import require_data


def validate_collection(service, db, actor, payload):
    ident = payload.get("overlay_work")
    if not ident:
        return
    from .auto_dispatch import require_control
    require_control(db, ident)
    _, source, baseline, _ = overlay_advance.context(service, db, actor, ident)
    work = overlay_advance.work_context(service, db, actor, ident)
    if (
        payload.get("project") != source["project"]
        or payload.get("scope_id") != source["scope_id"]
        or payload.get("purpose") != "before"
        or "nxos-overlay" not in payload.get("profiles", [])
        or payload.get("access_key")
        not in work.get("access_keys", [work["access_key"]])
        or not set(baseline["devices"]) <= {r["hostname"] for r in payload["rows"]}
    ):
        fail(
            "作業と同じ範囲・担当者で、全設定対象を含む nxos-overlay の before を収集してください。"
        )
    payload["work_reservation_id"] = work["id"]
    busy = db.execute(
        "SELECT id,state FROM jobs WHERE project=? AND ((json_extract(payload,'$.overlay_work')=? AND state IN ('queued','running','cancel_requested','unknown')) OR (json_extract(payload,'$.preparation_job')=? AND state IN ('queued','running','cancel_requested','unknown','succeeded')))",
        (source["project"], ident, ident),
    ).fetchall()
    if any(r["state"] != "succeeded" or not service.jobs.overlay_withdrawn(db, actor, r["id"]) for r in busy):
        fail(
            "この作業の収集または有効な実行計画が既にあります。作業ページで Before の再実行を確認し、実行計画を無効化してください。"
        )


def view(inventory, jobs, token, ident):
    service = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor, row = jobs.access(db, token, ident)
        require_data(jobs.store, row)
        payload = json.loads(row["payload"])
        if payload.get("kind") != "overlay-plan" or row["state"] != "succeeded":
            fail("完了した Overlay 計画から作業を開いてください。")
        preparation = bool(payload.get("preparation_input"))
        if preparation:
            overlay_advance.context(service, db, actor, ident)
        else:
            service.resolve(db, actor, ident)
            # A verified plan belongs to its preparation's existing workspace.
            if payload.get("preparation_job"):
                ident = payload["preparation_job"]
                row, payload, _, _ = overlay_advance.context(service, db, actor, ident)
                preparation = True
        plans = [dict(row)] if not preparation else []
        before = []
        if preparation:
            for candidate in db.execute(
                "SELECT * FROM jobs WHERE project=? AND (json_extract(payload,'$.overlay_work')=? OR json_extract(payload,'$.preparation_job')=?) ORDER BY created,rowid",
                (row["project"], ident, ident),
            ):
                item = json.loads(candidate["payload"])
                if not jobs.readable(db, actor["user_id"], item):
                    continue
                if (
                    item.get("kind") == "overlay-plan"
                    and item.get("preparation_job") == ident
                ):
                    plans.append(dict(candidate))
                elif (
                    item.get("overlay_work") == ident
                    and item.get("purpose") == "before"
                ):
                    before.append(dict(candidate))
        plan = plans[-1] if plans else None
        if plan and not before:
            ref = json.loads(plan["payload"]).get("before_ref", {})
            previous = db.execute(
                "SELECT * FROM jobs WHERE id=?", (ref.get("id"),)
            ).fetchone()
            if previous and jobs.readable(
                db, actor["user_id"], json.loads(previous["payload"])
            ):
                before.append(dict(previous))
        phases = {}
        for p in plans:
            for candidate in db.execute(
                "SELECT * FROM jobs WHERE project=? AND json_extract(payload,'$.plan_job')=? ORDER BY created,rowid",
                (row["project"], p["id"]),
            ):
                item = json.loads(candidate["payload"])
                if jobs.readable(db, actor["user_id"], item):
                    phases.setdefault(item.get("action", "unknown"), []).append(
                        dict(candidate)
                    )

        def public(item):
            value = {k: item[k] for k in ("id", "state", "created", "updated")}
            value["withdrawn"] = json.loads(item["payload"]).get("kind") == "overlay-plan" and jobs.overlay_withdrawn(db, actor, item["id"])
            return value

        scope = db.execute(
            "SELECT name FROM scopes WHERE id=?", (payload["scope_id"],)
        ).fetchone()
        project = db.execute(
            "SELECT name FROM scopes WHERE id=?", (row["project"],)
        ).fetchone()
        work_row = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
        ).fetchone()
        work = json.loads(work_row[0]) if work_row else None
        active = False
        if work:
            from .direct_changes import reservation
            from .config import WebUIError
            from ..runtime_locks import LockError

            try:
                saved = reservation(db, work["access_key"])
                active = saved["id"] == work["id"]
            except (WebUIError, LockError):
                pass
        if not work:
            from .device_access import reference
            from .direct_changes import reservation
            from .config import WebUIError
            from ..runtime_locks import LockError

            try:
                saved = reservation(db, reference(db, actor, row["project"]))
                active = saved["scope"] == payload["scope_id"]
            except (WebUIError, LockError):
                pass
        return dict(
            id=ident,
            project_id=row["project"],
            scope_id=payload["scope_id"],
            project_name=project[0] if project else row["project"],
            scope_name=scope[0] if scope else payload["scope_id"],
            preparation=preparation,
            manual_after_resumable=bool(not preparation and payload.get("desired_candidate_id")
                and not payload.get("forwarding_request") and payload.get("prohibit_save") is True
                and set(phases) == {"apply", "after"} and len(phases["apply"]) == 1
                and all(r["state"] == "succeeded" and r["actor"] == actor["user_id"]
                        for child_rows in phases.values() for r in child_rows)),
            automatic_supported=bool(payload.get("desired_candidate_id") and payload.get("forwarding_request")),
            targets=[r["hostname"] for r in payload["rows"]],
            before=[public(r) for r in before],
            plans=[public(r) for r in plans],
            phases={k: [public(r) for r in v] for k, v in phases.items()},
            work_started_at=work["started_at"] if work else None,
            reservation_active=active,
            own_work=bool(work and work["actor"] == actor["user_id"]),
            before_refresh_required=requires_new_before(db, ident, before[-1]["id"] if before else None),
        )


def requires_new_before(db, ident, before_id):
    row = db.execute("SELECT value FROM metadata WHERE key=?", ("overlay-before-restart:" + ident,)).fetchone()
    if not row:
        return False
    candidate = db.execute("SELECT payload FROM jobs WHERE id=?", (before_id,)).fetchone()
    return not candidate or before_id in json.loads(row[0]) or json.loads(candidate[0]).get("overlay_work") != ident
