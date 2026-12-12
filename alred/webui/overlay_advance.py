"""Web adapter for advance approval. Preparation never directly permits apply."""

from .approval_expiry import selection as expiry_selection, fields as expiry_fields
import json
import shlex
from datetime import datetime, timezone
from pathlib import Path

from .. import overlay_advance_approval as core
from ..approval import ApprovalError
from ..operation import OperationLock, open_operation_workspace, atomic_write_bytes
from ..overlay_preparation_baseline import MAX_BYTES, encoded, validate
from ..schema import canonical_sha256
from .config import WebUIError
from .large_files import FileSource, MAX_MANIFEST
from .offline_analysis import checked_bytes
from .artifact_sources import path_for
from .temporary_analysis import require_data
from .overlay_operations import fail, registered_state
from .audit_usage import require_capacity
from ..resource_allocation import AllocationError


def is_preparation(service, token, ident):
    with service.store.transaction() as db:
        _, row = service.jobs.access(db, token, ident)
        return bool(json.loads(row["payload"]).get("preparation_input"))


def context(service, db, actor, ident):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if not row or row["state"] != "succeeded":
        fail("完了した計画を選択してください。", 404)
    payload, result = json.loads(row["payload"]), json.loads(row["result"])
    if (
        payload.get("kind") != "overlay-plan"
        or not payload.get("preparation_input")
        or not service.jobs.readable(db, actor["user_id"], payload)
    ):
        fail("この事前計画を参照できません。", 404)
    require_data(service.store, row)
    folder = service.jobs.folder(ident, payload)
    manifest = json.loads(
        checked_bytes(
            folder / "artifacts.json", result["artifacts_sha256"], MAX_MANIFEST
        )
    )
    entries = [
        f
        for f in manifest["files"]
        if f["path"].endswith("/plan/preparation-baseline.json")
    ]
    if len(entries) != 1:
        fail("比較基準がない旧形式の計画です。計画を作成し直してください。")
    path = path_for(folder, entries[0])
    baseline = validate(
        json.loads(checked_bytes(path, entries[0]["sha256"], MAX_BYTES))
    )
    # Derive the workspace only from the checked server manifest.
    if result.get("overlay_plan", {}).get("operation"):
        _, _, _, workspace = service.resolve(db, actor, ident)
        fixed = workspace.operations_root.parent / entries[0]["path"]
        FileSource(fixed, entries[0]["sha256"], entries[0]["size"]).verify()
    else:
        if payload.get("allocation"):
            fail("予約付きの旧形式計画です。新しく準備計画を作成してください。")
        workspace = open_operation_workspace(
            folder / "operations", baseline["desired"]["metadata"]["change_id"]
        )
    return row, payload, baseline, workspace


