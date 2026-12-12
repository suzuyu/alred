"""Reauthenticated continuation of an existing route work reservation during rollback recovery."""

import json

from ..runtime_locks import LockRoot
from ..runtime_reservations import Reservations
from .overlay_operations import fail


def _restore_session(db, access, saved):
    previous = db.execute("SELECT value FROM metadata WHERE key=?", ("change-reservation:" + access,)).fetchone()
    if previous:
        item = json.loads(previous[0])
        if item["id"] != saved["id"] and any(
                r["id"] == item["id"] and (r["active"] or r["busy"])
                for r in Reservations(LockRoot(item["root"])).listing()):
            fail("現在のログインには別の変更予約があります。")
    db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("change-reservation:" + access, json.dumps(saved)))
    db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (access, "write"))


def _verify_before_rollback(service, db, ws, ident, auto, original):
    from ..after_health_review import read
    from ..approval import calculate_approval_artifact_hashes
    from ..desired_compensation import _execution_approvals
    from ..operation import load_operation_metadata

    root = ws.operation_root
    plan = read(root, "plan/execution-plan.json")
    if (load_operation_metadata(root)["spec"].get("workflow_state") != "rollback_required"
            or plan.get("prohibit_save") is not True or original.get("save_on_success") is not False
            or any((root / phase / "save-execution.json").exists() for phase in ("apply", "rollback"))):
        fail("保存禁止の計画と切り戻し待ちの状態を照合できません。")
    progress = read(service.jobs.folder(auto["id"], original), "auto-progress.json")
    children = db.execute(
        """SELECT id,state,actor,project,payload FROM jobs WHERE json_extract(payload,'$.plan_job')=?
           ORDER BY created,rowid""", (ident,)
    ).fetchall()
    expected = (("managed-change", "apply"), ("managed-health", "after"))
    if (len(children) != len(expected) or progress.get("work") != ident or progress.get("plan_job") != ident
            or progress.get("state") not in {"paused", "review_required", "failed"}
            or progress.get("stage") not in {"after", "review"} or progress.get("saved") is not False
            or progress.get("jobs") != [dict(id=r["id"], stage=action) for r, (_, action) in zip(children, expected)]):
        fail("自動実行の投入・After の履歴を一意に確認できません。")
    for child, (kind, action) in zip(children, expected):
        payload = json.loads(child["payload"])
        if (child["state"] != "succeeded" or child["actor"] != auto["actor"]
                or child["project"] != auto["project"] or payload.get("scope_id") != original["scope_id"]
                or payload.get("auto_parent") != auto["id"] or payload.get("kind") != kind or payload.get("action") != action):
            fail("自動作業と子工程の担当者・対象・終了記録が一致しません。")
    if read(root, "apply/execution.json").get("status", {}).get("result") != "APPLIED_PENDING_HEALTH":
        fail("投入時の送信結果を確認できません。")
    hashes = calculate_approval_artifact_hashes(ws, plan, read(root, "plan/rollback-plan.json"))
    _execution_approvals(root, {"artifacts": hashes}, plan["devices"], phases=("apply",))


def resume_route_restoration(service, token, ident, body, ip):
    """Recover only the still-held route work of the reauthenticated operator."""
    from ..after_health_review import read
    from ..operation import OperationLock
    from .device_access import reference
    from .direct_changes import reservation
    from .overlay_auto import require_idle_work

    def operation(db, actor):
        row, payload, result, ws = service.resolve(db, actor, ident)
        if (not payload.get("forwarding_request") or not payload.get("desired_candidate_id")
                or payload.get("preparation_job") or not service.jobs.permitted(
                    db, actor["user_id"], {**payload, "kind": "overlay-auto"})):
            fail("設定対象の変更権限と、設定・観測対象の正常性確認に必要な権限を確認してください。", 403)
        require_idle_work(db, ident)
        if db.execute(
                """SELECT 1 FROM jobs WHERE project=? AND json_extract(payload,'$.auto_work')=?
                   AND state IN ('queued','running','cancel_requested','unknown')""", (row["project"], ident)
        ).fetchone():
            fail("自動実行が進行中または結果不明です。")
        auto = db.execute(
            """SELECT id,project,actor,payload,state FROM jobs WHERE project=? AND json_extract(payload,'$.auto_work')=?
               ORDER BY created DESC,rowid DESC LIMIT 1""", (row["project"], ident)
        ).fetchone()
        if not auto or auto["state"] not in {"succeeded", "failed", "cancelled"}:
            fail("自動実行の終了状態を確認してください。")
        original = json.loads(auto["payload"])
        if (auto["actor"] != actor["user_id"] or original.get("owner") != actor["user_id"]
                or original.get("kind") != "overlay-auto" or original.get("scope_id") != payload["scope_id"]):
            fail("自動実行を開始した担当者が復元確認を再開してください。", 403)
        access = reference(db, actor, row["project"])
        saved = reservation(db, original["access_key"])
        with OperationLock(ws, "resume-route-restoration"):
            service.pinned(ident, payload, result, ws)
            root = ws.operation_root
            if (root / "rollback/closure.json").exists():
                fail("終了済みの作業です。")
            if (root / "rollback/execution.json").exists():
                execution = read(root, "rollback/execution.json")
                if (execution["metadata"]["change_id"] != ws.change_id
                        or execution["status"]["result"] != "ROLLED_BACK_PENDING_HEALTH"):
                    fail("元の作業の切り戻し結果を確認できません。")
            else:
                _verify_before_rollback(service, db, ws, ident, auto, original)
            planned = read(root, "plan/desired_review.json")["planning_reservation"]
            manager = Reservations(LockRoot(saved["root"]))
            current = manager.check(saved["capability"])
            if (saved["scope"] != payload["scope_id"]
                    or not (current["id"] == saved["id"] == original["auto_generation"] == planned["reservation_id"])
                    or current["resources"] != planned["resources"]
                    or current["owner"] != "web:" + actor["user_id"]
                    or manager.work_reference(saved["id"], saved["capability"]) != str(root)):
                fail("作業・担当者・計画時の変更予約が一致しません。")
            _restore_session(db, access, saved)
        return {"resumed": True}, {"work_id": ident, "reservation": saved["id"]}

    return service.store._admin_mutation(
        token, body.current_password, body.reason, ip, "overlay.route-restoration.resume", operation,
        authorize=lambda db, token, action: service.store._session(db, token),
    )


