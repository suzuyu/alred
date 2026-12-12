"""Bind Config transition evidence to a successful published collection attempt."""

from datetime import datetime
import json
from pathlib import Path

from .desired_state import fail
from .desired_store import DesiredStore
from .desired_work import DesiredWork
from .desired_verification import assess
from .operation import atomic_write_bytes, load_operation_metadata
from .qualification import pinned_running_config_bodies, _normalized_running_config
from .schema import source_sha256, canonical_sha256, validate_document


def _document(root, path):
    """Keep mutable attempt pointers and all pinned input inside the Operation."""
    path = Path(path)
    if not path.is_absolute():
        path = root / path
    if not path.resolve().is_relative_to(root) or any(
        p.is_symlink() for p in (path, *path.parents) if p != root and root in p.parents
    ):
        fail("構成照合の参照先が作業の範囲外です。", "DESIRED_INCOMPLETE")
    try:
        value = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        fail(f"構成照合の固定成果物が未完成です：{path.name}", "DESIRED_INCOMPLETE")
    if not isinstance(value, dict):
        fail("構成照合の固定成果物の形式が不正です。", "DESIRED_INCOMPLETE")
    return value


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        fail("構成照合の取得・実行日時を確認できません。", "DESIRED_INCOMPLETE")
    if parsed.tzinfo is None:
        fail("構成照合の取得・実行日時にタイムゾーンが必要です。", "DESIRED_INCOMPLETE")
    return parsed


def pinned_configuration_contract(workspace, candidate, plan=None):
    """Resolve the contract only through the immutable Operation journal.

    A self-consistent JSON hash alone is not an approval or a trusted input.
    L2/L3-only Operations keep their existing comparison path.
    """
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        return None
    from .approval import calculate_approval_artifact_hashes

    root = workspace.operation_root.resolve()
    plan = plan or _document(root, "plan/execution-plan.json")
    validate_document(plan, kind="ExecutionPlan")
    rollback = _document(root, "plan/rollback-plan.json")
    validate_document(rollback, kind="RollbackPlan")
    context = _document(root, plan["artifacts"]["desired_context"])
    project = Path(context["project_root"]).resolve()
    if not root.is_relative_to(project):
        fail("構成照合契約の Project が一致しません。", "DESIRED_CONFLICT")
    store = DesiredStore(project, context["fabric"])
    work = DesiredWork(store).get(str(root))
    if (
        work is None
        or work["candidate_hash"] != candidate["candidate_hash"]
        or work["artifacts"].get("desired_candidate") != canonical_sha256(candidate)
        or work["candidate"] != context["candidate"]
        or work["artifacts"] != calculate_approval_artifact_hashes(workspace, plan, rollback)
    ):
        fail("構成照合契約と固定計画・作業記録が一致しません。", "DESIRED_CONFLICT")
    path = plan["artifacts"].get("approval_artifacts", {}).get("desired_review")
    if not path:
        fail("承認対象の Config 生成確認がありません。", "DESIRED_INCOMPLETE")
    review = _document(root, path)
    contract = review.get("configuration_contract")
    if review.get("candidate_hash") != candidate["candidate_hash"] or not contract:
        fail("固定候補の構成照合契約がありません。", "DESIRED_INCOMPLETE")
    validate_document(contract, kind="RouteLeakConfigContract")
    if set(contract["devices"]) != set(plan["devices"]):
        fail("構成照合契約と計画の対象機器が一致しません。", "DESIRED_INCOMPLETE")
    return contract


