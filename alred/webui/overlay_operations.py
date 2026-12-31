"""Web identity and policy adapter over the standalone Operation lifecycle."""

from .approval_expiry import selection as expiry_selection, fields as expiry_fields
import json
import shlex
import yaml
from datetime import datetime, timezone
from pathlib import Path

from ..approval import (
    ApprovalError,
    CapabilityApprovalError,
    PlanEvidenceError,
    build_approval_summary,
    create_web_approval_record,
    validate_approval,
)
from ..collection_catalog import encoded, sha
from ..operation import (
    OperationError,
    OperationLock,
    open_operation_workspace,
    load_operation_metadata,
    preflight_operation_workspace,
)
from ..schema import canonical_sha256, validate_document, DocumentValidationError
from .config import WebUIError, read_private
from .iam import roles_for
from .role_policy import permits
from . import approval_policy
from .large_files import FileSource, MAX_MANIFEST
from .offline_analysis import checked_bytes
from .audit_usage import require_capacity


def fail(message, status=409):
    raise WebUIError("WEBUI_OVERLAY_OPERATION", message, status)


class OverlayOperations:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def resolve(self, db, actor, ident):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row or row["state"] != "succeeded":
            fail("公開済みの Overlay 計画がありません。", 404)
        payload, result = json.loads(row["payload"]), json.loads(row["result"])
        if payload.get("kind") != "overlay-plan" or not self.jobs.readable(
            db, actor["user_id"], payload
        ):
            fail("この計画を参照する権限がありません。", 404)
        ref = result.get("overlay_plan", {}).get("operation")
        if not ref:
            fail("実行用 Operation が未登録です。変更計画を新しく作成してください。")
        _, registered = self.inventory.registered(db, row["project"])
        bindings = self.inventory.bindings(db, row["project"])
        if bindings.get(("fabric", ref["fabric_id"])) != payload["scope_id"]:
            fail("Fabric の対応が変わっています。再計画してください。")
        expected = (
            registered.root
            / "fabrics"
            / ref["fabric_id"]
            / "operations/managed"
            / ident
            / "operations"
        )
        if Path(ref["root"]) != expected or any(
            p.is_symlink() for p in [expected, *expected.parents]
        ):
            fail("実行用 Operation の保存先を確認してください。")
        try:
            workspace = open_operation_workspace(expected, ref["change_id"])
        except (DocumentValidationError, yaml.YAMLError, UnicodeError) as exc:
            raise WebUIError(
                "WEBUI_OVERLAY_OPERATION",
                "Operation metadata の形式が不正です。保存状態を確認してください。",
                409,
            ) from exc
        return row, payload, result, workspace

    def pinned(self, ident, payload, result, workspace):
        if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled":
            fail("取り下げ済みの計画です。新しい計画を作成してください。")
        folder = self.jobs.folder(ident, payload)
        manifest = json.loads(
            checked_bytes(
                folder / "artifacts.json", result["artifacts_sha256"], MAX_MANIFEST
            )
        )
        prefix = (
            "operations/"
            + workspace.operation_root.relative_to(workspace.operations_root).as_posix()
            + "/"
        )
        found = set()
        for entry in manifest["files"]:
            logical = Path(entry["path"])
            if logical.is_absolute() or ".." in logical.parts:
                fail("計画の参照 path が不正です。")
            if logical.parts and logical.parts[0] == "context-inputs":
                FileSource(
                    workspace.operations_root.parent / logical,
                    entry["sha256"],
                    entry["size"],
                ).verify()
                continue
            if not entry["path"].startswith(prefix):
                continue
            relative = Path(entry["path"][len(prefix) :])
            if relative.is_absolute() or ".." in relative.parts:
                fail("計画の参照 path が不正です。")
            if relative.parts[0] not in {
                "plan",
                "generated-config",
                "rollback-config",
            } and relative.as_posix() not in {
                "health/execution-context.yaml",
                "health/resolved-roles.yaml",
                "health/resolved-profiles.yaml",
            }:
                continue
            FileSource(
                workspace.operation_root / relative, entry["sha256"], entry["size"]
            ).verify()
            found.add(relative.as_posix())
        if not {"plan/execution-plan.json", "plan/rollback-plan.json"} <= found:
            fail("承認する計画の公開証跡が不足しています。")

    def summary(self, workspace):
        return build_approval_summary(
            workspace,
            plan_path=workspace.operation_root / "plan/execution-plan.json",
            rollback_plan_path=workspace.operation_root / "plan/rollback-plan.json",
            save_on_success=None,
        )

    def authorized(self, db, actor, row, payload):
        from ..lab_access import reservation_context
        from ..project import ProjectError
        _, backend = self.inventory.registered(db,row["project"])
        try:
            context = reservation_context(backend,payload["rows"])
        except ProjectError:
            fail("Before の稼働先を確認できません。ラボの登録と台帳を確認してください。")
        if context != payload.get("before_lab_runtime"):
            fail("Before 収集時とラボの稼働先が異なります。再収集・再計画してください。")
        if not payload.get("preparation_input") and payload["before_ref"].get("input_source") != "device":
            fail(
                "外部ログの before から作った計画は承認できません。機器から取得した before で計画を作成してください。"
            )
        accepted=payload.get('before_fail_ack')
        if accepted:
            user=db.execute('SELECT * FROM users WHERE id=?',(accepted.get('actor'),)).fetchone()
            if not user or self.store.account_info(user)['statuses']!=['active']:
                fail('Before FAIL 受入者が無効です。現在の権限で再確認してください。')
            self.authorized_accept(db,{'user_id':user['id']},row,payload)
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        if not all(
            any(
                permits(db, row["project"], roles_for(scopes, grants, s), "approve")
                for s in group
            )
            for group in payload["required_scopes"]
        ):
            fail("設定対象すべての「Overlay 計画の承認」権限が必要です。", 403)
        return approval_policy.require(
            db,
            scopes,
            payload["scope_id"],
            planner=row["actor"],
            approver=actor["user_id"],
        )

    def authorized_accept(self, db, actor, row, payload):
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        from .work_policy import effective
        if "health" not in effective(db, scopes, payload["scope_id"])["acceptance_categories"]:
            fail("作業ポリシーで正常性 WARN／FAIL の受入が許可されていません。", 403)
        if not all(any(s in scopes and permits(db, row["project"],
                roles_for(scopes, grants, s), "accept_health_fail") for s in group)
                for group in payload["required_scopes"]):
            fail("設定対象すべての「FAIL 時の受け入れ」権限が必要です。", 403)

    def validated_approval(self, db, ident, row, payload, result, workspace, receipt):
        """Recheck the recorded approver, rather than trusting a historic receipt."""
        if not receipt:
            fail("Web の承認記録がありません。承認状態を確認してください。")
        user = db.execute(
            "SELECT * FROM users WHERE id=?", (receipt["approver"],)
        ).fetchone()
        if not user or self.store.account_info(user)["statuses"] != ["active"]:
            fail(
                "承認担当者のアカウントが有効ではありません。再計画して有効な担当者が承認してください。"
            )
        self.authorized(db, {"user_id": user["id"]}, row, payload)
        source = FileSource(Path(receipt["path"]), receipt["sha256"], receipt["size"])
        raw = checked_bytes(source.path, receipt["sha256"], MAX_MANIFEST)
        source.verify()
        record = json.loads(raw)
        if (
            record.get("approval_method") not in {"web_reauthenticated", "preparation_verified"}
            or record.get("approver", {}).get("user_id") != user["id"]
            or record.get("approver", {}).get("project_id") != row["project"]
            or record.get("approver", {}).get("scope_id") != payload["scope_id"]
            or record.get("approval_id") != receipt["approval_id"]
        ):
            fail(
                "承認ファイルと担当者の記録が一致しません。Operation の照合が必要です。"
            )
        if record.get("approval_method") == "preparation_verified":
            from .overlay_advance import validated, work_context
            work_row = db.execute("SELECT value FROM metadata WHERE key=?", ("overlay-work:" + payload["preparation_job"],)).fetchone()
            if not work_row:
                fail("作業開始の記録がありません。")
            work_context(self, db, {"user_id": json.loads(work_row[0])["actor"]}, payload["preparation_job"])
            source, _, _ = validated(self, db, {"user_id": user["id"]}, payload["preparation_job"], execution_workspace=workspace)
            if record.get("preparation_verification", {}).get("advance_approval") != source:
                fail("元の事前承認と検証証跡が一致しません。")
        accepted = record.get("preparation_verification", {}).get("warning_acceptance")
        if accepted:
            from .overlay_advance import capability_acceptance_policy
            accepter = db.execute("SELECT * FROM users WHERE id=?", (accepted["actor"],)).fetchone()
            if not accepter or self.store.account_info(accepter)["statuses"] != ["active"]:
                fail("警告受入者が無効です。現在の権限で再確認してください。")
            capability_acceptance_policy(self, db, {"user_id": accepter["id"]}, row, payload)
        current = self.summary(workspace)
        validate_approval(
            record,
            expected_change_id=workspace.change_id,
            expected_artifacts=current["artifacts"],
            now=datetime.fromtimestamp(self.store.clock(), timezone.utc),
            operation_root=workspace.operation_root,
        )
        from .approval_expiry import validate_existing
        from ..execution_start import started_at
        validate_existing(self, db, {"user_id": user["id"]}, payload, record, started=started_at(workspace.operation_root, record, current["artifacts"]) is not None)
        self.pinned(ident, payload, result, workspace)
        return record

    def view(self, token, ident, approval_hours=None, approval_expires_at=None):
        from . import overlay_advance
        from .overlay_requests import presentation
        if overlay_advance.is_preparation(self, token, ident):
            return overlay_advance.view(self, token, ident, approval_hours, approval_expires_at)
        with self.store.read_connection() as db:
            actor, denied = self.store._session(db, token, readonly=True)
            if denied:
                raise denied
            row, payload, result, workspace = self.resolve(db, actor, ident)
            expiry = expiry_selection(self, db, actor, payload, approval_hours, approval_expires_at)
            metadata = load_operation_metadata(workspace.operation_root)
            reason, summary, policy = "", None, None
            try:
                policy = self.authorized(db, actor, row, payload)
                self.pinned(ident, payload, result, workspace)
                summary = self.summary(workspace)
            except (ApprovalError, WebUIError, OperationError) as exc:
                reason = (
                    str(exc)
                    if isinstance(exc, (WebUIError, CapabilityApprovalError, PlanEvidenceError))
                    else "実行検証済みの計画・固定成果物を確認してください。承認条件を満たしていません。 ["
                    + getattr(exc, "code", "APPROVAL_INVALID")
                    + "]"
                )
            if payload.get("allocation_candidate") and not payload.get("allocation"):
                reason = "未予約の計画です。承認申請で資源を確保してください。"
            receipt = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
            ).fetchone()
            state = metadata["spec"]["workflow_state"]
            cancelled = metadata["spec"]["lifecycle"] == "cancelled"
            approval = json.loads(receipt[0]) if receipt else None
            orphan = not receipt and any(
                (workspace.operation_root / "approval").glob("approval-record*.json")
            )
            if orphan:
                reason = "承認ファイルと Web の記録が一致しません。Operation の照合が必要です。再承認・投入は保留します。"
            approval_valid = False
            save_allowed = bool(summary and summary["constraints"]["save_on_success"])
            if state != "plan_ready":
                reason = {
                    "apply_running": "承認済み Config の投入中です。",
                    "apply_completed": "投入応答を確認しました。after の正常性確認と設定保存は未完了です。",
                    "rollback_required": "変更の失敗・部分投入を確認し、復旧方法を判断してください。自動再送しません。",
                    "device_state_unknown": "変更の成否が不明です。コンソールと機器状態を照合してください。",
                }.get(
                    state,
                    "この実行状態では承認できません。承認証跡と状態の照合が必要です。",
                )
                if approval:
                    try:
                        record = self.validated_approval(
                            db, ident, row, payload, result, workspace, approval
                        )
                        save_allowed = record["constraints"]["save_on_success"]
                        approval_valid = True
                        reason = {
                            "approved": "承認済みです。",
                            "after_completed": "after の判定が完了しました。保存前に共通 executor が結果と実機 Config を検証します。",
                            "completed": "作業が完了しました。設定保存の実施有無は終了証跡で確認してください。",
                            "rolled_back": "rollback の投入応答を確認しました。復旧後の正常性確認・保存は未完了です。",
                            "rolled_back_and_verified": ("切り戻し後の正常性確認が完了しました。切り戻し Config を保存できます。"
                                if save_allowed else "切り戻し後の正常性確認が完了しました。設定を保存せずに終了してください。"),
                            "rollback_health_failed": "復旧後の状態を確認できません。Checklist と復旧検証の根拠を確認してください。再収集は新しい attempt として保存し、以前の結果は保持します。",
                        }.get(state, reason)
                    except (WebUIError, PlanEvidenceError) as exc:
                        reason = str(exc)
                    except (ApprovalError, OperationError):
                        reason = "承認が期限切れ、または承認後の成果物が変更されています。再計画して承認し直してください。"
            reconciliation = None
            if orphan and state == "approved" and summary and policy:
                try:
                    reconciliation = self.orphan_receipt(
                        db, actor, ident, row, payload, result, workspace, policy
                    )
                    reason = "承認ファイルの保存後に Web の記録が確定していません。元の承認者が再認証して照合できます。期限は延長しません。"
                except (ApprovalError, OperationError, WebUIError) as exc:
                    reason = (
                        str(exc)
                        if isinstance(exc, WebUIError)
                        else "承認ファイルの条件を満たしていません。再計画してください。"
                    )
            from .managed_changes import ACTION_STATES

            permitted = approval_valid and self.jobs.permitted(
                db,
                actor["user_id"],
                {**payload, "kind": "managed-change", "mutation": True},
            )
            if cancelled:
                permitted = False
                approval_valid = False
                state = "cancelled"
                reason = "取り下げ済みの計画です。履歴は保持されています。新しい計画を作成してください。"
            actions = [
                action
                for action, states in ACTION_STATES.items()
                if permitted
                and state in states
                and (action not in {"save", "save-rollback"} or save_allowed)
                and (not approval or approval.get("purpose") != "rollback_only" or action in {"rollback", "verify-rollback", "save-rollback"})
                and (
                    action not in {"after", "verify-rollback"}
                    or self.jobs.permitted(
                        db, actor["user_id"], {**payload, "kind": "managed-health"}
                    )
                )
            ]
            if "after" in actions:
                from ..overlay_health_retry import eligible
                try:
                    eligible(workspace)
                    if state == "rollback_required":
                        reason = "After の正常性確認が未完了、または判定が正常ではありません。工程 5 で機器正常性と設定差分の詳細を確認してください。受入可能な機器状態 FAIL は理由・再認証で受け入れられます。不明・収集不完全は根拠確認と After 再実行が必要です。設定保存は保留中です。"
                except OperationError:
                    actions.remove("after")
            if permitted and save_allowed and state == "rollback_required":
                from .after_health_review import validate_for_save
                try:
                    validate_for_save(self, db, row, payload, workspace)
                    actions.append("save")
                    reason = "機器状態 FAIL を理由・再認証付きで受入済みです。元の判定は FAIL のまま保持します。保存は別操作です。"
                except (OperationError, WebUIError, DocumentValidationError):
                    pass
            if state == "rollback_closed":
                from ..rollback_review import validate_closure
                closure = validate_closure(workspace.operation_root)
                reason = "切り戻し作業は終了済みです。" + ("未解決の正常性判定と理由を保持しています。" if closure["unresolved"] else "Config 復元を確認して終了しました。")
                actions = []
            elif state == "rollback_health_failed":
                reason = "切り戻し後の正常性に未解決事項があります。「切り戻し結果・Before 比較・終了」で Config 復元・判定理由・ログを確認してください。設定復元の条件を満たせば、未解決事項を残して保存せず終了できます。"
            warning_acceptance = None
            verification_reason = ""
            can_verify = False
            if state == "plan_ready" and payload.get("preparation_job") and not approval:
                try:
                    from .overlay_advance import verified_context
                    _, _, summary = verified_context(self, db, actor, ident, row, payload, result, workspace)
                    can_verify = True
                    reason = ""  # Verification is not a new approval by the executor.
                except (ApprovalError, WebUIError, OperationError) as exc:
                    verification_reason = str(exc)
                    try:
                        from .overlay_advance import capability_acceptance_policy
                        original_record, _, candidate = verified_context(self, db, actor, ident, row, payload, result, workspace, allow_unverified=True)
                        if candidate.get("capability_warning"):
                            acceptance_policy = capability_acceptance_policy(self, db, actor, row, payload)
                            warning_acceptance = dict(confirmation=canonical_sha256(dict(summary=candidate, policy=acceptance_policy, original=original_record["content_sha256"])), category="capability_unverified")
                            summary = candidate
                            verification_reason = "未検証の機種・OS の確認が必要です。元の承認は有効で、計画内容の一致を確認しました。"
                    except (ApprovalError, WebUIError, OperationError) as acceptance_error:
                        verification_reason += " " + str(acceptance_error) if str(acceptance_error) != verification_reason else ""
            from .inspection_maintenance import before_recovery_notice, overlay_limits, overlay_messages
            limits = overlay_limits(self.inventory, db, payload)
            restriction, hold = overlay_messages(limits, payload)
            if restriction:
                can_verify = False
                warning_acceptance = None
            if "apply" in actions and not hold:
                hold = before_recovery_notice(limits, workspace)
            if hold and "apply" in actions:
                actions.remove("apply")
            maintenance_notice = None
            if state in {"plan_ready", "approved", "planned"}:
                maintenance_notice = restriction or hold or None
            elif state == "apply_running" and hold:
                maintenance_notice = "投入対象に計画停止が登録されました。送信を開始した試行の結果を確認してください。"
            value = dict(
                maintenance_notice=maintenance_notice,
                **presentation(db, actor, row, payload, self.jobs,
                               can_rework=bool(policy and state == 'plan_ready' and not cancelled), restricted=bool(restriction)),
                warning_acceptance=warning_acceptance,
                preparation_only=False,
                can_verify=can_verify,
                verification_state="ready" if can_verify else "reapproval_required" if verification_reason else "verified" if approval_valid else "before_verified",
                verification_reason=verification_reason,
                verification_confirmation=canonical_sha256(summary) if can_verify else None,
                id=ident,
                project_id=row["project"],
                scope_id=payload["scope_id"],
                can_apply="apply" in actions,
                available_actions=actions,
                has_after_result=all((workspace.operation_root / path).is_file() for path in (
                    "health/after/snapshot.json", "health/report/health-result.json", "overlay/health-result.json")),
                execution_cli_base=dict(
                    cwd=str(
                        Path(payload["project_root"])
                        / "fabrics"
                        / payload["managed_fabric_id"]
                    ),
                    arguments=[
                        "--operations-root",
                        str(workspace.operations_root),
                        "--change-id",
                        workspace.change_id,
                        "--approval-record",
                        approval["path"],
                    ],
                    health_arguments=[
                        "--operations-root",
                        str(workspace.operations_root),
                        "--change-id",
                        workspace.change_id,
                    ],
                )
                if actions
                else None,
                change_id=workspace.change_id,
                state=state,
                before_fail_ack=payload.get("before_fail_ack"),
                summary=summary,
                confirmation=sha(
                    encoded(
                        dict(
                            summary=summary,
                            policy=policy,
                            **expiry_fields(approval_hours, approval_expires_at),
                            approval_lifetime=expiry["approval_lifetime"],
                        )
                    )
                )
                if summary and policy
                else None,
                policy=policy,
                approval_hours=approval_hours,
                **expiry,
                can_approve=bool(summary and policy and not reason and not restriction),
                blocked_reason=reason,
                approval=approval,
                approval_valid=approval_valid,
                can_reconcile=reconciliation is not None,
                reconciliation_confirmation=reconciliation["confirmation"]
                if reconciliation
                else None,
                cli="cd "
                + shlex.quote(str(workspace.operations_root.parent))
                + " &&\n"
                + shlex.join(
                    [
                        "alred",
                        "overlay-change",
                        "approve",
                        "--change-id",
                        workspace.change_id,
                        "--operations-root",
                        str(workspace.operations_root),
                        *( ["--approval-expires-at", approval_expires_at] if approval_expires_at else ["--approval-hours", str(approval_hours or 168)] ),
                        "--save-on-success" if save_allowed else "--no-save-on-success",
                        "--rollback-policy",
                        "manual",
                    ]
                ),
                targets=[r["hostname"] for r in payload["rows"]],
                before=payload["before_ref"],
                bastion_route=before_route(workspace),
            )
        # Reading large pinned Configs must not hold the accounts database writer.
        # Reauthorize the final response against the current session and job.
        with self.store.transaction("overlay.operation.read.audit") as db:
            reader = self.jobs.access(db, token)
            current, _, _, work = self.resolve(db, reader, ident)
            latest = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
            ).fetchone()
            if (reader["user_id"] != actor["user_id"] or work.operation_root != workspace.operation_root
                    or any(current[k] != row[k] for k in ("revision", "project", "payload", "result"))
                    or (latest[0] if latest else None) != (receipt[0] if receipt else None)
                    or load_operation_metadata(work.operation_root) != metadata):
                fail("確認中に作業が更新されました。作業状態を更新してください。")
            if policy is not None and self.authorized(db, reader, current, payload) != policy:
                fail("確認中に承認方針が更新されました。作業状態を更新してください。")
            self.store.audit(db, reader["user_id"], "overlay.operation.read", "success", ident)
        return value

    def orphan_receipt(self, db, actor, ident, row, payload, result, workspace, policy):
        paths = list(
            (workspace.operation_root / "approval").glob("approval-record*.json")
        )
        if len(paths) != 1:
            fail(
                "承認ファイルを一意に確認できません。Operation の保存状態を確認してください。"
            )
        try:
            raw = read_private(paths[0], maximum=MAX_MANIFEST)
            record = json.loads(raw)
            validate_document(record, kind="ApprovalRecord", allow_unknown_fields=True)
        except (
            OSError,
            json.JSONDecodeError,
            UnicodeError,
            DocumentValidationError,
        ) as exc:
            raise WebUIError(
                "WEBUI_OVERLAY_OPERATION",
                "承認ファイルの形式を確認してください。照合できません。",
                409,
            ) from exc
        if (
            record.get("approval_method") not in {"web_reauthenticated", "preparation_verified"}
            or record.get("approver", {}).get("user_id") != actor["user_id"]
        ):
            fail("この照合は元の Web 承認者本人が行ってください。", 403)
        saved = dict(
            path=str(paths[0]),
            sha256=sha(raw),
            size=len(raw),
            approver=actor["user_id"],
            approval_id=record["approval_id"],
            expires_at=record["expires_at"],
        )
        self.validated_approval(db, ident, row, payload, result, workspace, saved)
        saved["confirmation"] = sha(encoded(dict(reconcile=saved, policy=policy)))
        return saved

    def reconcile(self, token, ident, body, ip):
        from . import overlay_advance
        if overlay_advance.is_preparation(self, token, ident):
            return overlay_advance.reconcile(self, token, ident, body, ip)
        def operation(db, actor):
            row, payload, result, workspace = self.resolve(db, actor, ident)
            policy = self.authorized(db, actor, row, payload)
            if body.confirm_change_id != workspace.change_id:
                fail("確認した Change ID を正確に入力してください。", 422)
            if (
                registered_state(self.inventory, db, row["project"])
                != payload["state"]["current"]
            ):
                fail("台帳が更新されています。再計画してください。")
            require_capacity(
                self.store, path=workspace.operation_root, additional_bytes=4 * 1024**2
            )
            with OperationLock(workspace, "web-approval-reconcile"):
                if (
                    load_operation_metadata(workspace.operation_root)["spec"][
                        "workflow_state"
                    ]
                    != "approved"
                ):
                    fail("承認待ちの照合可能な状態ではありません。")
                saved = self.orphan_receipt(
                    db, actor, ident, row, payload, result, workspace, policy
                )
                if saved["confirmation"] != body.confirmation:
                    fail("承認ファイル・承認設定が変わりました。再確認してください。")
                key = "overlay-approval:" + ident
                old = db.execute(
                    "SELECT value FROM metadata WHERE key=?", (key,)
                ).fetchone()
                if old:
                    if json.loads(old[0]) != saved:
                        fail("別の承認記録が保存されています。再取得してください。")
                    return saved, dict(plan_job=ident, repeated=True)
                db.execute(
                    "INSERT INTO metadata VALUES (?,?)", (key, json.dumps(saved))
                )
                return saved, dict(
                    plan_job=ident,
                    approval_id=saved["approval_id"],
                    sha256=saved["sha256"],
                )

        return self.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "overlay.approval.reconcile",
            operation,
            authorize=lambda db, token, action: self.store._session(db, token),
        )

    def approve(self, token, ident, body, ip, request_id):
        from . import overlay_advance
        if overlay_advance.is_preparation(self, token, ident):
            return overlay_advance.approve(self, token, ident, body, ip, request_id)
        def authorize(db, token, action):
            return self.store._session(db, token)

        def operation(db, actor):
            row, payload, result, workspace = self.resolve(db, actor, ident)
            from .vlan_submission import require_submission
            require_submission(payload)
            policy = self.authorized(db, actor, row, payload)
            from .inspection_maintenance import require_overlay
            require_overlay(self.inventory, db, payload)
            expiry = expiry_selection(self, db, actor, payload, body.approval_hours, body.approval_expires_at)
            if body.confirm_change_id != workspace.change_id:
                fail("確認した Change ID を正確に入力してください。", 422)
            if (
                registered_state(self.inventory, db, row["project"])
                != payload["state"]["current"]
            ):
                fail(
                    "台帳が更新されています。対象・before を再確認して再計画してください。"
                )
            require_capacity(
                self.store, path=workspace.operation_root, additional_bytes=4 * 1024**2
            )
            try:
                with OperationLock(workspace, "web-approve") as lock:
                    self.pinned(ident, payload, result, workspace)
                    summary = self.summary(workspace)
                    confirmation = sha(
                        encoded(
                            dict(
                                summary=summary,
                                policy=policy,
                                **expiry_fields(body.approval_hours, body.approval_expires_at),
                                approval_lifetime=expiry["approval_lifetime"],
                            )
                        )
                    )
                    if body.confirmation != confirmation:
                        fail("計画・承認設定が変更されています。再確認してください。")
                    preflight = preflight_operation_workspace(
                        workspace, device_count=summary["device_count"], for_apply=True
                    )
                    if not preflight.ok:
                        fail(
                            "Operation の容量・権限・前提条件を確認してください。 ["
                            + ",".join(
                                i.code
                                for i in preflight.issues
                                if i.severity == "ERROR"
                            )
                            + "]"
                        )
                    key = "overlay-approval:" + ident
                    old = db.execute(
                        "SELECT value FROM metadata WHERE key=?", (key,)
                    ).fetchone()
                    if old:
                        saved = json.loads(old[0])
                        if (
                            saved["confirmation"] == confirmation
                            and saved["approver"] == actor["user_id"]
                        ):
                            FileSource(
                                Path(saved["path"]), saved["sha256"], saved["size"]
                            ).verify()
                            return saved, dict(plan_job=ident, repeated=True)
                        fail("既に承認が保存されています。実行状態を確認してください。")
                    if any(
                        (workspace.operation_root / "approval").glob(
                            "approval-record*.json"
                        )
                    ):
                        fail(
                            "承認ファイルと Web の記録の照合が必要です。再承認・投入は保留します。"
                        )
                    self.store.audit(
                        db,
                        actor["user_id"],
                        "overlay.approval.prepare",
                        "success",
                        ident,
                    )
                    overlay_advance.pin_reapproved_work(self, db, payload, workspace)
                    output = create_web_approval_record(
                        workspace,
                        summary,
                        lock=lock,
                        confirmed_summary_sha256=canonical_sha256(summary),
                        acknowledge_unverified=body.acknowledge_unverified,
                        approver=dict(
                            user_id=actor["user_id"],
                            username=actor["username"],
                            project_id=row["project"],
                            scope_id=payload["scope_id"],
                            request_id=request_id,
                        ),
                        expires_at=expiry["proposed_expiry"],
                        now=datetime.fromtimestamp(self.store.clock(), timezone.utc),
                    )
                    raw = output.read_bytes()
                    saved = dict(
                        path=str(output),
                        sha256=sha(raw),
                        size=len(raw),
                        confirmation=confirmation,
                        approver=actor["user_id"],
                        approval_id=json.loads(raw)["approval_id"],
                        expires_at=json.loads(raw)["expires_at"],
                    )
                    from .work_policy import effective
                    scopes, _ = self.jobs.iam._graph(db, actor['user_id'])
                    saved['work_policy'] = effective(db, scopes, payload['scope_id'])
                    db.execute(
                        "INSERT INTO metadata VALUES (?,?)", (key, json.dumps(saved))
                    )
                    return saved, dict(
                        plan_job=ident,
                        approval_id=saved["approval_id"],
                        confirmation=confirmation,
                    )
            except (ApprovalError, OperationError) as exc:
                fail(
                    "計画・承認状態を確認して再取得してください。 ["
                    + getattr(exc, "code", "APPROVAL_INVALID")
                    + "]"
                )

        return self.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "overlay.approve",
            operation,
            authorize=authorize,
        )


def registered_state(inventory, db, project):
    _, registered = inventory.registered(db, project)
    state = registered.inspect()
    inventory.require_identity(db, project, state)
    if state["pending"]:
        fail("台帳の公開を完了してから再計画してください。")
    return state["current"]


def before_route(workspace):
    from ..health.execution_context import load_health_execution_context
    context = load_health_execution_context(workspace.operation_root)
    return (((context or {}).get("spec", {}).get("collection") or {}).get("ssh_bastion") or {}).get("route_id")