def resume_manual_after(service, token, ident, body, ip):
    """Rebind a manual operator's protected lease without dispatching a command."""
    from ..after_health_review import read
    from ..operation import OperationLock, load_operation_metadata
    from ..desired_compensation import _execution_approvals
    from .change_reservations import ChangeReservations
    from ..schema import canonical_sha256
    from .device_access import reference
    from .direct_changes import reservation
    from .overlay_auto import require_idle_work

    def operation(db, actor):
        row, payload, result, ws = service.resolve(db, actor, ident)
        if (
            not payload.get("desired_candidate_id")
            or payload.get("forwarding_request")
            or payload.get("preparation_job")
            or payload.get("prohibit_save") is not True
        ):
            fail("保存禁止の手動計画を確認してください。")
        require_idle_work(db, ident)
        with OperationLock(ws, "resume-manual-after"):
            root = ws.operation_root
            if (
                load_operation_metadata(root)["spec"].get("workflow_state")
                != "rollback_required"
                or any(
                    (root / f).exists()
                    for f in (
                        "apply/save-execution.json",
                        "work-completion.json",
                        "rollback/execution.json",
                        "rollback/save-execution.json",
                        "rollback/closure.json",
                    )
                )
                or read(root, "apply/execution.json").get("status", {}).get("result")
                != "APPLIED_PENDING_HEALTH"
            ):
                fail("手動投入後の After を再収集できる状態か確認してください。")
            children = db.execute(
                "SELECT actor,project,state,payload FROM jobs WHERE json_extract(payload,'$.plan_job')=? ORDER BY created,rowid",
                (ident,),
            ).fetchall()
            if len(children) < 2:
                fail("元の投入と After の完了記録がありません。")
            receipt_row = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
            ).fetchone()
            receipt = json.loads(receipt_row[0]) if receipt_row else None
            if not receipt:
                fail("元の作業の承認がありません。")
            original = json.loads(children[0]["payload"])
            for index, child in enumerate(children):
                item = json.loads(child["payload"])
                expected = (
                    ("managed-change", "apply")
                    if index == 0
                    else ("managed-health", "after")
                )
                if (
                    child["actor"] != actor["user_id"]
                    or item.get("owner") != actor["user_id"]
                    or not service.jobs.permitted(db, actor["user_id"], item)
                ):
                    fail(
                        "元の作業担当者と、対象範囲の変更・正常性確認権限が必要です。",
                        403,
                    )
                if (
                    child["state"] != "succeeded"
                    or child["project"] != row["project"]
                    or item.get("scope_id") != payload["scope_id"]
                    or item.get("auto_parent")
                    or (item.get("kind"), item.get("action")) != expected
                    or item.get("change_id") != ws.change_id
                    or item.get("operation_root") != str(ws.operations_root)
                    or item.get("approval_sha256") != receipt["sha256"]
                    or item.get("reservation_id") != original.get("reservation_id")
                ):
                    fail("投入・After の対象と承認・変更予約が一致しません。")
            approval = service.validated_approval(
                db, ident, row, payload, result, ws, receipt
            )
            if (
                approval["constraints"]["save_on_success"]
                or approval.get("purpose") == "rollback_only"
            ):
                fail("保存禁止の投入承認を確認してください。")
            targets = {item["hostname"] for item in payload["rows"]}
            if _execution_approvals(root, approval, targets, phases=("apply",))[
                "apply"
            ] != canonical_sha256(approval):
                fail("機器別の設定送信記録と元の投入承認が一致しません。")
            saved = reservation(db, original["access_key"])
            current_scope = ChangeReservations(service.inventory, service.jobs).snapshot(
                db, actor, row["project"], payload["scope_id"]
            )
            if (
                current_scope["confirmation"] != saved["confirmation"]
                or saved["id"] != original["reservation_id"]
                or saved["scope"] != payload["scope_id"]
                or saved["confirmation"] != original["reservation_confirmation"]
                or saved["root"] != original["lock_root"]
            ):
                fail("投入時と同じ変更予約を確認してください。")
            manager = Reservations(LockRoot(saved["root"]))
            manager.require_mutation_owner(
                saved["id"], saved["capability"], "web:" + actor["user_id"], str(root)
            )
            _restore_session(db, reference(db, actor, row["project"]), saved)
        return {"resumed": True}, {"work_id": ident, "reservation": saved["id"]}

    return service.store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "overlay.manual-after.resume",
        operation,
        authorize=lambda db, token, action: service.store._session(db, token),
    )
