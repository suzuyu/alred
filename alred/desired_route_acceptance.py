"""Exact-observation common-health acceptance; never a future FAIL waiver."""

from copy import deepcopy
import json
import re

from .desired_result import _document, pinned_forwarding_verification
from .desired_state import fail
from .operation import atomic_write_bytes
from .schema import canonical_sha256, source_sha256


def eligible(workspace, overlay, health):
    from .after_health_review import ACCEPTABLE_CHECKS
    from .desired_route_convergence import _sample, _summarize

    path = workspace.operation_root / "plan/desired_candidate.json"
    if not path.is_file():
        return False
    candidate = _document(workspace.operation_root, path)
    if not any(c["kind"] == "route_leaks" for c in candidate.get("changes", [])):
        return False
    if not pinned_forwarding_verification(workspace, candidate):
        return False
    # Reuse the same consistency checks as the actual convergence evaluator.
    _sample(overlay, health)
    from .health.completeness import unresolved_profiles
    if unresolved_profiles(health) or any(
        c["result"] not in {"PASS", "NOT_APPLICABLE"}
        and (c["result"] not in {"WARN", "FAIL"} or c["check_id"] not in ACCEPTABLE_CHECKS
             or c.get("classification") == "collection_error") for c in health["checks"]
    ):
        return False
    result = deepcopy(overlay)
    result["checks"] = [c for c in result["checks"] if c["check_id"] != "desired_route_leak_convergence"]
    _summarize(result)
    return (bool(result["checks"]) and result["result"] == "VERIFIED"
        and not result["warnings"] and not result["conflicts"])


def bind(workspace, record):
    """Called only after the common authenticated acceptance record is written."""
    root = workspace.operation_root
    current = _document(root, "health/after-retries/current.json")
    ident = current.get("attempt_id", "")
    if not re.fullmatch(r"after-[0-9a-f]{24}", ident) or current.get("derivation"):
        fail("受入対象の収集 attempt を確認できません。", "DESIRED_INCOMPLETE")
    receipt = "approval/after-health-acceptances/" + record["confirmation"].removeprefix("sha256:") + ".json"
    path = root / "approval/route-observation-acceptances" / (ident + ".json")
    value = dict(version=1, attempt_id=ident, record_sha256=canonical_sha256(current),
        acceptance_path=receipt, acceptance_sha256=source_sha256(root / receipt))
    if path.exists():
        if _document(root, path) != value:
            fail("同じ観測の受入記録を上書きできません。", "DESIRED_CONFLICT")
    else:
        atomic_write_bytes(root, path, json.dumps(value, sort_keys=True).encode())


def accepted(workspace, observation, snapshot, health, overlay, *, authorize=None):
    """Retained observations are validated individually, not by matching FAIL text."""
    from .after_health_review import acceptance

    root = workspace.operation_root
    ident = observation.get("attempt_id", "")
    if not re.fullmatch(r"after-[0-9a-f]{24}", ident):
        fail("観測の attempt ID を確認してください。", "DESIRED_INCOMPLETE")
    path = root / "approval/route-observation-acceptances" / (ident + ".json")
    if not path.exists():
        return None
    proof = _document(root, path)
    receipt_path = proof.get("acceptance_path", "")
    if (proof.get("version") != 1 or proof.get("attempt_id") != ident
            or proof.get("record_sha256") != canonical_sha256(observation)
            or not re.fullmatch(r"approval/after-health-acceptances/[0-9a-f]{64}\.json", receipt_path)):
        fail("観測と受入記録が一致しません。", "DESIRED_CONFLICT")
    receipt = _document(root, receipt_path)
    if source_sha256(root / receipt_path) != proof.get("acceptance_sha256"):
        fail("観測の受入原本が変わりました。", "DESIRED_CONFLICT")
    receipt = acceptance(workspace, receipt["confirmation"])
    expected = dict(after=canonical_sha256(snapshot), health=canonical_sha256(health),
        overlay=canonical_sha256(overlay), after_attempt=canonical_sha256(observation),
        plan=canonical_sha256(_document(root, "plan/execution-plan.json")),
        apply=canonical_sha256(_document(root, "apply/execution.json")),
        before=canonical_sha256(_document(root, "health/before/snapshot.json")))
    if (not receipt or receipt.get("purpose") != "route_observation"
            or any(receipt["artifacts"].get(k) != v for k, v in expected.items())
            or not eligible(workspace, overlay, health)):
        fail("受入は別の観測・計画へ引き継げません。", "DESIRED_CONFLICT")
    if authorize is not None:
        authorize(receipt)
    return dict(path=receipt_path, sha256=proof["acceptance_sha256"], actor=receipt["actor"],
        confirmation=receipt["confirmation"], health_sha256=canonical_sha256(health))
