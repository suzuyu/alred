"""Exact rollback observation receipts, independent of collection and closure."""

from copy import deepcopy
from datetime import datetime
import json
import re
import secrets

from .approval import calculate_approval_artifact_hashes
from .desired_result import _document
from .desired_route_acceptance import eligible
from .desired_state import fail
from .health.profile import load_resolved_profiles
from .operation import atomic_write_bytes
from .schema import canonical_sha256, source_sha256, validate_document


def _conditions_and_policy(workspace):
    root = workspace.operation_root
    profiles = load_resolved_profiles(root / "health/resolved-profiles.yaml")["spec"]["resolved"]
    base = canonical_sha256(dict(artifacts=calculate_approval_artifact_hashes(workspace,
        _document(root, "plan/execution-plan.json"), _document(root, "plan/rollback-plan.json")),
        profiles=profiles, rollback_execution=_document(root, "rollback/execution.json")))
    from .lab_route_restoration import window
    fixed, policy = window(workspace, base, profiles)
    return fixed, profiles, policy


def conditions(workspace):
    fixed, profiles, _ = _conditions_and_policy(workspace)
    return fixed, profiles


def observation(workspace, row, condition):
    root = workspace.operation_root
    ident = row.get("attempt_id", "")
    if not re.fullmatch(r"rollback-[A-Za-z0-9_-]+", ident):
        fail("切り戻しの観測 ID を確認できません。", "DESIRED_INCOMPLETE")
    attempt = _document(root, root / "health/rollback/attempts" / ident / "result.json")
    validate_document(attempt, kind="HealthPhaseAttempt")
    if attempt["status"] != "COMPLETED" or attempt["attempt_id"] != ident or attempt["change_id"] != workspace.change_id:
        fail("切り戻しの収集が完了していません。", "DESIRED_INCOMPLETE")
    documents = {}
    for name, source in row["files"].items():
        documents[name] = _document(root, source["path"])
        if source_sha256(root / source["path"]) != source["sha256"]:
            fail("切り戻し観測の原本が変わりました。", "DESIRED_STALE")
    if set(documents) != {"snapshot", "health", "overlay"}:
        fail("切り戻し観測の原本が不足しています。", "DESIRED_INCOMPLETE")
    for name, kind in (("snapshot", "HealthSnapshot"), ("health", "HealthResult"), ("overlay", "OverlayHealthResult")):
        validate_document(documents[name], kind=kind)
    if (documents["snapshot"]["phase"] != "rollback" or documents["health"]["phase"] != "rollback"
            or any(document["change_id"] != workspace.change_id for document in documents.values())
            or documents["snapshot"]["created_at"] != row["completed_at"]
            or attempt["started_at"] != row["started_at"]):
        fail("切り戻し観測の工程・世代が一致しません。", "DESIRED_CONFLICT")
    if documents["snapshot"]["profile_sha256"] != attempt["profile_sha256"]:
        fail("切り戻し観測の profile が一致しません。", "DESIRED_CONFLICT")
    binding = dict(change_id=workspace.change_id, condition_sha256=condition,
        attempt_sha256=canonical_sha256(attempt), observation=row)
    return documents, binding, canonical_sha256(binding)


def accepted(workspace, row, condition, *, authorize=None):
    documents, binding, confirmation = observation(workspace, row, condition)
    path = "approval/rollback-route-observation-acceptances/" + confirmation.removeprefix("sha256:") + ".json"
    root = workspace.operation_root
    if not (root / path).exists():
        return None
    record = _document(root, path)
    validate_document(record, kind="RollbackRouteObservationAcceptance")
    if (record.get("kind") != "RollbackRouteObservationAcceptance" or record.get("schema_version") != 1
            or record.get("change_id") != workspace.change_id
            or record.get("binding") != binding or record.get("confirmation") != confirmation
            or not record.get("actor") or not record.get("reason")
            or not eligible(workspace, documents["overlay"], documents["health"])):
        fail("切り戻し観測の受入証跡が一致しません。", "DESIRED_CONFLICT")
    if authorize:
        authorize(record)
    return dict(path=path, sha256=source_sha256(root / path), actor=record["actor"],
        confirmation=confirmation, health_sha256=canonical_sha256(documents["health"]))