def receipt(service, db, ident):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-advance:" + ident,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def validated(service, db, actor, ident, execution_workspace=None, *, resume_spaces=None):
    row, payload, baseline, workspace = context(service, db, actor, ident)
    saved = receipt(service, db, ident)
    if not saved:
        fail("この計画の事前承認がありません。")
    raw = checked_bytes(Path(saved["path"]), saved["sha256"], MAX_BYTES)
    FileSource(Path(saved["path"]), saved["sha256"], saved["size"]).verify()
    record = json.loads(raw)
    evaluation_time = datetime.fromtimestamp(service.store.clock(), timezone.utc)
    start = None
    if execution_workspace and (execution_workspace.operation_root / "approval/execution-start.json").exists():
        from ..approval import load_approval_record
        from ..execution_start import started_at
        pinned = load_approval_record(execution_workspace.operation_root / "approval/approval-record.json")
        start = started_at(execution_workspace.operation_root, pinned, service.summary(execution_workspace)["artifacts"])
        if start is not None and evaluation_time >= datetime.fromisoformat(record["expires_at"]):
            evaluation_time = start
    core.check(record, baseline, evaluation_time)
    from .approval_expiry import validate_existing
    validate_existing(service, db, actor, payload, record, started=start is not None)
    from ..operation import load_operation_metadata

    if (
        load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"]
        == "cancelled"
    ):
        fail("取り消した準備計画は使用できません。")
    user = db.execute("SELECT * FROM users WHERE id=?", (saved["approver"],)).fetchone()
    if not user or service.store.account_info(user)["statuses"] != ["active"]:
        fail("事前承認者のアカウントが無効です。再承認してください。")
    if (
        record["approver"].get("user_id") != user["id"]
        or record["approver"].get("project_id") != row["project"]
        or record["approver"].get("scope_id") != payload["scope_id"]
    ):
        fail("事前承認の利用者・範囲が一致しません。")
    policy = service.authorized(db, {"user_id": user["id"]}, row, payload)
    if (
        saved.get("policy") != policy
        or registered_state(service.inventory, db, row["project"])
        != payload["state"]["current"]
    ):
        fail("承認方針・公開台帳が変わりました。再計画・再承認してください。")
    if payload.get("allocation"):
        from ..resource_allocation import ResourceAllocation

        alloc = ResourceAllocation(payload["project_root"])
        state = alloc.snapshot()
        r = alloc._row(state, payload["allocation"]["id"])
        if resume_spaces is not None:
            # Reacquiring a device reservation does not authorize apply. The
            # allocation may already belong to this work's checked child plan,
            # or be reserved again after explicitly cancelling that plan.
            from ..allocation_overlay import validate_intent

            if r["state"] not in {"bound", "reserved"} or r["actor"] != payload["allocation"]["owner"]:
                fail("未投入の割当予約を確認できません。割当と作業状態を確認してください。")
            validate_intent(r, baseline["desired"], r["fabric_id"])
            if r["state"] == "bound":
                matched = False
                for plan_id, linked, meta in resume_spaces:
                    if str(linked.operation_root.resolve()) != r["operation_ref"]:
                        continue
                    linked_row = db.execute("SELECT payload FROM jobs WHERE id=?", (plan_id,)).fetchone()
                    linked_payload = json.loads(linked_row[0])
                    binding = linked_payload.get("allocation") or {}
                    matched = (
                        (plan_id == ident or linked_payload.get("preparation_job") == ident)
                        and linked_payload["scope_id"] == payload["scope_id"]
                        and binding.get("id") == r["id"]
                        and binding.get("owner") == r["actor"]
                        and binding.get("plan_hash") == r["plan_hash"]
                        and meta["spec"]["lifecycle"] != "cancelled"
                    )
                    break
                if not matched:
                    fail("割当予約とこの作業の未投入計画の対応を確認できません。")
            elif r.get("operation_ref") or r.get("plan_hash"):
                fail("未使用の割当予約に計画参照が残っています。保存状態を確認してください。")
            return record, saved, (row, payload, baseline, workspace)
        if (
            r["state"] not in {"bound", "inflight", "used", "unknown"}
            or r["actor"] != payload["allocation"]["owner"]
        ):
            fail("事前承認した予約が解除されています。再計画してください。")
        if r["operation_ref"] != str(
            (execution_workspace or workspace).operation_root.resolve()
        ):
            fail("事前承認した予約が別の計画で使用されています。")
    return record, saved, (row, payload, baseline, workspace)


def completed_execution(service, db, actor, ident, project):
    """Project a linked terminal work without rewriting its preparation baseline."""
    latest = db.execute(
        """SELECT id FROM jobs WHERE project=? AND
        json_extract(payload,'$.kind')='overlay-plan' AND
        json_extract(payload,'$.preparation_job')=? AND state='succeeded'
        ORDER BY created DESC,rowid DESC""",
        (project, ident),
    ).fetchall()
    for item in latest:
        if service.jobs.overlay_withdrawn(db, actor, item["id"]):
            continue
        _, _, _, linked = service.resolve(db, actor, item["id"])
        from ..operation import load_operation_metadata

        state = load_operation_metadata(linked.operation_root)["spec"]["workflow_state"]
        if state in {"completed", "rollback_closed"}:
            return dict(id=item["id"], change_id=linked.change_id, state=state)
        return None
    return None


