"""Pinned After review and explicit common-health FAIL acceptance, without Web dependencies."""

import json

from .operation import OperationStateError, atomic_write_bytes, load_operation_metadata
from .schema import canonical_sha256, validate_document, source_sha256
from .qualification import _expected_running_configs


FILES = {
    "plan": "plan/execution-plan.json",
    "apply": "apply/execution.json",
    "before": "health/before/snapshot.json",
    "after": "health/after/snapshot.json",
    "health": "health/report/health-result.json",
    "overlay": "overlay/health-result.json",
    "vni": "health/report/vni-map-diff.json",
}
ACCEPTABLE_CHECKS = {
    "cpu_utilization",
    "memory_utilization",
    "environment_health",
    "clock_health",
    "ntp_health",
    "interface_health",
    "interface_error_health",
    "interface_utilization",
    "port_channel_health",
    "logging_health",
    "ospf_neighbor_health",
    "bgp_ipv4_health",
    "bgp_dynamic_neighbor_health",
}


def read(root, relative):
    path = root / relative
    if (
        any(p.is_symlink() for p in [path, *path.parents])
        or not path.is_file()
        or path.stat().st_size > 64 * 1024**2
    ):
        raise OperationStateError(
            "確認に必要な証跡がありません。After を再収集してください。"
        )
    try:
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("artifact must be an object")
        return value
    except (ValueError, UnicodeError) as exc:
        raise OperationStateError("確認用証跡の形式が不正です。") from exc