def review(workspace, *, now):
    root = workspace.operation_root
    candidate_path = root / "plan/desired_candidate.json"
    if not candidate_path.exists() or not any(c["kind"] == "route_leaks" for c in _document(root, candidate_path)["changes"]):
        return None
    pointer = _document(root, "health/rollback/current.json")
    validate_document(pointer, kind="HealthPhaseCurrent")
    ident = pointer["attempt_id"]
    if not re.fullmatch(r"rollback-[A-Za-z0-9_-]+", ident):
        fail("切り戻しの観測 ID が不正です。", "DESIRED_INCOMPLETE")
    proof = _document(root, root / "rollback/verification-attempts" / ident / "route-convergence.json")
    fixed, _, policy = _conditions_and_policy(workspace)
    from . import lab_restoration_metrics as metrics
    if proof.get("condition_sha256") != fixed and (root / metrics.RECORD).exists():
        # The previous published read remains inspectable but cannot be accepted
        # or counted in the newly enrolled restoration series.
        enrollment = _document(root, metrics.RECORD)
        if (ident == enrollment["prior"] and enrollment["prior_proof"] ==
                source_sha256(root / "rollback/verification-attempts" / ident / "route-convergence.json")
                and proof["observations"][-1]["files"]["snapshot"]["sha256"] == pointer["snapshot_sha256"]):
            return None
    if (proof.get("hash") != canonical_sha256({k: v for k, v in proof.items() if k != "hash"})
            or proof.get("condition_sha256") != fixed or not proof.get("observations")
            or proof["observations"][-1]["attempt_id"] != ident
            or proof["observations"][-1]["files"]["snapshot"]["sha256"] != pointer["snapshot_sha256"]):
        fail("切り戻し収束の固定根拠を確認できません。", "DESIRED_CONFLICT")
    row = proof["observations"][-1]
    documents, binding, confirmation = observation(workspace, row, fixed)
    timeout = policy.timeout_seconds
    start = datetime.fromisoformat(proof["observations"][0]["started_at"])
    elapsed = (now - start).total_seconds()
    timely = 0 <= elapsed < timeout and now >= datetime.fromisoformat(row["completed_at"])
    receipt = accepted(workspace, row, fixed)
    return dict(confirmation=confirmation, binding=binding, observation=row, proof=proof,
        eligible=timely and documents["health"]["result"] in {"WARN", "FAIL"}
            and eligible(workspace, documents["overlay"], documents["health"]),
        accepted=receipt, expired=not timely,
        checks=documents["health"]["checks"])


def accept(workspace, *, confirmation, actor, reason, now, lock):
    lock.assert_held()
    value = review(workspace, now=now)
    if not value or not value["eligible"] or value["confirmation"] != confirmation:
        fail("受入対象が変わったか、切り戻し観測の受入条件を満たしていません。", "DESIRED_STALE")
    if not actor or not reason.strip() or len(reason) > 500:
        fail("受入者と 1～500 文字の理由が必要です。", "DESIRED_INVALID")
    root = workspace.operation_root
    if value["accepted"]:
        record = _document(root, value["accepted"]["path"])
        if record["actor"] != actor:
            fail("元の受入者が再認証してください。", "DESIRED_CONFLICT")
        return record
    record = dict(schema_version=1, kind="RollbackRouteObservationAcceptance", change_id=workspace.change_id,
        confirmation=confirmation, binding=value["binding"], actor=actor, reason=reason.strip(), accepted_at=now.isoformat())
    validate_document(record, kind="RollbackRouteObservationAcceptance")
    path = root / "approval/rollback-route-observation-acceptances" / (confirmation.removeprefix("sha256:") + ".json")
    atomic_write_bytes(root, path, json.dumps(record, sort_keys=True).encode())
    return record


def resume(workspace, *, now, authorize=None):
    # The existing collector acquires its Operation lock per attempt. Replaying
    # accepted observations performs no collection, so take the publication
    # lock explicitly rather than relying on a collector that will not run.
    from .operation import OperationLock
    with OperationLock(workspace, "rollback-observation-resume") as lock:
        lock.assert_held()
        return _resume(workspace, now=now, authorize=authorize)