def staged_configuration_contract(origin, staged, candidate, *, lock):
    """Bind a retained After retry to its locked original Operation.

    This is an internal adapter call, not an alternate user-selectable plan.
    A copied candidate or a matching Change ID alone never grants this link.
    """
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        return None
    lock.assert_held()
    root = origin.operation_root.resolve()
    if lock.workspace.operation_root.resolve() != root:
        fail("元の作業の排他が必要です。", "DESIRED_CONFLICT")
    destination = staged.operation_root.resolve()
    latest = _document(root, "health/after-retries/latest.json")
    import re

    identifier = latest.get("attempt_id", "")
    if not re.fullmatch(r"after-[0-9a-f]{24}", identifier):
        fail("After の再収集記録が不正です。", "DESIRED_INCOMPLETE")
    attempt = root / "health/after-retries" / identifier
    record = _document(root, attempt / "result.json")
    if (
        origin.change_id != staged.change_id
        or record != latest
        or record.get("status") != "RUNNING"
        or record.get("source") != str(destination)
        or not destination.is_relative_to(attempt / "operations")
        or record.get("before_sha256")
        != source_sha256(root / "health/before/snapshot.json").removeprefix("sha256:")
    ):
        fail("After の再収集と元の作業の対応が一致しません。", "DESIRED_CONFLICT")
    # _document also rejects symlinks and references outside each workspace.
    for name in (
        "plan/execution-plan.json", "plan/rollback-plan.json",
        "plan/desired_candidate.json", "health/before/snapshot.json",
    ):
        if canonical_sha256(_document(root, name)) != canonical_sha256(
            _document(destination, name)
        ):
            fail("再収集へ引き継いだ固定成果物が変わっています。", "DESIRED_CONFLICT")
    return pinned_configuration_contract(origin, candidate)


def pinned_forwarding_verification(workspace, candidate):
    """Resolve FIB conditions through the same pinned approval/journal fence."""
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        return None
    pinned_configuration_contract(workspace, candidate)
    root = workspace.operation_root.resolve()
    plan = _document(root, "plan/execution-plan.json")
    review = _document(root, plan["artifacts"]["approval_artifacts"]["desired_review"])
    value = review.get("forwarding_verification")
    if value is not None:
        from .desired_route_forwarding import validate
        validate(candidate, value)
    return value


