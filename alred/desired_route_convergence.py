"""Route-leak After convergence using retained common collection attempts.

An aggregate is a separate evaluation attempt, never a rewrite of an observed
result or an extra successful observation. The caller holds the Operation lock.
"""

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import secrets
import re
import time

from .approval import calculate_approval_artifact_hashes
from .desired_result import _document, pinned_configuration_contract
from .desired_state import fail
from .health.convergence import Observation, Policy, run
from .health.overlay_evaluator import _result
from .health.profile import load_resolved_profiles
from .health.report import render_overlay_summary
from .operation import (
    atomic_write_bytes,
    atomic_write_json,
    create_operation_workspace,
    load_operation_metadata,
    now_in_timezone,
    transition_workflow,
)
from .schema import canonical_sha256, source_sha256, validate_document


def _summarize(result):
    checks = result["checks"]
    status = _result(checks)
    result["result"] = "VERIFIED" if status in {"PASS", "NOT_APPLICABLE"} else status
    result["counts"] = {
        s.lower(): sum(c["result"] == s for c in checks)
        for s in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE", "PLAN_ERROR")
    }
    result["sections"] = {
        s: _result([c for c in checks if c["section"] == s])
        for s in ("configuration", "operational", "impact")
    }
    validate_document(result, kind="OverlayHealthResult")
    return result


def _sample(result, health, *, accepted=None, lab_proof=None):
    """Only the self-referential convergence placeholder is excluded."""
    from .health.completeness import unresolved_profiles
    sample = deepcopy(result)
    if any(r and r.get("health_sha256") != canonical_sha256(health) for r in (accepted, lab_proof)):
        fail("受入済みの正常性と観測が一致しません。", "DESIRED_CONFLICT")
    counts = {
        s.lower(): sum(c["result"] == s for c in health["checks"])
        for s in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE")
    }
    if (
        not health["checks"]
        or counts != health["counts"]
        or _result(health["checks"]) != health["result"]
        or unresolved_profiles(health)
    ):
        fail(
            "共通正常性の個別判定と集計・観測範囲を確認してください。",
            "DESIRED_INCOMPLETE",
        )
    placeholders = [
        c for c in sample["checks"] if c["check_id"] == "desired_route_leak_convergence"
    ]
    if not placeholders or any(c["result"] != "UNKNOWN" for c in placeholders):
        fail("単一観測の収束待ち項目を確認できません。", "DESIRED_INCOMPLETE")
    sample["checks"] = [
        c for c in sample["checks"] if c["check_id"] != "desired_route_leak_convergence"
    ]
    # Never auto-accept a device FAIL, including laboratory-only failures.
    sample["checks"].append(
        dict(
            check_id="desired_route_leak_common_health",
            section="impact",
            host="fabric",
            resource="common-health",
            result="PASS" if accepted or lab_proof else health["result"],
            message="この観測の共通正常性は明示受入済みです。原判定は保持しています。"
            if accepted else "工程承認に固定した計画停止・NTP の範囲をこの観測の原本で確認しました。"
            if lab_proof else "共通正常性の確認。FAIL の自動受入は行いません。",
            evidence=[dict(health_sha256=canonical_sha256(health), acceptance=accepted, **({"lab_scope": lab_proof} if lab_proof else {}))],
        )
    )
    return _summarize(sample)


