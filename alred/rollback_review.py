"""Pinned rollback review and terminal closure; never sends or saves device config."""

import json
from datetime import datetime
from pathlib import Path

from .after_health_review import read
from .operation import (
    OperationStateError,
    atomic_write_bytes,
    load_operation_metadata,
    transition_workflow,
    transition_operation,
)
from .qualification import _expected_running_configs
from .rollback_verification import build_device_verification, rollback_snapshot_is_fresh
from .schema import canonical_sha256, source_sha256, validate_document


def artifact(root, value):
    path = Path(value)
    if not path.is_absolute():
        # Older CLI generations also stored paths starting at --operations-root.
        # Recognize that prefix only when it names this exact live operation.
        for parent in root.parents:
            prefix = root.relative_to(parent)
            if len(prefix.parts) >= 5 and prefix.parts[-5] == "live" and path.is_relative_to(prefix):
                path = path.relative_to(prefix)
                break
        path = root / path
    if not path.resolve().is_relative_to(root.resolve()) or any(
        p.is_symlink() for p in [path, *path.parents]
    ):
        raise OperationStateError("切り戻し証跡の参照先が不正です。")
    return path


def _observation_health_digest(root, sources, proof_path, summary, published):
    from .desired_health import add_safety_checks
    from .desired_result import _document
    from .desired_route_rollback_convergence import with_convergence

    common = _document(root, sources["health"]["path"])
    digest = canonical_sha256(common)
    desired = with_convergence(
        _document(root, sources["overlay"]["path"]), summary, root, proof_path,
        accepted=proof_path.parent.parent == root / "rollback/accepted-evaluations",
    )
    add_safety_checks(common, desired)
    # Publication can add report locations. Preserve any existing references and
    # require all measures, safety checks, totals and identifiers to match.
    artifacts = common.pop("artifacts", {})
    if (not artifacts.items() <= published.get("artifacts", {}).items()
            or common != {k: v for k, v in published.items() if k != "artifacts"}):
        raise OperationStateError("観測原本と切り戻しの正常性レポートが一致しません。")
    return digest