def view(service, token, ident, hours=None, approval_expires_at=None):
    from .overlay_requests import presentation
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        row, payload, baseline, workspace = context(service, db, actor, ident)
        expiry = expiry_selection(service, db, actor, payload, hours, approval_expires_at)
        policy = None
        reason = ""
        valid = False
        value = core.summary(baseline)
        shown = dict(
            change_id=workspace.change_id,
            paths={},
            artifacts={"baseline": baseline["content_sha256"]},
            device_count=len(value["targets"]),
            capability_level="PLAN_ONLY",
            constraints=value["constraints"],
        )
        saved = receipt(service, db, ident)
        try:
            policy = service.authorized(db, actor, row, payload)
            if (
                registered_state(service.inventory, db, row["project"])
                != payload["state"]["current"]
            ):
                fail("台帳が変わりました。再計画してください。")
        except (WebUIError, ApprovalError) as exc:
            reason = str(exc)
        if saved:
            try:
                validated(service, db, actor, ident)
                valid = True
                reason = "事前承認済みです。変更排他を取得して before を新規収集し、準備計画を引き継いで作業前チェックを実施してください。"
            except (WebUIError, ApprovalError) as exc:
                reason = str(exc)
        orphan = None
        if not saved and policy:
            try:
                orphan = orphan_receipt(service, db, actor, ident, policy)
                reason = "事前承認ファイルは保存済みです。元の承認者が再認証して Web 記録を照合してください。期限は延長しません。"
            except (WebUIError, ApprovalError, OSError):
                if (
                    workspace.operation_root / "approval/advance-approval.json"
                ).exists():
                    reason = "事前承認の保存が途中です。保存状態を確認して再計画してください。"
        work_row = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
        ).fetchone()
        own_work = json.loads(work_row[0]) if work_row else None
        own_work = (
            own_work if own_work and own_work["actor"] == actor["user_id"] else None
        )
        public = {
            k: v
            for k, v in (saved or {}).items()
            if k
            in {
                "path",
                "sha256",
                "size",
                "confirmation",
                "approver",
                "approval_id",
                "expires_at",
            }
        } or None
        manifest = json.loads(
            checked_bytes(
                service.jobs.folder(ident, payload) / "artifacts.json",
                json.loads(row["result"])["artifacts_sha256"],
                MAX_MANIFEST,
            )
        )
        entry = next(
            f
            for f in manifest["files"]
            if f["path"].endswith("/plan/preparation-baseline.json")
        )
        baseline_path = workspace.operations_root.parent / entry["path"]
        from ..operation import load_operation_metadata
        cancelled = load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled"
        if payload.get("allocation_candidate") and not payload.get("allocation"):
            reason = "未予約の計画です。承認申請で資源を確保してください。"
        if cancelled:
            valid = False
            reason = "取り下げ済みの計画です。新しい計画を作成してください。"
        finished = completed_execution(service, db, actor, ident, row["project"])
        if finished:
            valid = False
            reason = "この準備計画から開始した作業は終了済みです。作業実績で結果・ログを確認してください。"
        from .inspection_maintenance import overlay_limits, overlay_messages
        restriction, hold = overlay_messages(overlay_limits(service.inventory, db, payload), payload)
        return dict(
            maintenance_notice=None if finished or cancelled else restriction or hold or None,
            id=ident,
            project_id=row["project"],
            scope_id=payload["scope_id"],
            scope_name=db.execute(
                "SELECT name FROM scopes WHERE id=?", (payload["scope_id"],)
            ).fetchone()[0],
            change_id=workspace.change_id,
            state="cancelled" if cancelled else "PLANNED",
            preparation_only=True,
            **presentation(db, actor, row, payload, service.jobs,
                           can_rework=bool(policy and not saved and not finished and not cancelled), restricted=bool(restriction)),
            linked_execution=finished,
            verification_state="before_required",
            can_verify=False,
            can_start_work=(not hold or own_work is not None) and not cancelled and not finished and (valid or own_work is not None)
            and service.jobs.permitted(
                db,
                actor["user_id"],
                {**payload, "kind": "managed-change", "mutation": True},
            ),
            work_started_at=own_work["started_at"] if own_work else None,
            can_apply=False,
            available_actions=[],
            execution_cli_base=None,
            before_fail_ack=None,
            summary=shown,
            confirmation=canonical_sha256(
                dict(summary=value, policy=policy, **expiry_fields(hours, approval_expires_at, "hours"), approval_lifetime=expiry["approval_lifetime"])
            ).removeprefix("sha256:"),
            policy=policy,
            approval_hours=hours,
            **expiry,
            can_approve=bool(not restriction and not finished and policy and not saved and not reason),
            blocked_reason=reason,
            approval=public,
            approval_valid=valid,
            can_reconcile=not finished and orphan is not None,
            reconciliation_confirmation=orphan["confirmation"] if orphan else None,
            cli="cd "
            + shlex.quote(str(workspace.operations_root.parent))
            + " &&\n"
            + shlex.join(
                [
                    "alred",
                    "overlay-change",
                    "approve-preparation",
                    "--change-id",
                    workspace.change_id,
                    "--operations-root",
                    str(workspace.operations_root),
                    "--preparation-baseline",
                    str(baseline_path),
                    *( ["--approval-expires-at", approval_expires_at] if approval_expires_at else ["--approval-hours", str(hours or 168)] ),
                ]
            ),
            targets=value["targets"],
            before=None,
            bastion_route=None,
        )


