"""Bind rollback convergence to immutable health/verification attempts."""

from copy import copy, deepcopy
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import secrets
import time
from pathlib import Path

from .approval import calculate_approval_artifact_hashes
from .desired_result import _document
from .desired_route_convergence import _sample, _summarize
from .desired_state import fail
from .health.convergence import Observation, replay
from .lab_route_restoration import window
from .operation import atomic_write_bytes
from .schema import canonical_sha256, source_sha256, validate_document

_series_deadline = ContextVar("route_rollback_deadline", default=None)
_acceptance_authorizer = ContextVar("route_rollback_acceptance_authorizer", default=None)


def collect_until_stable(
    workspace, args, collect, *, clock=time.monotonic, wait=time.sleep,
    now=lambda: datetime.now(timezone.utc),
):
    """Repeat the existing rollback collector; never resend rollback Config."""
    from .health.profile import load_resolved_profiles

    root = workspace.operation_root.resolve()
    profiles = load_resolved_profiles(root / "health/resolved-profiles.yaml")["spec"][
        "resolved"
    ]
    def conditions():
        base = canonical_sha256(
            dict(
                artifacts=calculate_approval_artifact_hashes(
                    workspace,
                    _document(root, "plan/execution-plan.json"),
                    _document(root, "plan/rollback-plan.json"),
                ),
                profiles=load_resolved_profiles(root / "health/resolved-profiles.yaml")[
                    "spec"
                ]["resolved"],
                rollback_execution=_document(root, "rollback/execution.json"),
            )
        )

        return window(workspace, base, profiles)

    fixed, policy = conditions()
    check = getattr(args, "_collection_checkpoint", None)
    if check:
        check()
    from .desired_route_rollback_acceptance import resume
    resumed = resume(workspace, now=now(), authorize=getattr(args, "_authorize_route_acceptance", None))
    if resumed is not None:
        return resumed
    folder = root / "health/rollback-convergence" / ("series-" + secrets.token_hex(12))
    record = dict(version=1, status="RUNNING", condition_sha256=fixed, observations=[])

    def persist():
        atomic_write_bytes(
            root, folder / "result.json", json.dumps(record, sort_keys=True).encode()
        )

    def checkpoint():
        check = getattr(args, "_collection_checkpoint", None)
        if check:
            check()
        if conditions() != (fixed, policy):
            fail("切り戻し収束中に固定条件が変わりました。", "DESIRED_STALE")

    def wait_until(wake):
        while clock() < wake:
            checkpoint()
            remaining = wake - clock()
            if remaining > 0:
                wait(min(1.0, remaining))

    deadline = clock() + policy.timeout_seconds
    initial_delay = 0
    seen = set()
    if (root / "health/rollback/current.json").exists():
        seen.add(_document(root, "health/rollback/current.json")["attempt_id"])
        from .desired_route_rollback_acceptance import review
        retained = review(workspace, now=now())
        if retained and retained["accepted"] and not retained["expired"]:
            first = _time(retained["proof"]["observations"][0]["started_at"])
            last = _time(retained["observation"]["completed_at"])
            deadline -= (now() - first).total_seconds()
            initial_delay = max(0, policy.interval_seconds - (now() - last).total_seconds())
    persist()
    try:
        wake = min(clock() + initial_delay, deadline)
        wait_until(wake)
        for _ in range(100):
            checkpoint()
            if clock() >= deadline:
                record["status"] = "TIMEOUT"
                persist()
                return 4
            token = _series_deadline.set((clock, deadline))
            authorizer = _acceptance_authorizer.set(getattr(args, "_authorize_route_acceptance", None))
            try:
                result = collect(copy(args))
            finally:
                _series_deadline.reset(token)
                _acceptance_authorizer.reset(authorizer)
            checkpoint()
            current = _document(root, "health/rollback/current.json")
            validate_document(current, kind="HealthPhaseCurrent")
            identifier = current["attempt_id"]
            if identifier in seen:
                fail("同じ切り戻し観測は再利用できません。", "DESIRED_CONFLICT")
            seen.add(identifier)
            path = (
                root
                / "rollback/verification-attempts"
                / identifier
                / "route-convergence.json"
            )
            proof = _document(root, path)
            if (
                proof.get("condition_sha256") != fixed
                or proof.get("hash")
                != canonical_sha256({k: v for k, v in proof.items() if k != "hash"})
                or proof["observations"][-1]["attempt_id"] != identifier
                or proof["observations"][-1]["files"]["snapshot"]["sha256"]
                != current["snapshot_sha256"]
            ):
                fail("切り戻し収束の最新の観測根拠が一致しません。", "DESIRED_CONFLICT")
            record["observations"].append(
                dict(
                    attempt_id=identifier,
                    path=str(path.relative_to(root)),
                    sha256=source_sha256(path),
                )
            )
            status = proof["summary"]["status"]
            if status != "PENDING":
                record["status"] = status
                persist()
                return result if proof["summary"]["converged"] else 4
            persist()
            wake = min(clock() + policy.interval_seconds, deadline)
            wait_until(wake)
        record["status"] = "LIMIT"
        persist()
        return 4
    except BaseException:
        record["status"] = "FAILED"
        persist()
        raise


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        fail("切り戻し観測の時刻を確認できません。", "DESIRED_INCOMPLETE")
    return stamp


