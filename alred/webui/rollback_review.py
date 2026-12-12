"""Rollback result, log comparison and explicit work completion adapters."""

from datetime import datetime, timezone
import difflib
import json
from ..log_comparison_view import page as comparison_page
from pathlib import Path

from .. import rollback_review as common
from ..after_health_review import read
from ..health.snapshot import read_manifest_command_output, SnapshotBuildError
from ..operation import OperationError, OperationLock
from ..qualification import QualificationError
from ..schema import DocumentValidationError
from ..desired_state import DesiredError
from ..runtime_locks import LockRoot
from ..runtime_reservations import Reservations
from .after_health_review import authorize_read, idle, safe_config, receipt_matches, receipt_key, validate_actor
from .config import WebUIError
from .overlay_operations import OverlayOperations


def failure(exc):
    return WebUIError(
        "WEBUI_ROLLBACK_REVIEW",
        "切り戻しの証跡・世代・終了条件を確認できません。最新の切り戻し後確認を完了し、結果を更新してください。",
        409,
    )


def authorize_receipt(ops, db, row, payload, record):
    if not receipt_matches(db, row["id"], record):
        raise WebUIError("WEBUI_ROLLBACK_REVIEW", "観測受入の監査記録を確認できません。元の受入者が再認証してください。", 409)
    validate_actor(ops, db, row, payload, record)


def accept_observation(inventory, jobs, token, ident, body, ip):
    from ..desired_route_rollback_acceptance import accept
    ops = OverlayOperations(inventory, jobs)

    def operation(db, actor):
        try:
            row, payload, result, workspace = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            ops.authorized_accept(db, actor, row, payload)
            idle(db, ident)
            if not body.acknowledged:
                raise WebUIError("WEBUI_ROLLBACK_REVIEW", "この観測の WARN／FAIL の確認チェックが必要です。", 422)
            with OperationLock(workspace, "web-rollback-observation-accept") as lock:
                ops.pinned(ident, payload, result, workspace)
                record = accept(workspace, confirmation=body.confirmation, actor=actor["user_id"],
                    reason=body.reason, now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc), lock=lock)
                db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
                    (receipt_key(ident, record), json.dumps(record, ensure_ascii=False)))
            return record, dict(plan_job=ident, change_id=workspace.change_id, confirmation=body.confirmation)
        except (OperationError, QualificationError, DocumentValidationError, DesiredError) as exc:
            raise failure(exc) from exc

    return jobs.store._admin_mutation(token, body.current_password, body.reason, ip,
        "overlay.rollback-observation.accept", operation,
        authorize=lambda db, token, action: jobs.store._session(db, token))


def public(value):
    value.pop("artifact_paths", None)
    health = value["health"]
    value["health"] = dict(
        result=health["result"],
        counts=health["counts"],
        checks=[
            {
                k: c[k]
                for k in (
                    "host",
                    "check_id",
                    "result",
                    "classification",
                    "message",
                    "resource",
                )
                if k in c
            }
            for c in health["checks"]
        ],
    )
    for c in value.get("configs", []):
        left, right = (
            safe_config("\n".join(c.pop("before"))),
            safe_config("\n".join(c.pop("after"))),
        )
        delta = "\n".join(
            difflib.unified_diff(
                left.splitlines(),
                right.splitlines(),
                fromfile="Before",
                tofile="切り戻し後",
                lineterm="",
            )
        )
        c.update(diff=delta[:200000], truncated=len(delta) > 200000)
    if value["closure"]:
        value["closure"] = {
            k: value["closure"][k]
            for k in (
                "actor",
                "reason",
                "closed_at",
                "saved",
                "unresolved",
                "health_result",
            )
        }
    return value