def approve(service, token, ident, body, ip, request_id):
    def operation(db, actor):
        row, payload, baseline, workspace = context(service, db, actor, ident)
        from .vlan_submission import require_submission
        require_submission(payload)
        from ..operation import load_operation_metadata
        if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled":
            fail("取り下げ済みの計画は承認できません。")
        policy = service.authorized(db, actor, row, payload)
        from .inspection_maintenance import require_overlay
        require_overlay(service.inventory, db, payload)
        if (
            registered_state(service.inventory, db, row["project"])
            != payload["state"]["current"]
        ):
            fail("台帳が変わりました。再計画してください。")
        expiry = expiry_selection(service, db, actor, payload, body.approval_hours, body.approval_expires_at)
        expected = canonical_sha256(
            dict(
                summary=core.summary(baseline), policy=policy, **expiry_fields(body.approval_hours, body.approval_expires_at, "hours"), approval_lifetime=expiry["approval_lifetime"]
            )
        ).removeprefix("sha256:")
        if (
            body.confirmation != expected
            or body.confirm_change_id != workspace.change_id
        ):
            fail("確認した計画・Change ID が一致しません。再確認してください。")
        with OperationLock(workspace, "advance-approve"):
            old = receipt(service, db, ident)
            if old:
                validated(service, db, actor, ident)
                return old, dict(plan_job=ident, repeated=True)
            path = workspace.operation_root / "approval/advance-approval.json"
            if path.exists():
                fail(
                    "事前承認ファイルと Web 記録の照合が必要です。再承認は保留します。"
                )
            record = core.create(
                baseline,
                approver=dict(
                    user_id=actor["user_id"],
                    username=actor["username"],
                    project_id=row["project"],
                    scope_id=payload["scope_id"],
                    request_id=request_id,
                ),
                expires_at=expiry["proposed_expiry"],
                now=datetime.fromtimestamp(service.store.clock(), timezone.utc),
            )
            raw = encoded(record)
            atomic_write_bytes(workspace.operation_root, path, raw)
            import hashlib

            saved = dict(
                path=str(path),
                sha256=hashlib.sha256(raw).hexdigest(),
                size=len(raw),
                confirmation=expected,
                approver=actor["user_id"],
                approval_id=record["approval_id"],
                expires_at=record["expires_at"],
                policy=policy,
            )
            from .work_policy import effective
            scopes, _ = service.jobs.iam._graph(db, actor['user_id'])
            saved['work_policy'] = effective(db, scopes, payload['scope_id'])
            atomic_write_bytes(
                workspace.operation_root,
                workspace.operation_root / "approval/advance-receipt.json",
                encoded(saved),
            )
            if payload.get("allocation"):
                from ..allocation_overlay import validate_payload

                alloc, state, reservation = validate_payload(payload)
                alloc.bind(
                    reservation["id"],
                    str(workspace.operation_root.resolve()),
                    payload["allocation"]["plan_hash"],
                    state["revision"],
                    actor=payload["allocation"]["actor"],
                    replan_previous_ref=payload["allocation"].get("replan_previous_ref"),
                )
            db.execute(
                "INSERT INTO metadata VALUES (?,?)",
                ("overlay-advance:" + ident, json.dumps(saved)),
            )
            return saved, dict(plan_job=ident, approval_id=record["approval_id"])

    try:
        return service.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "overlay.advance.approve",
            operation,
            authorize=lambda db, token, action: service.store._session(db, token),
        )
    except ApprovalError as exc:
        fail(str(exc))
    except AllocationError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc


def verified_context(service, db, actor, ident, row, payload, result, workspace, *, allow_unverified=False):
    if not payload.get("preparation_job"):
        fail("引き継ぐ事前承認がありません。")
    if not service.jobs.permitted(
        db, actor["user_id"], {**payload, "kind": "managed-change", "mutation": True}
    ):
        fail("作業前チェックには対象機器の変更権限が必要です。", 403)
    work = work_context(service, db, actor, payload["preparation_job"])
    record, saved, source = validated(
        service, db, actor, payload["preparation_job"], execution_workspace=workspace
    )
    from ..overlay_preparation_baseline import require_fresh_before

    fresh = dict(source[2], created_at=work["started_at"])
    before = json.loads(
        (workspace.operation_root / "health/before/snapshot.json").read_bytes()
    )
    require_fresh_before(fresh, before, record["summary"]["targets"])
    before_job = db.execute(
        "SELECT payload, actor FROM jobs WHERE id=?", (payload["before_ref"]["id"],)
    ).fetchone()
    if (
        not before_job
        or before_job["actor"] != actor["user_id"]
        or json.loads(before_job["payload"]).get("access_key")
        not in work.get("access_keys", [work["access_key"]])
    ):
        fail(
            "作業を開始した担当者が変更排他の保持中に取得した before を使用してください。"
        )
    # Verify separation policy against both the original and current planner.
    service.authorized(db, {"user_id": saved["approver"]}, row, payload)
    service.pinned(ident, payload, result, workspace)
    current, comparison = core.verify(
        workspace,
        record,
        now=datetime.fromtimestamp(service.store.clock(), timezone.utc),
        allow_unverified=allow_unverified,
    )
    return record, saved, current


def verify(service, token, ident, confirmation):
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        return verify_locked(service, db, actor, ident, confirmation)


def capability_acceptance_policy(service, db, actor, row, payload):
    from .iam import roles_for
    from .role_policy import permits
    from .work_policy import effective
    scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
    if not all(any(permits(db, row["project"], roles_for(scopes, grants, scope), "accept_capability_warning") for scope in group) for group in payload["required_scopes"]):
        fail("設定対象すべての「未検証の機種・OS の確認と受入」権限が必要です。", 403)
    policy = effective(db, scopes, payload["scope_id"])
    if "capability_unverified" not in policy["acceptance_categories"]:
        fail("作業ポリシーで未検証の機種・OS の受入が許可されていません。", 403)
    return policy


def accept_capability(service, token, ident, body, ip):
    def operation(db, actor):
        result = verify_locked(service, db, actor, ident, body.confirmation, acceptance=body)
        return result, dict(job=ident, category="capability_unverified")
    return service.store._admin_mutation(token, body.current_password, body.reason, ip, "overlay.warning.accept", operation,
                                        authorize=lambda db, token, action: service.store._session(db, token))