def review(workspace, *, configs=False, authorize_route_acceptance=None, lab_evidence=None):
    root = workspace.operation_root.resolve()
    data = {}
    paths = {}

    def load(key, path, kind=None):
        path = artifact(root, path)
        value = read(root, path)
        if kind:
            validate_document(value, kind=kind)
        data[key], paths[key] = value, path
        return value

    plan = load("plan", "plan/execution-plan.json")
    execution = load("rollback", "rollback/execution.json", "OverlayConfigExecution")
    current = load(
        "current", "rollback/verification-current.json", "RollbackVerificationCurrent"
    )
    phase = load("phase", "health/rollback/current.json", "HealthPhaseCurrent")
    verification = load(
        "verification", current["verification_path"], "ManagedRollbackVerification"
    )
    health = load("health", current["health_report_path"], "HealthResult")
    before = load(
        "before", verification["artifacts"]["before_snapshot"], "HealthSnapshot"
    )
    after = load(
        "restored", verification["artifacts"]["rollback_snapshot"], "HealthSnapshot"
    )
    canonical = load(
        "canonical", "rollback/verification.json", "ManagedRollbackVerification"
    )
    if (
        current["change_id"] != workspace.change_id
        or phase["change_id"] != workspace.change_id
        or verification["metadata"]["change_id"] != workspace.change_id
        or health["change_id"] != workspace.change_id
        or execution["metadata"]["change_id"] != workspace.change_id
        or current["attempt_id"] != phase["attempt_id"]
        or canonical != verification
        or current["result"] != verification["status"]["result"]
        or before["phase"] != "before"
        or after["phase"] != "rollback"
        or health["phase"] != "rollback"
        or verification["status"]["health_result"] != health["result"]
        or artifact(root, phase["snapshot_path"]) != paths["restored"]
        or phase["snapshot_sha256"] != source_sha256(paths["restored"])
        or artifact(root, verification["artifacts"]["health_result"]) != paths["health"]
        or artifact(root, plan["artifacts"]["before_snapshot"]) != paths["before"]
    ):
        raise OperationStateError(
            "Before・切り戻し・検証の世代または hash が一致しません。再検証してください。"
        )
    blocking = []
    spec = load_operation_metadata(root)["spec"]
    state = spec["workflow_state"]
    if state not in {
        "rolled_back_and_verified",
        "rollback_health_failed",
        "completed",
        "rollback_closed",
    }:
        blocking.append("切り戻し後の検証が完了していません。")
    for p in (root / "health/rollback/attempts").glob("*/result.json"):
        attempt = read(root, p)
        if attempt["attempt_id"] != current["attempt_id"] and (
            not attempt.get("started_at")
            or datetime.fromisoformat(attempt["started_at"])
            >= datetime.fromisoformat(after["created_at"])
        ):
            blocking.append(
                "新しい切り戻し確認が未公開です。最新の再収集・検証を完了してください。"
            )
    if any(
        p.get("status") in {"running", "waiting_for_user", "unknown"}
        for p in spec.get("phases", {}).values()
    ):
        blocking.append("実行中または結果不明の工程があります。")
    targets = sorted(h for h, d in plan["devices"].items() if d["status"] == "PLANNED")
    if not targets:
        raise OperationStateError("設定対象を確認できません。")
    before_configs = _expected_running_configs(
        before, targets, snapshot_path=paths["before"]
    )
    restored_configs = _expected_running_configs(
        after, targets, snapshot_path=paths["restored"]
    )
    devices = {}
    for host in targets:
        devices[host] = build_device_verification(
            before_configs[host],
            restored_configs[host],
            before["hosts"][host]
            .get("profiles", {})
            .get("nxos-overlay", {})
            .get("config"),
            after["hosts"][host]
            .get("profiles", {})
            .get("nxos-overlay", {})
            .get("config"),
        )
    status = verification["status"]
    if (
        not status["snapshot_fresh"]
        or not rollback_snapshot_is_fresh(after, execution)
        or not status["raw_config_equal"]
        or not status["semantic_config_equal"]
        or set(verification["devices"]) != set(targets)
        or any(
            not d["raw_config_equal"] or not d["semantic_config_equal"]
            for d in devices.values()
        )
    ):
        blocking.append("全設定対象の Before との Config 復元一致を確認できません。")
    if execution["status"]["result"] not in {
        "ROLLED_BACK_PENDING_HEALTH",
        "ROLLED_BACK_AND_VERIFIED",
    } or any(
        execution["status"]["devices"].get(h, {}).get("status") not in {"SUCCESS", "NO_CHANGE"}
        for h in targets
    ):
        blocking.append("切り戻し送信の成功または Before 一致による送信不要を全台で確認できません。")
    saved = False
    for key, relative in [
        ("apply_save", "apply/save-execution.json"),
        ("rollback_save", "rollback/save-execution.json"),
    ]:
        if (root / relative).exists():
            save = load(key, relative, "OverlaySaveExecution")
            if key == "rollback_save":
                saved = (
                    save["metadata"]["change_id"] == workspace.change_id
                    and all(
                        save["status"]["devices"].get(h, {}).get("status") == "SUCCESS"
                        for h in targets
                    )
                    and save["status"]["result"] == "ROLLED_BACK_AND_SAVED"
                )
                if not saved:
                    blocking.append(
                        "切り戻し Config の保存が失敗または不明です。状態確認が必要です。"
                    )
    unresolved = health["result"] != "PASS" or any(
        c["result"] in {"FAIL", "UNKNOWN", "WARN"} for c in health["checks"]
    )
    scoped_evidence = None
    scoped_health_hash = None
    if plan.get("artifacts", {}).get("desired_candidate"):
        candidate = load("desired_candidate", plan["artifacts"]["desired_candidate"])
        if any(change["kind"] == "route_leaks" for change in candidate["changes"]):
            required = {"desired_configuration", "desired_route_leak_convergence", "desired_route_leak_forwarding"}
            safety = [c for c in health["checks"] if c["check_id"].startswith("desired_")]
            proof_path = paths["verification"].parent / "route-convergence.json"
            ready = False
            if proof_path.exists():
                proof = load("route_convergence", proof_path)
                ready = (
                    proof.get("hash") == canonical_sha256({k: v for k, v in proof.items() if k != "hash"})
                    and proof.get("summary", {}).get("converged") is True
                    and bool(proof.get("observations"))
                    and proof["observations"][-1]["attempt_id"] == current["attempt_id"]
                    and proof["observations"][-1]["files"]["snapshot"]["sha256"] == phase["snapshot_sha256"]
                )
                if ready:
                    from .desired_route_rollback_acceptance import accepted, conditions
                    fixed, _ = conditions(workspace)
                    from .lab_route_restoration import APPROVAL as restoration_window
                    if (root / restoration_window).exists():
                        load("rollback_restoration_window", restoration_window)
                        from .lab_restoration_clock import RECORD as clock_observations
                        if (root / clock_observations).exists():
                            load("rollback_clock_observations", clock_observations)
                        from .lab_restoration_metrics import RECORD as metric_policy
                        if (root / metric_policy).exists():
                            load("rollback_virtual_metrics", metric_policy)
                    receipts = []
                    for observation in proof["observations"]:
                        receipt = accepted(workspace, observation, fixed, authorize=authorize_route_acceptance)
                        if receipt:
                            receipts.append(receipt)
                            load("route_acceptance_" + str(len(receipts)), receipt["path"])
                    ready = fixed == proof["condition_sha256"] and receipts == proof.get("acceptances", [])
                    pin_path = plan["artifacts"].get("approval_artifacts", {}).get("ds05a_rs_before")
                    if pin_path and read(root, artifact(root, pin_path))["scope"].get("convergence_review") == "each_observation":
                        load("ds05a_before", pin_path)
                        from .lab_rs_completion import observation_proof
                        from .desired_result import _document
                        lab_receipts = proof.get("lab_observations", [])
                        if len(lab_receipts) != len(proof["observations"]):
                            ready = False
                        for index, (row, retained) in enumerate(zip(proof["observations"], lab_receipts)):
                            files = row["files"]
                            scoped = observation_proof(workspace, plan, _document(root, files["snapshot"]["path"]),
                                root / files["snapshot"]["path"], _document(root, files["health"]["path"]), retained=retained)
                            if scoped:
                                load("route_lab_observation_" + str(index), scoped["path"])
                            else:
                                ready = False
                        if ready and lab_receipts:
                            from .lab_route_closure import web_trial
                            if web_trial(root.resolve(), plan):
                                scoped_evidence = lab_receipts[-1]["path"]
                                sources = proof["observations"][-1]["files"]
                                scoped_health_hash = _observation_health_digest(
                                    root, sources, proof_path, proof["summary"], health
                                )
            if (not ready or not required.issubset({c["check_id"] for c in safety})
                    or any(c["result"] not in {"PASS", "NOT_APPLICABLE"} for c in safety)):
                blocking.append("ルートリークの構成・経路・転送・収束確認が未完了です。正常性の受入だけでは終了できません。")
    closure = (
        read(root, "rollback/closure.json")
        if (root / "rollback/closure.json").exists()
        else None
    )
    if closure:
        lab_evidence = closure.get("artifact_paths", {}).get("ds05a_planned_rs")
    elif lab_evidence is None:
        lab_evidence = scoped_evidence
    from .lab_acceptance_policy import review_restoration
    review_restoration(workspace, load, data, blocking=blocking, unresolved=unresolved, saved=saved,
                       lab_evidence=lab_evidence, scoped_evidence=scoped_evidence, scoped_health_hash=scoped_health_hash)
    hashes = {k: source_sha256(p) for k, p in paths.items()}
    confirmation = canonical_sha256(dict(change_id=workspace.change_id, artifacts=hashes))
    if closure and (
        closure.get("confirmation") != confirmation
        or closure.get("change_id") != workspace.change_id
        or closure.get("artifacts") != hashes
        or closure.get("kind") != "RollbackClosure"
        or not closure.get("actor")
        or not closure.get("reason")
        or closure.get("saved") != saved
        or closure.get("unresolved") != unresolved
    ):
        raise OperationStateError("終了記録と切り戻し証跡が一致しません。")
    value = dict(
        change_id=workspace.change_id,
        state=state,
        confirmation=confirmation,
        artifacts=hashes,
        artifact_paths={k: str(p.relative_to(root)) for k, p in paths.items()},
        health=health,
        devices=devices,
        blocking=blocking,
        saved=saved,
        apply_saved="apply_save" in data,
        unresolved=unresolved,
        closure=closure,
        can_close=not blocking,
        attempt_id=current["attempt_id"],
        before_at=before["created_at"],
        restored_at=after["created_at"],
    )
    if configs:
        value["configs"] = [
            dict(
                host=h,
                changed=before_configs[h] != restored_configs[h],
                before=before_configs[h],
                after=restored_configs[h],
            )
            for h in targets
        ]
        value["log_sources"] = [
            dict(
                host=h,
                command=command,
                before=command in before["hosts"].get(h, {}).get("sources", {}),
                restored=command in after["hosts"].get(h, {}).get("sources", {}),
            )
            for h in sorted(set(before["hosts"]) | set(after["hosts"]))
            for command in sorted(
                set(before["hosts"].get(h, {}).get("sources", {}))
                | set(after["hosts"].get(h, {}).get("sources", {}))
            )
        ]
    return value