def verify(
    workspace, plan, snapshot_path, *, lock, recovery=False, actor=None, reason=None,
    _pending_after_attempt=None, recheck_rollback=False,
):
    lock.assert_held()
    root = workspace.operation_root.resolve()
    if lock.workspace.operation_root.resolve() != root:
        fail("構成照合には同じ作業の排他が必要です。", "DESIRED_CONFLICT")
    context = _document(root, plan["artifacts"]["desired_context"])
    project = Path(context["project_root"]).resolve()
    if not root.is_relative_to(project):
        fail("Operation と Project の範囲が一致しません。", "DESIRED_CONFLICT")
    store = DesiredStore(project, context["fabric"])
    journal = DesiredWork(store)
    work = journal.get(str(root))
    if recovery and (not actor or not reason):
        fail("回復の実施者と理由が必要です。", "DESIRED_INCOMPLETE")
    from .approval import calculate_approval_artifact_hashes

    rollback_plan = _document(root, "plan/rollback-plan.json")
    if work is None or work["artifacts"] != calculate_approval_artifact_hashes(
        workspace, plan, rollback_plan
    ):
        fail("固定計画と作業記録が一致しません。", "DESIRED_CONFLICT")
    candidate = store.candidate(work["candidate"])
    snapshot_path = Path(snapshot_path)
    if snapshot_path.is_symlink() or not snapshot_path.resolve().is_relative_to(root):
        fail("構成照合の Snapshot は同じ Operation 内に必要です。", "DESIRED_CONFLICT")
    snapshot = _document(root, snapshot_path)
    validate_document(snapshot, kind="HealthSnapshot")
    phase = snapshot.get("phase")
    if (
        phase not in {"after", "rollback"}
        or snapshot["change_id"] != workspace.change_id
    ):
        fail("構成照合の phase・Change ID が一致しません。", "DESIRED_CONFLICT")
    if _pending_after_attempt is not None and (phase != "after" or recovery):
        fail("公開前照合は通常の After 再収集だけで使用できます。", "DESIRED_CONFLICT")
    phase_root = root / "health" / phase
    if phase == "after":
        # After retries use a retained nested Operation, unlike Before/rollback
        # HealthPhaseAttempt. Preserve the established publication contract.
        retry_root = root / "health/after-retries"
        # The retry publisher may validate the completed retained attempt
        # before switching current. This private path still requires the real
        # Operation lock, latest RUNNING record and exact retained workspace.
        pending = _pending_after_attempt is not None
        pointer = (
            _pending_after_attempt
            if pending else _document(root, retry_root / "current.json")
        )
        latest = _document(root, retry_root / "latest.json")
        import re

        if not re.fullmatch(r"after-[0-9a-f]{24}", pointer.get("attempt_id", "")):
            fail("After attempt ID の形式が不正です。", "DESIRED_INCOMPLETE")
        attempt = retry_root / pointer["attempt_id"]
        result = _document(root, attempt / "result.json")
        from .operation import open_operation_workspace

        retained = open_operation_workspace(
            attempt / "operations", workspace.change_id
        ).operation_root
        if (
            result != pointer
            or latest.get("attempt_id") != pointer["attempt_id"]
            or latest.get("status") not in {"RUNNING", "COMPLETED"}
            or (latest.get("status") == "COMPLETED" and latest != result)
            or result.get("status") != "COMPLETED"
            or Path(result.get("source", "")).resolve() != retained.resolve()
            or result.get("before_sha256")
            != source_sha256(plan["artifacts"]["before_snapshot"]).removeprefix(
                "sha256:"
            )
        ):
            fail("最新の正常公開 After attempt が必要です。", "DESIRED_INCOMPLETE")
        if pending:
            # Completion adds output/result fields. Compare the original
            # immutable identity rather than accepting a matching ID alone.
            running = {k: result.get(k) for k in latest}
            running["status"] = "RUNNING"
            if latest.get("status") != "RUNNING" or running != latest:
                fail("公開前の After と実行中記録が一致しません。", "DESIRED_INCOMPLETE")
        outputs = result.get("outputs")
        if not isinstance(outputs, dict):
            fail("After の成果物一覧が未完成です。", "DESIRED_INCOMPLETE")
        digest = outputs.get("health/after/snapshot.json")
        checked_paths = (
            (snapshot_path, retained / "health/after/snapshot.json")
            if pending else
            (snapshot_path, phase_root / "snapshot.json", retained / "health/after/snapshot.json")
        )
        if pending and snapshot_path.resolve() != (retained / "health/after/snapshot.json").resolve():
            fail("公開前照合には保持した Snapshot が必要です。", "DESIRED_INCOMPLETE")
        if not digest or any(
            source_sha256(p).removeprefix("sha256:") != digest
            for p in checked_paths
        ):
            fail(
                "After の公開・保持 Snapshot の hash が一致しません。",
                "DESIRED_INCOMPLETE",
            )
    else:
        pointer = _document(root, phase_root / "current.json")
        validate_document(pointer, kind="HealthPhaseCurrent")
        metadata = load_operation_metadata(root)["spec"]["phases"].get(phase, {})
        if (
            pointer["change_id"] != workspace.change_id
            or pointer["phase"] != phase
            or metadata.get("current_attempt") != pointer["attempt_id"]
            or metadata.get("status") not in {"completed", "completed_with_warnings"}
        ):
            fail("最新の正常公開 attempt が必要です。", "DESIRED_INCOMPLETE")
        attempt = phase_root / "attempts" / pointer["attempt_id"]
        if not attempt.resolve().is_relative_to(phase_root / "attempts"):
            fail("attempt の範囲が一致しません。", "DESIRED_INCOMPLETE")
        result = _document(root, attempt / "result.json")
        validate_document(result, kind="HealthPhaseAttempt")
        if (
            result.get("status") != "COMPLETED"
            or result["change_id"] != workspace.change_id
            or result["attempt_id"] != pointer["attempt_id"]
            or result["phase"] != phase
            or result["profile_sha256"] != pointer["profile_sha256"]
            or snapshot["profile_sha256"] != pointer["profile_sha256"]
            or any(
                source_sha256(path) != pointer["snapshot_sha256"]
                for path in (
                    snapshot_path,
                    attempt / "snapshot.json",
                    phase_root / "snapshot.json",
                )
            )
        ):
            fail(
                "Snapshot と公開 attempt の hash・状態が一致しません。",
                "DESIRED_INCOMPLETE",
            )
    execution_path = (
        root / ("apply" if phase == "after" else "rollback") / "execution.json"
    )
    if execution_path.is_symlink() or any(
        p.is_symlink()
        for p in execution_path.parents
        if p != root and root in p.parents
    ):
        fail("送信記録の参照先を確認してください。", "DESIRED_INCOMPLETE")
    if recovery and not execution_path.exists():
        completed_at = work["updated_at"]
    else:
        execution = _document(root, execution_path)
        validate_document(execution, kind="OverlayConfigExecution")
        if execution["metadata"]["change_id"] != workspace.change_id:
            fail("送信記録の Change ID が一致しません。", "DESIRED_CONFLICT")
        completed_at = execution["metadata"]["completed_at"]
    if _timestamp(snapshot["created_at"]) < _timestamp(completed_at) or _timestamp(
        result.get("started_at")
    ) < _timestamp(completed_at):
        fail("設定操作後に開始した新しい収集が必要です。", "DESIRED_INCOMPLETE")
    targets = sorted(plan["devices"])
    before_path = Path(plan["artifacts"]["before_snapshot"])
    before = _document(root, before_path)
    if snapshot.get("profile_sha256") != before.get("profile_sha256") or set(
        snapshot["hosts"]
    ) != set(before["hosts"]):
        fail(
            "Before と構成照合の profile・観測対象が一致しません。",
            "DESIRED_INCOMPLETE",
        )
    original = pinned_running_config_bodies(before, targets, snapshot_path=before_path)
    actual = pinned_running_config_bodies(
        snapshot, targets, snapshot_path=snapshot_path
    )
    report = assess(
        candidate, original, actual, phase=phase,
        configuration_contract=pinned_configuration_contract(workspace, candidate, plan),
    )
    if phase == "rollback":
        equal = all(
            _normalized_running_config(original[h])
            == _normalized_running_config(actual[h])
            for h in targets
        )
        report["full_rollback_diff"] = "PASS" if equal else "FAIL"
        if not equal:
            report["result"] = "FAIL"
    report.update(
        collected_at=snapshot["created_at"],
        sources={
            h: dict(
                # Snapshot sources accept bare hex; the applied journal uses
                # the canonical, algorithm-qualified digest after validation.
                sha256="sha256:"
                + snapshot["hosts"][h]["sources"]["running_config"][
                    "sha256"
                ].removeprefix("sha256:"),
                attempt=pointer["attempt_id"],
            )
            for h in targets
        },
        snapshot_sha256=source_sha256(snapshot_path),
        operation=str(root),
    )
    report.pop("hash", None)
    report["hash"] = canonical_sha256(report)
    if recovery and report["result"] != "PASS":
        fail(
            "回復には対象全体の構成一致が必要です。再送・予約解除は行っていません。",
            "DESIRED_INCOMPLETE",
        )
    path = attempt / "desired-verification.json"
    if recheck_rollback or work["state"] == "creation_cancelled":
        if (
            phase != "rollback"
            or work["state"] not in {"rollback_verified", "creation_cancelled"}
            or report["full_rollback_diff"] != "PASS"
            or report["result"] != "PASS"
            or work.get("configuration") != report
            or _document(root, path) != report
        ):
            fail("最新の切り戻し原本と作業の構成照合結果が一致しません。", "DESIRED_INCOMPLETE")
        return report
    if path.exists() and json.loads(path.read_text()) != report:
        fail("同じ attempt の照合結果を上書きできません。", "DESIRED_CONFLICT")
    if not path.exists():
        atomic_write_bytes(
            root,
            path,
            (
                json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
            ).encode(),
        )
    if report["result"] == "PASS":
        target_state = "verified" if phase == "after" else "rollback_verified"
        if work["state"] != target_state or work.get("configuration") != report:
            journal.verify_configuration(
                str(root),
                work["token"],
                actor=actor if recovery else work["actor"],
                reason=reason if recovery else "固定 attempt の構成照合",
                verify=lambda _: report,
                recovery=recovery,
            )
    else:
        target_state = (
            "verification_failed"
            if phase == "after"
            else "rollback_verification_failed"
        )
        if work["state"] != target_state or work.get("evidence") != report:
            journal.advance(
                str(root),
                work["token"],
                target_state,
                actor=work["actor"],
                reason="最新の構成照合が不一致または未確認",
                evidence=report,
            )
    return report