def verify_locked(service, db, actor, ident, confirmation, *, acceptance=None):
    from ..collection_catalog import sha
    row, payload, result, workspace = service.resolve(db, actor, ident)
    require_capacity(
        service.store, path=workspace.operation_root, additional_bytes=4 * 1024**2
    )
    from .inspection_maintenance import require_overlay
    require_overlay(service.inventory, db, payload)
    with OperationLock(workspace, "advance-verification") as lock:
        record, saved, current = verified_context(
            service, db, actor, ident, row, payload, result, workspace, allow_unverified=acceptance is not None
        )
        if acceptance is not None and acceptance.confirm_change_id != workspace.change_id:
            fail("確認対象の計画が変わりました。再取得してください。")
        expected = canonical_sha256(current)
        if acceptance is not None:
            current_policy = capability_acceptance_policy(service, db, actor, row, payload)
            expected = canonical_sha256(dict(summary=current, policy=current_policy, original=record["content_sha256"]))
        if expected != confirmation:
            fail("確認した作業前計画が変わりました。状態を再取得してください。")
        key = "overlay-approval:" + ident
        old = db.execute(
            "SELECT value FROM metadata WHERE key=?", (key,)
        ).fetchone()
        if old:
            service.validated_approval(
                db, ident, row, payload, result, workspace, json.loads(old[0])
            )
            return dict(verified=True, repeated=True)
        if list(
            (workspace.operation_root / "approval").glob("approval-record*.json")
        ):
            fail("承認ファイルと Web の記録の照合が必要です。自動再送しません。")
        evidence = None
        if acceptance is not None:
            policy = capability_acceptance_policy(service, db, actor, row, payload)
            if not current.get("capability_warning") or not acceptance.acknowledge_unverified:
                fail("未検証の機種・OS と生成 Config の確認チェックが必要です。", 422)
            evidence = dict(schema_version=1, category="capability_unverified", actor=actor["user_id"], username=actor["username"],
                            reason=acceptance.reason, accepted_at=datetime.fromtimestamp(service.store.clock(), timezone.utc).isoformat(),
                            execution_plan=current["artifacts"]["execution_plan"], approval_id=record["approval_id"], policy_sha256=canonical_sha256(policy))
        from ..runtime_reservations import Reservations
        from ..runtime_locks import LockRoot

        work = work_context(service, db, actor, payload["preparation_job"])
        _, _, _, previous = context(service, db, actor, payload["preparation_job"])
        Reservations(LockRoot(work["root"])).pin_work(
            work["id"],
            work["capability"],
            str(workspace.operation_root),
            previous_ref=str(previous.operation_root),
        )
        output = core.authorize(
            workspace,
            record,
            lock=lock,
            now=datetime.fromtimestamp(service.store.clock(), timezone.utc),
            warning_acceptance=evidence,
        )
        raw = output.read_bytes()
        authorized = json.loads(raw)
        receipt = dict(
            path=str(output),
            sha256=sha(raw),
            size=len(raw),
            confirmation=confirmation,
            approver=saved["approver"],
            approval_id=authorized["approval_id"],
            expires_at=authorized["expires_at"],
        )
        db.execute("INSERT INTO metadata VALUES (?,?)", (key, json.dumps(receipt)))
        service.store.audit(
            db, actor["user_id"], "overlay.advance.verify", "success", ident
        )
        return dict(verified=True, repeated=False)


def pin_reapproved_work(service, db, payload, workspace):
    """A new human approval may replace advance approval after a changed plan."""
    ident = payload.get("preparation_job")
    if not ident:
        return
    old = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
    ).fetchone()
    if not old:
        return  # Legacy/manual workflow without a retained work reservation.
    owner = {"user_id": json.loads(old[0])["actor"]}
    work = work_context(service, db, owner, ident)
    if not service.jobs.permitted(
        db, owner["user_id"], {**payload, "kind": "managed-change", "mutation": True}
    ):
        fail("作業担当者の変更権限が失効しています。再計画してください。", 403)
    from ..overlay_preparation_baseline import require_fresh_before

    before = json.loads(
        (workspace.operation_root / "health/before/snapshot.json").read_bytes()
    )
    require_fresh_before(
        {"created_at": work["started_at"]},
        before,
        [r["hostname"] for r in payload["rows"]],
    )
    source = db.execute(
        "SELECT payload, actor FROM jobs WHERE id=?", (payload["before_ref"]["id"],)
    ).fetchone()
    if (
        not source
        or source["actor"] != owner["user_id"]
        or json.loads(source["payload"]).get("access_key")
        not in work.get("access_keys", [work["access_key"]])
    ):
        fail("作業担当者が排他保持中に新規収集した before で再計画してください。")
    _, _, _, previous = context(service, db, owner, ident)
    from ..runtime_reservations import Reservations
    from ..runtime_locks import LockRoot

    Reservations(LockRoot(work["root"])).pin_work(
        work["id"],
        work["capability"],
        str(workspace.operation_root),
        previous_ref=str(previous.operation_root),
    )