def execute(workspace, args, *, lock, collect, clock=time.monotonic, wait=time.sleep, now=None):
    """collect is the existing locked After retry adapter, not a new transport."""
    from .overlay_health_retry import _record, eligible

    lock.assert_held()
    eligible(workspace)
    root = workspace.operation_root.resolve()
    plan = _document(root, "plan/execution-plan.json")
    rollback = _document(root, "plan/rollback-plan.json")
    candidate = _document(root, "plan/desired_candidate.json")
    fixed = pinned_configuration_contract(workspace, candidate, plan)
    before = _document(root, "health/before/snapshot.json")
    profiles = load_resolved_profiles(root / "health/resolved-profiles.yaml")["spec"][
        "resolved"
    ]
    if profiles["effective_sha256"] != before["profile_sha256"]:
        fail("収束条件の profile が Before と一致しません。", "DESIRED_CONFLICT")
    values = profiles["effective"]["spec"].get("convergence")
    if not values:
        fail("固定した収束条件がありません。", "DESIRED_INCOMPLETE")
    policy = Policy(**values)
    artifacts = calculate_approval_artifact_hashes(workspace, plan, rollback)
    condition = canonical_sha256(
        dict(artifacts=artifacts, contract=fixed, policy=values)
    )
    previous = None
    latest_series = root / "health/route-convergence/latest.json"
    if latest_series.exists():
        previous = _document(root, latest_series)
    folder = root / "health/route-convergence" / ("series-" + secrets.token_hex(12))
    folder.mkdir(parents=True, mode=0o700)
    record = dict(
        version=1, status="RUNNING", condition_sha256=condition, observations=[]
    )
    _record(root, folder / "result.json", record)
    _record(root, folder.parent / "latest.json", dict(path=str(folder), **record))

    def checkpoint():
        lock.assert_held()
        check = getattr(args, "_collection_checkpoint", None)
        if check:
            check()
        for item in record["observations"]:
            scoped = item.get("lab_scope")
            if scoped and source_sha256(root / scoped["path"]) != scoped["sha256"]:
                fail("収束観測の工程証跡が変わりました。", "DESIRED_STALE")
            receipt = item.get("acceptance")
            if receipt:
                document = _document(root, receipt["path"])
                if source_sha256(root / receipt["path"]) != receipt["sha256"]:
                    fail("収束待ち中に観測受入の記録が変わりました。", "DESIRED_STALE")
                authorize = getattr(args, "_authorize_route_acceptance", None)
                if authorize:
                    authorize(document)
        if (
            load_resolved_profiles(root / "health/resolved-profiles.yaml")["spec"][
                "resolved"
            ]
            != profiles
        ):
            fail("収束待ち中に固定 profile が変更されました。", "DESIRED_STALE")
        current_plan = _document(root, "plan/execution-plan.json")
        current_rollback = _document(root, "plan/rollback-plan.json")
        if (
            calculate_approval_artifact_hashes(
                workspace, current_plan, current_rollback
            )
            != artifacts
        ):
            fail("収束待ち中に固定成果物が変更されました。", "DESIRED_STALE")

    last = {}

    def retained(identifier, *, historic=None):
        from .desired_route_acceptance import accepted

        current = _document(root, "health/after-retries/current.json")
        latest = _document(root, "health/after-retries/latest.json")
        if not re.fullmatch(r"after-[0-9a-f]{24}", identifier):
            fail("収束対象の After attempt が不正です。", "DESIRED_INCOMPLETE")
        attempt = root / "health/after-retries" / identifier
        result = _document(root, attempt / "result.json")
        if (
            (historic is None and (current != result or latest != result))
            or result.get("status") != "COMPLETED"
            or result.get("derivation")
            or historic is not None and (historic.get("record_sha256") != canonical_sha256(result)
                or historic.get("outputs") != result.get("outputs"))
        ):
            fail("新しい収集 attempt を確認できません。", "DESIRED_INCOMPLETE")
        source = root / result.get("source", "")
        if not source.resolve().is_relative_to(attempt / "operations"):
            fail("収束対象の保持先が作業の範囲外です。", "DESIRED_CONFLICT")
        documents = {}
        for name in (
            "health/after/snapshot.json",
            "health/report/health-result.json",
            "overlay/health-result.json",
        ):
            documents[name] = _document(root, source / name)
            if any(
                source_sha256(p).removeprefix("sha256:")
                != result.get("outputs", {}).get(name)
                for p in ((source / name,) if historic is not None else (root / name, source / name))
            ):
                fail("収束対象の公開結果と保持原本が一致しません。", "DESIRED_CONFLICT")
        snapshot = documents["health/after/snapshot.json"]
        health = documents["health/report/health-result.json"]
        overlay = documents["overlay/health-result.json"]
        from .desired_route_expected_diff import ORIGINAL, verify_original
        verify_original(source, health)
        if ORIGINAL in result.get("outputs", {}):
            for retained_root in ((source,) if historic is not None else (root, source)):
                verify_original(retained_root, health)
                if source_sha256(retained_root / ORIGINAL).removeprefix("sha256:") != result["outputs"][ORIGINAL]:
                    fail("保持した経路比較の原判定が変わりました。", "DESIRED_CONFLICT")
        validate_document(snapshot, kind="HealthSnapshot")
        validate_document(health, kind="HealthResult")
        validate_document(overlay, kind="OverlayHealthResult")
        if (
            snapshot["phase"] != "after"
            or snapshot["change_id"] != workspace.change_id
            or snapshot["profile_sha256"] != before["profile_sha256"]
            or set(snapshot["hosts"]) != set(before["hosts"])
            or health["change_id"] != workspace.change_id
            # health/report is the Before/After comparison; the single-phase
            # After result lives under health/after instead.
            or health["phase"] != "compare"
            or health.get("profile_sha256", before["profile_sha256"])
            != before["profile_sha256"]
            or overlay["change_id"] != workspace.change_id
        ):
            fail("収束対象の世代・範囲・profile が変わっています。", "DESIRED_CONFLICT")
        item = dict(
            attempt_id=identifier,
            record_sha256=canonical_sha256(result),
            outputs=result["outputs"],
        )
        receipt = accepted(workspace, result, snapshot, health, overlay,
            authorize=getattr(args, "_authorize_route_acceptance", None))
        if receipt:
            item["acceptance"] = receipt
        from .lab_rs_completion import observation_proof
        scoped = observation_proof(workspace, plan, snapshot, source / "health/after/snapshot.json", health)
        if scoped:
            item["lab_scope"] = scoped
        record["observations"].append(item)
        _record(root, folder / f"observation-{len(record['observations']):03d}.json", item)
        last.update(record=result, source=source, overlay=overlay)
        return Observation(
            condition,
            "sha256:" + result["outputs"]["health/after/snapshot.json"],
            datetime.fromisoformat(result["started_at"]),
            datetime.fromisoformat(result["completed_at"]),
            _sample(overlay, health, accepted=receipt, lab_proof=scoped),
        )

    def observe(_number):
        checkpoint()
        collect(workspace, args, lock)
        checkpoint()
        return retained(_document(root, "health/after-retries/current.json")["attempt_id"])

    try:
        initial, elapsed = [], 0
        if previous and previous.get("status") == "STOPPED" and previous.get("condition_sha256") == condition:
            current = _document(root, "health/after-retries/current.json")
            latest = _document(root, "health/after-retries/latest.json")
            items = previous.get("observations", [])[-policy.consecutive_passes:]
            ident = current.get("attempt_id", "")
            proof_path = root / "approval/route-observation-acceptances" / (ident + ".json")
            if (re.fullmatch(r"after-[0-9a-f]{24}", ident) and proof_path.is_file() and items
                    and items[-1]["attempt_id"] == ident and latest == current):
                if any(not re.fullmatch(r"after-[0-9a-f]{24}", item.get("attempt_id", "")) for item in items):
                    fail("収束再開の観測 ID が不正です。", "DESIRED_CONFLICT")
                if canonical_sha256(current) != items[-1].get("record_sha256"):
                    fail("収束再開の最新観測が変わりました。", "DESIRED_CONFLICT")
                prior_path = previous.get("path", "")
                if not re.fullmatch(r"series-[0-9a-f]{24}", Path(prior_path).name):
                    fail("収束再開の保持先を確認できません。", "DESIRED_CONFLICT")
                prior = _document(root, root / "health/route-convergence" / Path(prior_path).name / "result.json")
                if {k: v for k, v in previous.items() if k != "path"} != prior:
                    fail("収束再開の保持原本が変わりました。", "DESIRED_CONFLICT")
                first = _document(root, root / "health/after-retries" / items[0]["attempt_id"] / "result.json")
                elapsed = ((now() if now else now_in_timezone(workspace.timezone)) - datetime.fromisoformat(first["started_at"])).total_seconds()
                if 0 <= elapsed < policy.timeout_seconds:
                    initial = [retained(item["attempt_id"], historic=item) for item in items]
                else:
                    elapsed = 0  # Expired observations are not a new successful sample.
        summary = run(
            observe,
            condition_sha256=condition,
            policy=policy,
            clock=clock,
            wait=wait,
            checkpoint=checkpoint,
            initial=initial,
            elapsed_seconds=elapsed,
        )
        record.update(status=summary["status"], summary=summary)
        _record(root, folder / "result.json", record)
        _record(root, folder.parent / "latest.json", dict(path=str(folder), **record))
        if not summary["converged"] and (summary["status"] != "TIMEOUT" or not last):
            return 4
        checkpoint()
        for item in record["observations"]:
            original = _document(root, root / "health/after-retries" / item["attempt_id"] / "result.json")
            if canonical_sha256(original) != item["record_sha256"]:
                fail("収束確認後に観測原本が変わりました。", "DESIRED_STALE")
            for name, digest in item["outputs"].items():
                path = Path(original["source"]) / name
                _document(root, path)
                if source_sha256(path).removeprefix("sha256:") != digest:
                    fail("収束確認後に観測の成果物が変わりました。", "DESIRED_STALE")
        # Immutable evidence is independent of subsequent publication failures.
        _record(root, folder / "summary.json", record)
        _publish_aggregate(workspace, lock, last, record, folder)
        return 0 if summary["converged"] else 4
    except BaseException:
        record["status"] = "FAILED"
        _record(root, folder / "result.json", record)
        _record(root, folder.parent / "latest.json", dict(path=str(folder), **record))
        raise