def evaluate(workspace, plan, snapshot_path, desired, health, profiles, output_dir):
    root = workspace.operation_root.resolve()
    snapshot_path, output_dir = Path(snapshot_path), Path(output_dir)
    attempt_dir = snapshot_path.parent
    attempt_id = attempt_dir.name
    if (
        attempt_dir.parent != root / "health/rollback/attempts"
        or output_dir != root / "rollback/verification-attempts" / attempt_id
    ):
        # Legacy/offline snapshots still report UNKNOWN; no fabricated history.
        return desired
    attempt = _document(root, attempt_dir / "result.json")
    validate_document(attempt, kind="HealthPhaseAttempt")
    snapshot = _document(root, snapshot_path)
    if (
        attempt["status"] != "RUNNING"
        or attempt["attempt_id"] != attempt_id
        or attempt["change_id"] != workspace.change_id
        or attempt["phase"] != "rollback"
        or snapshot["profile_sha256"] != profiles["effective_sha256"]
    ):
        fail("切り戻し収束の作業・profile が一致しません。", "DESIRED_INCOMPLETE")
    rollback = _document(root, "plan/rollback-plan.json")
    condition = canonical_sha256(
        dict(
            artifacts=calculate_approval_artifact_hashes(workspace, plan, rollback),
            rollback_execution=_document(root, "rollback/execution.json"),
            profiles=profiles,
        )
    )
    condition, policy = window(workspace, condition, profiles, started_at=attempt["started_at"])
    receipt_path = output_dir / "route-convergence.json"
    if receipt_path.exists():
        fail("同じ切り戻し観測の収束記録は上書きできません。", "DESIRED_CONFLICT")
    observations = []
    pointer_path = root / "health/rollback/current.json"
    if pointer_path.exists():
        pointer = _document(root, pointer_path)
        validate_document(pointer, kind="HealthPhaseCurrent")
        old_id = pointer["attempt_id"]
        old_path = (
            root / "rollback/verification-attempts" / old_id / "route-convergence.json"
        )
        if old_id == attempt_id:
            fail(
                "同じ切り戻し Snapshot は再観測として利用できません。",
                "DESIRED_CONFLICT",
            )
        if old_path.exists():
            old = _document(root, old_path)
            if (
                old.get("hash")
                != canonical_sha256({k: v for k, v in old.items() if k != "hash"})
                or old.get("version") != 1
                or not old.get("observations")
                or old["observations"][-1]["attempt_id"] != old_id
                or old["observations"][-1]["files"]["snapshot"]["sha256"]
                != pointer["snapshot_sha256"]
            ):
                fail("切り戻し収束の保持根拠が変わりました。", "DESIRED_CONFLICT")
            if old["condition_sha256"] == condition:
                observations = (
                    old["observations"][-max(0, policy.consecutive_passes - 1) :]
                    if policy.consecutive_passes > 1
                    else []
                )
    # An interrupted attempt between the published success and this read
    # breaks the consecutive sequence. Never silently skip that interruption.
    if observations:
        previous_end = _time(observations[-1]["completed_at"])
        current_start = _time(attempt["started_at"])
        if (current_start - previous_end).total_seconds() > policy.timeout_seconds:
            observations = []
        else:
            for path in attempt_dir.parent.glob("*/result.json"):
                record = _document(root, path)
                if (
                    record.get("attempt_id") != attempt_id
                    and record.get("started_at")
                    and previous_end < _time(record["started_at"]) < current_start
                    and record.get("status") != "COMPLETED"
                ):
                    observations = []
                    break
    current = dict(
        attempt_id=attempt_id,
        started_at=attempt["started_at"],
        completed_at=snapshot["created_at"],
        files={},
    )
    for name, value, path in (
        ("snapshot", snapshot, snapshot_path),
        ("health", health, output_dir / "route-common-health.json"),
        ("overlay", desired, output_dir / "route-observation.json"),
    ):
        if name != "snapshot":
            atomic_write_bytes(root, path, json.dumps(value, sort_keys=True).encode())
        current["files"][name] = dict(
            path=str(path.relative_to(root)), sha256=source_sha256(path)
        )
    observations.append(current)
    samples, acceptances, lab_proofs = [], [], []
    for row in observations:
        documents = {}
        for name, source in row["files"].items():
            documents[name] = _document(root, source["path"])
            if source_sha256(root / source["path"]) != source["sha256"]:
                fail("切り戻し収束の観測原本が変わりました。", "DESIRED_CONFLICT")
        if set(documents) != {"snapshot", "health", "overlay"}:
            fail("切り戻し収束の観測原本が不足しています。", "DESIRED_INCOMPLETE")
        for name, kind in (
            ("snapshot", "HealthSnapshot"),
            ("health", "HealthResult"),
            ("overlay", "OverlayHealthResult"),
        ):
            validate_document(documents[name], kind=kind)
        old_attempt = _document(
            root, root / "health/rollback/attempts" / row["attempt_id"] / "result.json"
        )
        if (
            row is not current
            and old_attempt["status"] != "COMPLETED"
            or old_attempt["started_at"] != row["started_at"]
            or documents["snapshot"]["phase"] != "rollback"
            or documents["snapshot"]["change_id"] != workspace.change_id
            or documents["snapshot"]["created_at"] != row["completed_at"]
            or documents["snapshot"]["profile_sha256"] != profiles["effective_sha256"]
            or set(documents["snapshot"]["hosts"]) != set(snapshot["hosts"])
        ):
            fail("切り戻し収束の観測世代・範囲が一致しません。", "DESIRED_CONFLICT")
        accepted = None
        if row is not current:
            from .desired_route_rollback_acceptance import accepted as receipt_for
            accepted = receipt_for(workspace, row, condition, authorize=_acceptance_authorizer.get())
            if accepted:
                acceptances.append(accepted)
        from .lab_rs_completion import observation_proof
        scoped = observation_proof(workspace, plan, documents["snapshot"], root / row["files"]["snapshot"]["path"], documents["health"])
        if scoped:
            lab_proofs.append(scoped)
        samples.append(
            Observation(
                condition,
                row["files"]["snapshot"]["sha256"],
                _time(row["started_at"]),
                _time(row["completed_at"]),
                _sample(documents["overlay"], documents["health"], accepted=accepted, lab_proof=scoped),
            )
        )
    summary = replay(samples, condition_sha256=condition, policy=policy)
    deadline = _series_deadline.get()
    if deadline is not None and deadline[0]() >= deadline[1]:
        summary.update(status="TIMEOUT", converged=False)
    receipt = dict(
        version=1,
        condition_sha256=condition,
        observations=observations,
        summary=summary,
        acceptances=acceptances,
        **({"lab_observations": lab_proofs} if lab_proofs else {}),
    )
    receipt["hash"] = canonical_sha256(receipt)
    atomic_write_bytes(root, receipt_path, json.dumps(receipt, sort_keys=True).encode())
    return with_convergence(desired, summary, root, receipt_path)


def with_convergence(desired, summary, root, receipt_path, *, accepted=False):
    if accepted:
        message = "受入済みの実観測で切り戻し後の収束を確認しました。"
    elif summary["converged"]:
        message = "切り戻し後の連続した新しい観測で収束を確認しました。"
    else:
        message = "切り戻し後の収束は未確認です。判定根拠を確認してください。"
    result = deepcopy(desired)
    for check in result["checks"]:
        if check["check_id"] == "desired_route_leak_convergence":
            check.update(
                result="PASS" if summary["converged"] else "UNKNOWN",
                message=message,
                evidence=[
                    dict(
                        path=str(receipt_path.relative_to(root)),
                        sha256=source_sha256(receipt_path),
                    )
                ],
            )
    result["convergence"] = summary
    return _summarize(result)