def start_work(service, token, ident):
    from .device_access import reference
    from .direct_changes import reservation
    from ..runtime_reservations import Reservations
    from ..runtime_locks import LockRoot

    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        row, payload, _, workspace = context(service, db, actor, ident)
        if completed_execution(service, db, actor, ident, row["project"]):
            fail("終了済みの作業は再開始できません。新しい変更計画を作成してください。")
        from ..operation import load_operation_metadata
        if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled":
            fail("取り下げ済みの計画は再開できません。新しい計画を作成してください。")
        if not service.jobs.permitted(
            db,
            actor["user_id"],
            {**payload, "kind": "managed-change", "mutation": True},
        ):
            fail("作業開始には変更権限が必要です。", 403)
        access = reference(db, actor, row["project"])
        require_capacity(service.store)
        old = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
        ).fetchone()
        if not old:
            from .inspection_maintenance import require_overlay
            require_overlay(service.inventory, db, payload, apply=True)
        if old:
            work = json.loads(old[0])
            if work["actor"] != actor["user_id"]:
                fail("作業を開始した担当者が再開してください。", 403)
            original = next((i for i in Reservations(LockRoot(work["root"])).listing() if i["id"] == work["id"]), None)
            reacquire = not original or not original["active"]
            if reacquire:
                if work.get("lease_schema") != 2 or original and original["busy"]:
                    fail("旧作業の未投入・ロック解放を確認できません。状態確認を完了してください。")
                saved = reservation(db, access)
                if saved["scope"] != payload["scope_id"] or saved["id"] == work["id"]:
                    fail("計画と同じ Fabric の予約を再取得してください。")
                from .overlay_withdrawal import inspect

                # Check every linked job and plan before reattaching the lease;
                # the browser guard alone is not a mutation boundary.
                # Expired idle leases are pruned on acquisition. pin_work below
                # checks locks/holds on the new reservation before accepting it.
                _, spaces, *_ = inspect(service, db, actor, ident, restart_before=True, resuming_expired_work=True)
                validated(service, db, actor, ident, resume_spaces=spaces)
                Reservations(LockRoot(saved["root"])).pin_work(saved["id"], saved["capability"], str(workspace.operation_root))
                previous = [r[0] for r in db.execute("SELECT id FROM jobs WHERE json_extract(payload,'$.overlay_work')=? AND json_extract(payload,'$.purpose')='before'", (ident,))]
                db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("overlay-before-restart:" + ident, json.dumps(previous)))
                service.store.audit(db, actor["user_id"], "overlay.work.reacquire", "success", ident)
                work.update(saved, started_at=datetime.fromtimestamp(service.store.clock(), timezone.utc).isoformat())
            else:
                saved = reservation(db, work["access_key"])
                if saved["id"] != work["id"]:
                    fail("作業の変更予約が変わっています。再開できません。")
            current = db.execute(
                "SELECT value FROM metadata WHERE key=?",
                ("change-reservation:" + access,),
            ).fetchone()
            if current and json.loads(current[0])["id"] != saved["id"]:
                previous = json.loads(current[0])
                held = next((item for item in Reservations(LockRoot(previous["root"])).listing() if item["id"] == previous["id"]), None)
                if held and (held["active"] or held["busy"]):
                    fail("現在の別の変更予約を返却してから再開してください。")
            # Explicit resume restores this Project's access only; no implicit login grant.
            keys = list(
                dict.fromkeys([*work.get("access_keys", [work["access_key"]]), access])
            )
            work.update(access_key=access, access_keys=keys)
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                ("change-reservation:" + access, json.dumps(saved)),
            )
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)", (access, "write")
            )
            db.execute(
                "UPDATE metadata SET value=? WHERE key=?",
                (json.dumps(work), "overlay-work:" + ident),
            )
        else:
            validated(service, db, actor, ident)
            saved = reservation(db, access)
            if saved["scope"] != payload["scope_id"]:
                visible = {
                    s["id"]: s["name"]
                    for s in service.store.scopes(actor["user_id"], db=db)
                }
                planned = visible.get(payload["scope_id"], "計画対象 Fabric")
                held = visible.get(saved["scope"], "現在は参照権限のない Fabric")
                fail(
                    f"作業開始を中止しました。計画の Fabric：{planned}、"
                    f"現在の変更予約：{held}。承認は取り消されていません。"
                    "ヘッダーの変更予約から現在の予約を確認・返却し、"
                    "この計画の「対象 Fabric の変更予約」から予約を取得して"
                    "作業開始を再実行してください。予約は自動で切り替えません。"
                )
            work = dict(
                saved,
                lease_schema=2,
                actor=actor["user_id"],
                access_key=access,
                started_at=datetime.fromtimestamp(
                    service.store.clock(), timezone.utc
                ).isoformat(),
            )
            Reservations(LockRoot(saved["root"])).pin_work(
                saved["id"], saved["capability"], str(workspace.operation_root)
            )
            db.execute(
                "INSERT INTO metadata VALUES (?,?)",
                ("overlay-work:" + ident, json.dumps(work)),
            )
        service.store.audit(
            db, actor["user_id"], "overlay.work.start", "success", ident
        )
        return dict(started=True, started_at=work["started_at"])