def review(workspace, *, configs=False, enforce_state=True, lab_proof=None, _pending_attempt=None):
    root = workspace.operation_root
    data = {key: read(root, path) for key, path in FILES.items()}
    for key, kind in [
        ("health", "HealthResult"),
        ("overlay", "OverlayHealthResult"),
        ("apply", "OverlayConfigExecution"),
        ("vni", "OverlayVniMapDiff"),
        ("before", "HealthSnapshot"),
        ("after", "HealthSnapshot"),
    ]:
        validate_document(data[key], kind=kind)
    from .desired_route_expected_diff import verify_original
    verify_original(root, data["health"])
    if any(
        data[k].get("change_id") != workspace.change_id for k in ("health", "overlay")
    ):
        raise OperationStateError("判定と Change ID が一致しません。")
    if (
        data["before"].get("phase") != "before"
        or data["after"].get("phase") != "after"
        or data["vni"]["metadata"]["change_id"] != workspace.change_id
    ):
        raise OperationStateError(
            "Before／After の世代または VNI 差分の Change ID が一致しません。"
        )
    hashes = {k: canonical_sha256(v) for k, v in data.items()}
    current = root / "health/after-retries/current.json"
    published = read(root, "health/after-retries/current.json") if current.exists() else {}
    if _pending_attempt is not None:
        latest = read(root, "health/after-retries/latest.json")
        if (enforce_state or lab_proof is None or latest.get("status") != "RUNNING"
                or _pending_attempt.get("status") != "COMPLETED"
                or any(latest.get(k) != _pending_attempt[k]
                       for k in ("attempt_id", "source", "before_sha256", "started_at"))
                or load_operation_metadata(root)["spec"]["workflow_state"] != "after_running"):
            raise OperationStateError("公開予定の After の収集世代を照合できません。")
        published = _pending_attempt
    hashes["after_attempt"] = canonical_sha256(published) if published else None
    health, overlay = data["health"], data["overlay"]
    checks = health["checks"]
    covered = set()
    measured_decreases = set()
    src_after = False
    if lab_proof is not None:
        from .lab_rs_completion import validate_closure_proof
        from .lab_src_foundation import ARTIFACT, RULES
        covered = validate_closure_proof(workspace, lab_proof, health, data["before"], data["after"],
                                         **({"pending_attempt": _pending_attempt} if _pending_attempt is not None else {}))
        src_after = lab_proof.get("rule") in RULES
        measured_decreases = {
            (finding["host"], "network-baseline-nxos", "interface_error_health")
            for finding in lab_proof.get("interface_counter_findings", ())
            if finding.get("work") == workspace.change_id and finding.get("result") == "UNKNOWN"
        } & covered
        hashes[ARTIFACT if src_after else "ds05a_planned_rs"] = canonical_sha256(lab_proof)
    blocking = []
    if health["result"] not in {"PASS", "WARN", "FAIL"} or (
        health["result"] == "FAIL" and not any(c["result"] == "FAIL" for c in checks)
    ):
        blocking.append(
            "機器正常性の判定または FAIL の根拠が不完全です。再収集してください。"
        )
    if published:
        if published.get("status") != "COMPLETED" or any(
            source_sha256(root / path).removeprefix("sha256:")
            != published.get("outputs", {}).get(path)
            for path in (
                "health/after/snapshot.json",
                "health/report/health-result.json",
                "overlay/health-result.json",
            )
        ):
            blocking.append(
                "公開済み After の hash と現在の成果物が一致しません。再収集してください。"
            )
    if any(
        c["result"] == "FAIL" and c.get("check_id") not in ACCEPTABLE_CHECKS
        and (c["host"], c["profile"], c["check_id"]) not in covered
        for c in checks
    ):
        blocking.append(
            "機器状態の受入対象外の FAIL があります。設定・識別・収集・Overlay の問題を解消してください。"
        )
    latest_path = root / "health/after-retries/latest.json"
    if latest_path.exists():
        latest = _pending_attempt if _pending_attempt is not None else read(root, "health/after-retries/latest.json")
        if latest.get("attempt_id") != published.get("attempt_id"):
            blocking.append(
                "最新の After 再収集が未完了です。以前の成功結果は受入できません。"
            )
        hashes["latest_attempt"] = canonical_sha256(latest)
    else:
        # Legacy retries have no latest pointer: an unpublished newer attempt
        # must never inherit acceptance of the prior public generation.
        published = (
            read(root, "health/after-retries/current.json") if current.exists() else {}
        )
        for attempt in (root / "health/after-retries").glob("after-*/result.json"):
            candidate = read(root, attempt.relative_to(root))
            if candidate.get("attempt_id") != published.get(
                "attempt_id"
            ) and candidate.get("started_at", "") >= published.get("started_at", ""):
                blocking.append(
                    "未公開の After 再収集があります。正常性確認を完了してください。"
                )
                break
    confirmation = canonical_sha256(
        dict(change_id=workspace.change_id, artifacts=hashes)
    )
    from .health.completeness import unresolved_profiles
    incomplete = [c for c in checks if c["result"] == "UNKNOWN" or c.get("classification") == "collection_error"]
    from .lab_acceptance_policy import measured_interface
    unresolved = [c for c in incomplete if not (
        c["result"] == "UNKNOWN" and (
            (c.get("profile"), c.get("check_id")) == ("nxos-route-leak", "route_leak_route_diff")
            or (c["host"], c.get("profile"), c.get("check_id")) in measured_decreases
            or src_after and measured_interface(c)
        )
        and (c["host"], c["profile"], c["check_id"]) in covered
    )]
    if (unresolved_profiles(health) or unresolved
            or health["counts"].get("unknown", 0) != sum(c["result"] == "UNKNOWN" for c in checks)):
        blocking.append(
            "収集・解析不完全または UNKNOWN があります。根拠を確認し、観測範囲不足なら必要な対象を含めて Before から、取得失敗なら After を再収集してください。対象："
            + " / ".join(f"{c.get('host', '不明')}: {c.get('check_id', '不明')}" for c in unresolved)[:1000]
        )
    continuation_only = False
    if any(c.get("check_id") == "desired_route_leak_convergence" and c["result"] == "UNKNOWN" for c in overlay["checks"]):
        from .desired_route_acceptance import eligible as route_eligible
        continuation_only = route_eligible(workspace, overlay, health)
    if not continuation_only and (
        overlay["result"] not in {"VERIFIED", "OBSERVED_HEALTHY"}
        or any(
            v not in {"PASS", "WARN", "NOT_APPLICABLE"}
            for v in overlay["sections"].values()
        )
        or overlay["counts"].get("unknown")
        or overlay["counts"].get("fail")
        or overlay["counts"].get("plan_error")
        or any(
            c["result"] in {"FAIL", "UNKNOWN", "PLAN_ERROR"} for c in overlay["checks"]
        )
        or overlay.get("conflicts")
    ):
        blocking.append(
            "Overlay の設定・稼働・影響確認が合格していません。設定不一致・競合・不明は受入できません。"
        )
    if (
        data["vni"].get("summary", {}).get("conflict")
        or data["vni"].get("summary", {}).get("unknown")
        or any(
            c["status"] in {"CONFLICT", "UNKNOWN", "UNEXPECTED"}
            for c in data["vni"]["changes"]
        )
    ):
        blocking.append("VNI 差分に競合または不明があります。")
    if data["apply"]["status"]["result"] != "APPLIED_PENDING_HEALTH":
        blocking.append("設定投入成功・保存前の状態を確認できません。")
    state = load_operation_metadata(root)["spec"]["workflow_state"]
    if enforce_state and (
        state not in {"after_completed", "rollback_required"}
        or any(
            (root / p).exists()
            for p in ["apply/save-execution.json", "rollback/execution.json"]
        )
    ):
        blocking.append(
            "実行中、保存・復旧開始後、または今回の After を受入できない状態です。"
        )
    accepted = acceptance(workspace, confirmation)
    historical_acceptance = None
    save_path = root / "apply/save-execution.json"
    if save_path.exists():
        saved = read(root, "apply/save-execution.json")
        validate_document(saved, kind="OverlaySaveExecution")
        relative = saved["spec"].get("after_health_acceptance_path")
        if relative:
            import re

            if not re.fullmatch(
                r"approval/after-health-acceptances/[0-9a-f]{64}\.json", relative
            ):
                raise OperationStateError("保存結果の受入証跡 path が不正です。")
            historical_acceptance = read(root, relative)
            if source_sha256(root / relative) != saved["spec"].get(
                "after_health_acceptance_sha256"
            ):
                raise OperationStateError("保存結果の受入証跡 hash が一致しません。")
    eligible = (
        not blocking
        and health["result"] in {"WARN", "FAIL"}
        and any(c["result"] in {"WARN", "FAIL"} for c in checks)
    )
    result = dict(
        change_id=workspace.change_id,
        confirmation=confirmation,
        artifacts=hashes,
        health=dict(result=health["result"], counts=health["counts"], checks=checks),
        overlay=dict(
            result=overlay["result"],
            sections=overlay["sections"],
            checks=overlay["checks"],
        ),
        vni=data["vni"],
        blocking=blocking,
        eligible=eligible,
        accepted=accepted,
        historical_acceptance=historical_acceptance,
        closed=state in {"completed", "save_failed"},
        all_pass=health["result"] == "PASS" and not blocking and not continuation_only,
        continuation_only=continuation_only,
    )
    if configs:
        devices = sorted(data["plan"]["devices"])
        before = _expected_running_configs(
            data["before"], devices, snapshot_path=root / FILES["before"]
        )
        after = _expected_running_configs(
            data["after"], devices, snapshot_path=root / FILES["after"]
        )
        result["configs"] = [
            dict(
                host=h, changed=before[h] != after[h], before=before[h], after=after[h]
            )
            for h in devices
        ]
    return result