def close(workspace, *, confirmation, actor, reason, acknowledged, now, lock, authorize_route_acceptance=None, lab_evidence=None):
    lock.assert_held()
    value = review(workspace, authorize_route_acceptance=authorize_route_acceptance, lab_evidence=lab_evidence)
    if not value["can_close"] or confirmation != value["confirmation"]:
        raise OperationStateError(
            "終了条件を満たさないか、確認後に結果が変わりました。再確認してください。"
        )
    from .lab_rs_completion import require_closure_evidence
    require_closure_evidence(workspace.operation_root, value["artifact_paths"].get("ds07_src_restored")
                             or value["artifact_paths"].get("ds05a_planned_rs"))
    if not acknowledged or not actor or not reason.strip() or len(reason) > 500:
        raise OperationStateError(
            "結果・保存有無の確認、実施者、1～500 文字の理由が必要です。"
        )
    record = value["closure"] or dict(
        schema_version=1,
        kind="RollbackClosure",
        change_id=workspace.change_id,
        confirmation=confirmation,
        artifacts=value["artifacts"],
        artifact_paths=value["artifact_paths"],
        actor=actor,
        reason=reason.strip(),
        closed_at=now.isoformat(),
        saved=value["saved"],
        unresolved=value["unresolved"],
        health_result=value["health"]["result"],
    )
    if value["closure"] and record["actor"] != actor:
        raise OperationStateError(
            "元の終了確認者が再認証して終了を再試行してください。"
        )
    validate_document(record, kind="RollbackClosure")
    if not value["closure"]:
        atomic_write_bytes(
            workspace.operation_root,
            workspace.operation_root / "rollback/closure.json",
            json.dumps(record, ensure_ascii=False, sort_keys=True).encode(),
        )
    if value["state"] != "rollback_closed":
        transition_workflow(
            workspace,
            "rollback_closed",
            lock=lock,
            now=now,
            reason="rollback_explicit_closure",
        )
    if (
        load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"]
        == "running"
    ):
        transition_operation(
            workspace,
            "completed_with_warnings" if record["unresolved"] else "completed",
            lock=lock,
            now=now,
            reason="rollback_explicit_closure",
        )
    return record


def validate_closure(root):
    root = Path(root).resolve()
    record = read(root, "rollback/closure.json")
    metadata = load_operation_metadata(root)
    validate_document(record, kind="RollbackClosure")
    if (
        record.get("kind") != "RollbackClosure"
        or record.get("schema_version") != 1
        or record.get("change_id") != metadata["metadata"]["change_id"]
        or not record.get("actor")
        or not record.get("reason")
        or not record.get("artifact_paths")
        or set(record["artifact_paths"]) != set(record["artifacts"])
        or canonical_sha256(
            dict(change_id=record["change_id"], artifacts=record["artifacts"])
        )
        != record.get("confirmation")
        or any(
            source_sha256(artifact(root, relative)) != record["artifacts"][key]
            for key, relative in record["artifact_paths"].items()
        )
    ):
        raise OperationStateError(
            "終了証跡と固定成果物が一致しません。排他は保持します。"
        )
    return record