def work_context(service, db, actor, ident):
    from .direct_changes import reservation

    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
    ).fetchone()
    if not row:
        fail(
            "事前計画の「作業を開始して排他を保持」を実施してから before を新規収集してください。"
        )
    work = json.loads(row[0])
    if work["actor"] != actor["user_id"]:
        fail("作業を開始した担当者が作業前チェックを実施してください。", 403)
    saved = reservation(db, work["access_key"])
    if saved["id"] != work["id"]:
        fail("作業の変更予約が変わりました。作業前収集からやり直してください。")
    return work


def orphan_receipt(service, db, actor, ident, policy):
    from .config import read_private

    row, payload, baseline, workspace = context(service, db, actor, ident)
    path = workspace.operation_root / "approval/advance-receipt.json"
    saved = json.loads(read_private(path, maximum=MAX_BYTES))
    if (
        saved["approver"] != actor["user_id"]
        or saved["policy"] != policy
        or Path(saved["path"])
        != workspace.operation_root / "approval/advance-approval.json"
    ):
        fail("元の事前承認者と承認方針で照合してください。", 403)
    raw = checked_bytes(Path(saved["path"]), saved["sha256"], MAX_BYTES)
    FileSource(Path(saved["path"]), saved["sha256"], saved["size"]).verify()
    record = json.loads(raw)
    core.check(
        record, baseline, datetime.fromtimestamp(service.store.clock(), timezone.utc)
    )
    if (
        record["approver"]["user_id"] != actor["user_id"]
        or record["approval_id"] != saved["approval_id"]
    ):
        fail("承認ファイルと照合情報が一致しません。")
    if (
        registered_state(service.inventory, db, row["project"])
        != payload["state"]["current"]
    ):
        fail("台帳が変わりました。再計画してください。")
    return saved


def reconcile(service, token, ident, body, ip):
    def operation(db, actor):
        row, payload, _, workspace = context(service, db, actor, ident)
        policy = service.authorized(db, actor, row, payload)
        with OperationLock(workspace, "advance-reconcile"):
            saved = orphan_receipt(service, db, actor, ident, policy)
            if (
                body.confirm_change_id != workspace.change_id
                or body.confirmation != saved["confirmation"]
            ):
                fail("事前承認の照合内容が一致しません。")
            if payload.get("allocation"):
                from ..allocation_overlay import validate_payload
                from ..resource_allocation import ResourceAllocation

                alloc = ResourceAllocation(payload["project_root"])
                state = alloc.snapshot()
                r = alloc._row(state, payload["allocation"]["id"])
                if r["state"] == "reserved":
                    alloc, state, r = validate_payload(payload)
                    alloc.bind(
                        r["id"],
                        str(workspace.operation_root.resolve()),
                        payload["allocation"]["plan_hash"],
                        state["revision"],
                        actor=payload["allocation"]["actor"],
                        replan_previous_ref=payload["allocation"].get("replan_previous_ref"),
                    )
                elif (
                    r["state"] != "bound"
                    or r["operation_ref"] != str(workspace.operation_root.resolve())
                    or r["plan_hash"] != payload["allocation"]["plan_hash"]
                ):
                    fail("予約の固定状態が変わりました。照合を停止します。")
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                ("overlay-advance:" + ident, json.dumps(saved)),
            )
            return saved, dict(plan_job=ident, approval_id=saved["approval_id"])

    try:
        return service.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "overlay.advance.reconcile",
            operation,
            authorize=lambda db, token, action: service.store._session(db, token),
        )
    except ApprovalError as exc:
        fail(str(exc))
    except AllocationError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