def _publish_aggregate(workspace, lock, last, convergence, folder):
    from .overlay_health_retry import _copy, _record

    root = workspace.operation_root
    lock.assert_held()
    identifier = "after-" + secrets.token_hex(12)
    attempt = root / "health/after-retries" / identifier
    staged = create_operation_workspace(
        attempt / "operations",
        change_id=workspace.change_id,
        timezone_name=workspace.timezone,
    )
    for name in ("plan", "health/before", "health/after", "health/report"):
        _copy(last["source"] / name, staged.operation_root / name)
    aggregate = deepcopy(last["overlay"])
    converged = convergence["summary"]["converged"]
    proof = dict(
        path=str(folder / "summary.json"), sha256=source_sha256(folder / "summary.json")
    )
    for check in aggregate["checks"]:
        if check["check_id"] == "desired_route_leak_convergence":
            check.update(
                result="PASS" if converged else "FAIL",
                message="固定条件で新しい観測の連続成功を確認しました。"
                if converged
                else "収束期限内に必要な連続成功を確認できませんでした。",
                evidence=[proof],
            )
    aggregate["convergence"] = dict(
        convergence["summary"], observations=convergence["observations"]
    )
    _summarize(aggregate)
    if converged and aggregate["result"] != "VERIFIED":
        fail("収束後の判定に未解決項目があります。", "DESIRED_INCOMPLETE")
    atomic_write_json(
        staged.operation_root,
        staged.operation_root / "overlay/health-result.json",
        aggregate,
        kind="OverlayHealthResult",
    )
    atomic_write_bytes(
        staged.operation_root,
        staged.operation_root / "overlay/overlay-summary.md",
        render_overlay_summary(aggregate).encode(),
    )
    record = dict(
        last["record"],
        attempt_id=identifier,
        status="RUNNING",
        source=str(staged.operation_root),
        derivation=dict(
            kind="route_leak_convergence",
            source_attempt=last["record"]["attempt_id"],
            **proof,
        ),
    )
    _record(root, attempt / "result.json", record)
    _record(root, root / "health/after-retries/latest.json", record)
    names = ("overlay/health-result.json", "overlay/overlay-summary.md")
    pointer_name = "health/after-retries/current.json"
    previous = {name: (root / name).read_bytes() for name in (*names, pointer_name)}
    for name, body in previous.items():
        atomic_write_bytes(root, attempt / "previous" / name, body)
    completed = False
    try:
        state = load_operation_metadata(root)["spec"]["workflow_state"]
        if state != "after_running":
            transition_workflow(
                workspace,
                "after_running",
                lock=lock,
                reason="route_leak_convergence_publication",
            )
        record.update(
            status="COMPLETED",
            overlay_result=aggregate["result"],
            evaluated_at=now_in_timezone(workspace.timezone).isoformat(),
            outputs={
                name: sha256((staged.operation_root / name).read_bytes()).hexdigest()
                for name in (
                    "health/after/snapshot.json",
                    "health/report/health-result.json",
                    "overlay/health-result.json",
                )
            },
        )
        from .desired_route_expected_diff import ORIGINAL
        if ORIGINAL in last["record"].get("outputs", {}):
            record["outputs"][ORIGINAL] = sha256((staged.operation_root / ORIGINAL).read_bytes()).hexdigest()
        _record(root, attempt / "result.json", record)
        completed = True
        for name in names:
            atomic_write_bytes(
                root, root / name, (staged.operation_root / name).read_bytes()
            )
        if converged:
            transition_workflow(
                workspace, "after_completed", lock=lock, reason="route_leak_converged"
            )
        else:
            transition_workflow(
                workspace,
                "health_failed",
                lock=lock,
                reason="route_leak_convergence_timeout",
            )
            transition_workflow(
                workspace,
                "rollback_required",
                lock=lock,
                reason="route_leak_convergence_requires_review",
            )
        _record(root, root / "health/after-retries/latest.json", record)
        # Last publication action. No fallible work follows the current commit.
        _record(root, root / pointer_name, record)
    except BaseException:
        failed = dict(record, status="FAILED")
        # Keep a complete derived result immutable even when publication fails.
        _record(
            root,
            attempt / ("publication-failure.json" if completed else "result.json"),
            failed,
        )
        _record(root, root / "health/after-retries/latest.json", failed)
        state = load_operation_metadata(root)["spec"]["workflow_state"]
        if state == "after_running":
            transition_workflow(
                workspace,
                "health_failed",
                lock=lock,
                reason="route_leak_convergence_publication_failed",
            )
        if state in {"after_running", "after_completed", "health_failed"}:
            transition_workflow(
                workspace,
                "rollback_required",
                lock=lock,
                reason="route_leak_convergence_requires_review",
            )
        for name, body in previous.items():
            atomic_write_bytes(root, root / name, body)
        raise