def view(inventory, jobs, token, ident):
    ops = OverlayOperations(inventory, jobs)
    try:
        with jobs.store.read_snapshot() as db:
            actor, denied = jobs.store._session(db, token, readonly=True)
            if denied:
                raise denied
            row, payload, result, ws = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            idle(db, ident)
        receipts = []
        with OperationLock(ws, "web-rollback-review"):
            ops.pinned(ident, payload, result, ws)
            value = common.review(ws, configs=True,
                authorize_route_acceptance=receipts.append)
            from ..lab_rs_completion import require_closure_evidence
            from ..operation import OperationStateError
            try:
                require_closure_evidence(ws.operation_root, value["artifact_paths"].get("ds07_src_restored")
                                         or value["artifact_paths"].get("ds05a_planned_rs"))
            except OperationStateError as exc:
                value["blocking"].append(str(exc))
                value["can_close"] = False
            from ..desired_route_rollback_acceptance import review as observation_review
            observation = observation_review(ws, now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc))
            value["observation"] = None
            receipt = read(ws.operation_root, observation["accepted"]["path"]) if observation and observation["accepted"] else None
        with jobs.store.transaction(component="rollback-review.audit") as db:
            actor = jobs.access(db, token)
            current, _, _, current_ws = ops.resolve(db, actor, ident)
            if (current_ws.operation_root != ws.operation_root
                    or any(current[key] != row[key] for key in ("revision", "project", "payload", "result"))):
                raise WebUIError("WEBUI_ROLLBACK_REVIEW", "作業が更新されました。再確認してください。", 409)
            authorize_read(ops, db, actor, payload)
            idle(db, ident)
            for record in receipts:
                authorize_receipt(ops, db, row, payload, record)
            if observation:
                confirmed = bool(receipt and receipt_matches(db, ident, receipt))
                if confirmed:
                    validate_actor(ops, db, row, payload, receipt)
                try:
                    ops.authorized_accept(db, actor, row, payload)
                    can_accept = observation["eligible"] and not confirmed and (not receipt or receipt["actor"] == actor["user_id"])
                except WebUIError:
                    can_accept = False
                value["observation"] = dict(confirmation=observation["confirmation"],
                    can_accept=can_accept, accepted=confirmed, expired=observation["expired"],
                    attempt_id=observation["observation"]["attempt_id"],
                    complete=value["can_close"])
            receipt = db.execute(
                "SELECT value FROM metadata WHERE key=?",
                ("rollback-close-release:" + ident,),
            ).fetchone()
            value["released"] = bool(
                receipt and receipt[0] == value["confirmation"] and value["closure"]
            )
            value["can_close"] = value["can_close"] and jobs.permitted(
                db,
                actor["user_id"],
                {**payload, "kind": "managed-change", "mutation": True},
            )
            jobs.store.audit(
                db, actor["user_id"], "overlay.rollback-review.read", "success", ident
            )
        return public(value)
    except (OperationError, QualificationError, DocumentValidationError, DesiredError) as exc:
        raise failure(exc) from exc


def logs(inventory, jobs, token, ident, host, command, *, offset=0):
    ops = OverlayOperations(inventory, jobs)
    try:
        with jobs.store.transaction() as db:
            actor = jobs.access(db, token)
            _, payload, result, ws = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            idle(db, ident)
            with OperationLock(ws, "web-rollback-logs"):
                ops.pinned(ident, payload, result, ws)
                value = common.review(ws, configs=True)
                if not any(
                    x["host"] == host and (command == "__all__" or x["command"] == command)
                    for x in value["log_sources"]
                ):
                    raise WebUIError(
                        "WEBUI_ROLLBACK_REVIEW",
                        "指定した機器・コマンドの証跡はありません。",
                        404,
                    )
                texts, missing = [], []
                for side in ("before", "restored"):
                    snapshot_path = common.artifact(
                        ws.operation_root, value["artifact_paths"][side]
                    )
                    snapshot = read(ws.operation_root, snapshot_path)
                    commands = sorted({x["command"] for x in value["log_sources"] if x["host"] == host}) if command == "__all__" else [command]
                    chunks=[]
                    for selected in commands:
                        source = snapshot["hosts"].get(host, {}).get("sources", {}).get(selected)
                        if not source or source.get("status", "success") != "success":
                            missing.append(side + ":" + selected)
                            if command == "__all__": chunks.append(f"{host}# {selected}\n[未取得]\n")
                            continue
                        candidate = Path(source["file"])
                        if not candidate.is_absolute():
                            candidate = snapshot_path.parent / candidate
                        candidate = common.artifact(ws.operation_root, candidate)
                        if candidate.stat().st_size > 64 * 1024**2:
                            raise WebUIError("WEBUI_ROLLBACK_REVIEW", "比較元が 64 MiB を超えます。収集原本で確認してください。", 413)
                        text = read_manifest_command_output({**source, "file": str(candidate), "sha256": source["sha256"].removeprefix("sha256:")})
                        chunks.append((f"{host}# {source.get('command', selected)}\n" if command == "__all__" else "") + safe_config(text))
                        if sum(len(t) for t in chunks) > 100000:
                            break
                    texts.append("\n".join(chunks))
                delta = "\n".join(
                    difflib.unified_diff(
                        texts[0][:100000].splitlines(),
                        texts[1][:100000].splitlines(),
                        fromfile="Before",
                        tofile="切り戻し後",
                        lineterm="",
                    )
                )
                jobs.store.audit(
                    db, actor["user_id"], "overlay.rollback-logs.read", "success", ident
                )
                return dict(
                    host=host,
                    command=command,
                    comparison=comparison_page(texts[0][:100000], texts[1][:100000], offset=offset),
                    before=texts[0][:100000],
                    restored=texts[1][:100000],
                    diff=delta[:200000],
                    missing=missing,
                    truncated=any(len(t) > 100000 for t in texts)
                    or len(delta) > 200000,
                )
    except (
        OperationError,
        QualificationError,
        DocumentValidationError,
        SnapshotBuildError,
    ) as exc:
        raise failure(exc) from exc