def acceptance(workspace, confirmation):
    path = (
        "approval/after-health-acceptances/"
        + confirmation.removeprefix("sha256:")
        + ".json"
    )
    if not (workspace.operation_root / path).exists():
        return None
    value = read(workspace.operation_root, path)
    if (
        value.get("confirmation") != confirmation
        or value.get("change_id") != workspace.change_id
        or value.get("kind") != "AfterHealthAcceptance"
        or not value.get("actor")
        or not value.get("reason")
        or value.get("schema_version") != 1
        or canonical_sha256(
            dict(change_id=workspace.change_id, artifacts=value.get("artifacts"))
        )
        != confirmation
    ):
        raise OperationStateError("After 受入証跡を確認できません。")
    return value


def require_acceptance(workspace, *, enforce_state=True):
    value = review(workspace, enforce_state=enforce_state)
    if not value["eligible"] or not value["accepted"] or value.get("continuation_only"):
        raise OperationStateError(
            "機器状態 FAIL の確認・理由・再認証による受入が必要です。UNKNOWN・設定不一致は受入できません。"
        )
    return value["accepted"]


def accept(workspace, *, confirmation, actor, reason, now, lock):
    lock.assert_held()
    if not actor or not reason.strip() or len(reason) > 500:
        raise OperationStateError("受入者と 1～500 文字の理由が必要です。")
    from .lab_src_foundation import requires_stage_assessment
    if requires_stage_assessment(workspace):
        raise OperationStateError("この工程では承認済みの After 照合結果を使用してください。")
    value = review(workspace, configs=True)
    if value["confirmation"] != confirmation or not value["eligible"]:
        raise OperationStateError(
            "確認後に結果が変わったか、受入できない判定があります。再確認してください。"
        )
    record = value["accepted"] or dict(
        schema_version=1,
        kind="AfterHealthAcceptance",
        change_id=workspace.change_id,
        confirmation=confirmation,
        artifacts=value["artifacts"],
        actor=actor,
        reason=reason.strip(),
        accepted_at=now.isoformat(),
    )
    if value.get("continuation_only"):
        record = dict(record, purpose="route_observation")
    if not value["accepted"]:
        atomic_write_bytes(
            workspace.operation_root,
            workspace.operation_root
            / "approval/after-health-acceptances"
            / (confirmation.removeprefix("sha256:") + ".json"),
            json.dumps(record, ensure_ascii=False, sort_keys=True).encode(),
        )
    if value.get("continuation_only"):
        from .desired_route_acceptance import bind
        bind(workspace, record)
    return record