def _resume(workspace, *, now, authorize=None):
    """Publish a derived evaluation of accepted real reads, never another read."""
    from .desired_route_convergence import _sample
    from .desired_route_rollback_convergence import with_convergence
    from .health.convergence import Observation, replay
    from .desired_health import add_safety_checks
    from .health.report import render_health_summary
    from .rollback_verification import evaluate_rollback_health_gate, render_rollback_verification_checklist
    from .overlay_health_retry import _publication_backup, _restore_publication

    root = workspace.operation_root
    if not (root / "health/rollback/current.json").exists():
        return None
    value = review(workspace, now=now)
    if not value or not value["accepted"] or value["expired"]:
        return None
    fixed, profiles, policy = _conditions_and_policy(workspace)
    samples, receipts = [], []
    scope = None
    for row in value["proof"]["observations"]:
        documents, _, _ = observation(workspace, row, fixed)
        snapshot = documents["snapshot"]
        if (snapshot["profile_sha256"] != profiles["effective_sha256"]
                or scope is not None and set(snapshot["hosts"]) != scope):
            fail("切り戻し観測の profile・範囲が変わりました。", "DESIRED_CONFLICT")
        scope = set(snapshot["hosts"])
        receipt = accepted(workspace, row, fixed, authorize=authorize)
        if receipt:
            receipts.append(receipt)
        samples.append(Observation(fixed, row["files"]["snapshot"]["sha256"],
            datetime.fromisoformat(row["started_at"]), datetime.fromisoformat(row["completed_at"]),
            _sample(documents["overlay"], documents["health"], accepted=receipt)))
    # A failed or unpublished later attempt must not be hidden by old receipts.
    retained = {r["attempt_id"] for r in value["proof"]["observations"]}
    for path in (root / "health/rollback/attempts").glob("*/result.json"):
        attempt = _document(root, path)
        if attempt.get("attempt_id") not in retained and (
                not attempt.get("started_at")
                or datetime.fromisoformat(attempt["started_at"]) >= samples[0].started_at):
            return None
    summary = replay(samples, condition_sha256=fixed,
        policy=policy)
    if not summary["converged"]:
        return None
    proof = dict(value["proof"], summary=summary, acceptances=receipts)
    proof.pop("hash", None)
    proof["hash"] = canonical_sha256(proof)
    current = _document(root, "rollback/verification-current.json")
    verification = _document(root, current["verification_path"])
    validate_document(verification, kind="ManagedRollbackVerification")
    if (current["attempt_id"] != value["observation"]["attempt_id"]
            or verification != _document(root, "rollback/verification.json")
            or verification["metadata"]["change_id"] != workspace.change_id
            or not all(verification["status"].get(k) for k in ("snapshot_fresh", "raw_config_equal", "semantic_config_equal"))):
        fail("切り戻しの最新世代・Config 復元確認が一致しません。", "DESIRED_CONFLICT")
    folder = root / "rollback/accepted-evaluations" / ("evaluation-" + secrets.token_hex(12))
    def write(path, document):
        atomic_write_bytes(root, path, json.dumps(document, sort_keys=True).encode())
    write(folder / "route-convergence.json", proof)
    desired = with_convergence(documents["overlay"], summary, root, folder / "route-convergence.json", accepted=True)
    health = deepcopy(documents["health"])
    add_safety_checks(health, desired)
    verification["metadata"]["verified_at"] = now.isoformat()
    verification["status"].update(result="ROLLBACK_HEALTH_FAILED", health_result=health["result"],
        health_gate=evaluate_rollback_health_gate(health))
    verification["artifacts"].update(
        health_result=str(folder / "health-result.json"),
        verification_json=str(folder / "verification.json"),
        verification_checklist=str(folder / "verification-checklist.md"),
    )
    validate_document(verification, kind="ManagedRollbackVerification")
    write(folder / "verification.json", verification)
    write(folder / "health-result.json", health)
    atomic_write_bytes(root, folder / "summary.md", render_health_summary(health).encode())
    atomic_write_bytes(root, folder / "verification-checklist.md", render_rollback_verification_checklist(verification, health).encode())
    pointer = dict(current, result=verification["status"]["result"],
        verification_path=str(folder / "verification.json"),
        checklist_path=str(folder / "verification-checklist.md"),
        health_report_path=str(folder / "health-result.json"), completed_at=now.isoformat())
    validate_document(pointer, kind="RollbackVerificationCurrent")
    destinations = {"verification.json": "rollback/verification.json",
        "verification-checklist.md": "rollback/verification-checklist.md",
        "route-convergence.json": "rollback/route-convergence.json",
        "health-result.json": "health/rollback-report/health-result.json",
        "summary.md": "health/rollback-report/summary.md"}
    backup = folder / "publication-backup"
    previous = _publication_backup(root, backup, [*destinations.values(), "rollback/verification-current.json"])
    try:
        # Recheck immutable receipts and current permission immediately before publication.
        for row in value["proof"]["observations"]:
            accepted(workspace, row, fixed, authorize=authorize)
        if conditions(workspace)[0] != fixed:
            fail("切り戻しの固定条件が変わりました。", "DESIRED_STALE")
        for name, destination in destinations.items():
            atomic_write_bytes(root, root / destination, (folder / name).read_bytes())
        write(root / "rollback/verification-current.json", pointer)
    except BaseException:
        _restore_publication(root, backup, previous)
        raise
    return 4  # Original common WARN/FAIL remains; explicit closure is separate.