def close(inventory, jobs, token, ident, body, ip):
    ops = OverlayOperations(inventory, jobs)

    def operation(db, actor):
        try:
            row, payload, result, ws = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            if not jobs.permitted(
                db,
                actor["user_id"],
                {**payload, "kind": "managed-change", "mutation": True},
            ):
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "対象範囲の変更権限が必要です。", 403
                )
            idle(db, ident)
            work_id = payload.get("preparation_job") or ident
            record = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + work_id,)
            ).fetchone()
            if record:
                reservation = json.loads(record[0])
                if reservation["actor"] != actor["user_id"]:
                    raise WebUIError(
                        "WEBUI_IAM_FORBIDDEN",
                        "作業担当者が終了を確認してください。",
                        403,
                    )
            else:
                from .device_access import reference

                record = db.execute(
                    "SELECT value FROM metadata WHERE key=?",
                    ("change-reservation:" + reference(db, actor, row["project"]),),
                ).fetchone()
                if not record:
                    raise WebUIError(
                        "WEBUI_ROLLBACK_REVIEW",
                        "この作業の変更予約を保持しているログインで操作してください。",
                        409,
                    )
                reservation = json.loads(record[0])
            if reservation["scope"] != payload["scope_id"]:
                raise WebUIError(
                    "WEBUI_ROLLBACK_REVIEW",
                    "作業と変更予約の Fabric が異なります。",
                    409,
                )
            root = LockRoot(reservation["root"])
            reservations = Reservations(root)
            with OperationLock(ws, "web-rollback-close") as lock:
                ops.pinned(ident, payload, result, ws)
                with root.guard():
                    item = next(
                        (
                            x
                            for x in reservations._read()
                            if x["id"] == reservation["id"]
                        ),
                        None,
                    )
                    if (
                        not item
                        or not reservations._owns(item, reservation["capability"])
                        or item.get("work_ref") not in {None, str(ws.operation_root)}
                    ):
                        raise WebUIError(
                            "WEBUI_ROLLBACK_REVIEW",
                            "現在の作業予約との対応を確認できません。",
                            409,
                        )
                    if any(
                        root._inspect(r)[k]
                        for r in item["resources"]
                        for k in ("lock", "hold")
                    ):
                        raise WebUIError(
                            "WEBUI_ROLLBACK_REVIEW",
                            "機器の実行ロックまたは復旧 hold が残っています。状態確認後に終了してください。",
                            409,
                        )
                    from ..lab_src_restoration import RECEIPT as src_receipt, RETURN_REVIEW
                    if (ws.operation_root / src_receipt).exists():
                        accepted = read(ws.operation_root, RETURN_REVIEW)
                        if accepted["work"]["lease"] != item["id"] or accepted["work"]["job"] != ident:
                            raise WebUIError("WEBUI_ROLLBACK_REVIEW", "復元を確認した工程と変更予約が一致しません。", 409)
                    jobs.store.audit(
                        db,
                        actor["user_id"],
                        "overlay.rollback.close.prepare",
                        "success",
                        ident,
                    )
                    closure = common.close(
                        ws,
                        confirmation=body.confirmation,
                        actor=actor["user_id"],
                        reason=body.reason,
                        acknowledged=body.acknowledged,
                        now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
                        lock=lock,
                        authorize_route_acceptance=lambda r: authorize_receipt(ops, db, row, payload, r),
                    )
                # Record/state are durable before release. Reauthentication retries can finish release.
                if not item["released"]:
                    reservations.update(
                        item["id"],
                        reservation["capability"],
                        item["version"],
                        action="release",
                    )
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                ("rollback-close-release:" + ident, body.confirmation),
            )
            return dict(
                closed=True, saved=closure["saved"], unresolved=closure["unresolved"]
            ), dict(plan_job=ident, work_id=work_id, confirmation=body.confirmation)
        except (OperationError, QualificationError, DocumentValidationError, DesiredError) as exc:
            raise failure(exc) from exc

    return jobs.store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "overlay.rollback.close",
        operation,
        authorize=lambda db, token, action: jobs.store._session(db, token),
    )
