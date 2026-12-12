"""Derive work expectations without rewriting the common Route Diff evidence."""

from copy import deepcopy

from .desired_route_protection import _owned_withdrawal, _removed_origins, origin_for_entry
from .health.evaluator import _counts, _overall
from .health.route_diff import assess_routes, load_health_routes, route_check
from .health.route_leak_sources import load
from .schema import canonical_sha256, validate_document


REQUIRED = {
    "desired_configuration",
    "desired_route_leak_rib",
    "desired_route_leak_bgp",
    "desired_route_leak_fabric",
    "desired_route_leak_protection",
    "desired_route_leak_forwarding",
}

ORIGINAL = "health/report/common-health-result.json"


def verify_original(root, health):
    """Require the retained original whenever a work expectation cites it."""
    from .desired_result import _document
    from .desired_state import fail

    for check in health["checks"]:
        if (
            check["check_id"] not in {"route_leak_route_diff", "ipv4_route_count"}
            or check["classification"] != "expected_change"
        ):
            continue
        for proof in check["evidence"]:
            if proof.get("original_health_path") != ORIGINAL:
                continue  # A common Route Diff policy can have its own evidence.
            original = _document(root, ORIGINAL)
            if canonical_sha256(original) != proof.get("original_health_sha256"):
                fail("経路期待値照合の共通原判定が変わっています。", "DESIRED_CONFLICT")


def classify(health, overlay, candidate, assessment, bundles, *, origin_proofs=None, spine_proofs=None):
    """Return a derived HealthResult only for fully proven planned withdrawals.

    The caller must bind candidate and overlay to the locked, approved work.
    No custom policy or unknown comparison is weakened by this classifier.
    """
    from .health.completeness import unresolved_profiles
    checks = overlay["checks"]
    gates = [c for c in checks if c["check_id"] != "desired_route_leak_convergence"]
    if (
        not REQUIRED <= {c["check_id"] for c in gates}
        or any(c["result"] not in {"PASS", "NOT_APPLICABLE"} for c in gates)
        or health["counts"] != _counts(health["checks"])
        or health["result"] != _overall(health["checks"])
        or unresolved_profiles(health)
        or assessment is None
        or assessment["rollback"]
    ):
        return None
    diff = assessment["diff"]
    hosts = set(candidate.get("devices", {}))
    if (
        not hosts
        or set(bundles) != hosts
        or diff["summary"]["coverage"] != "COMPLETE"
        or not diff["entries"]
        or any(diff["policy"]["spec"].values())
        or any(b["failures"] for b in bundles.values())
    ):
        return None
    targets = {
        h
        for c in candidate["changes"]
        if c["kind"] == "route_leaks"
        for side in ("before", "after")
        for h in (c[side] or {}).get("targets", {}).get("devices", {})
    }
    from .lab_a10_spines import SPINES, confirmed
    from .lab_route_coverage import A10TeardownCandidate, A10WithdrawalCandidate, ORIGINS
    if isinstance(candidate, A10WithdrawalCandidate) and candidate.check_spines:
        origin_count = len(ORIGINS) if isinstance(candidate, A10TeardownCandidate) else 1
        if (set(SPINES) - hosts or targets.intersection(SPINES)
                or not all(confirmed(h, gates, spine_proofs or {}, origin_count=origin_count) for h in SPINES)):
            return None
    for host in hosts:
        if isinstance(candidate, A10WithdrawalCandidate) and candidate.check_spines and host in SPINES:
            continue
        required_checks = (
            REQUIRED
            if host in targets
            else {"desired_route_leak_fabric", "desired_route_leak_protection"}
        )
        for required in required_checks:
            if not any(
                c["check_id"] == required
                and c["host"] in {host, "fabric"}
                and c["result"] == "PASS"
                for c in gates
            ):
                return None
    for entry in diff["entries"]:
        host = entry["device"]
        if host not in hosts or entry["change_type"] != "REMOVED":
            return None
        origins = _removed_origins(
            candidate, host, entry["vrf"], entry["family"], entry["prefix"]
        )
        proof = origin_for_entry(origin_proofs, host, entry)
        if not origins or _owned_withdrawal(entry, origins, bundles[host], proof)[0] != "PASS":
            return None
    route_checks = [
        c for c in health["checks"] if c["check_id"] == "route_leak_route_diff"
    ]
    if {c["host"] for c in route_checks} != hosts or len(route_checks) != len(hosts):
        return None
    for check in route_checks:
        expected = route_check(
            assessment,
            check["host"],
            dict(id=check["check_id"], profile=check["profile"]),
        )
        if check != expected or check["result"] not in {"PASS", "WARN"}:
            return None
    if not any(c["result"] == "WARN" for c in route_checks):
        return None
    derived = deepcopy(health)
    proof = dict(
        evaluator_version="1.0",
        original_health_sha256=canonical_sha256(health),
        original_health_path=ORIGINAL,
        candidate_sha256=canonical_sha256(candidate),
        overlay_sha256=canonical_sha256(overlay),
        comparison_fingerprint=diff["comparison_fingerprint"],
        snapshot_ids=diff["snapshot_ids"],
        entry_keys=[e["entry_key"] for e in diff["entries"]],
    )
    if isinstance(candidate, A10WithdrawalCandidate) and candidate.check_spines:
        proof["observer_unicast_absence"] = spine_proofs
    for check in derived["checks"]:
        if check["check_id"] == "route_leak_route_diff" and check["result"] == "WARN":
            original = deepcopy(check)
            check.update(
                result="PASS",
                classification="expected_change",
                message="計画どおりのリーク経路削除です。起源・RT・既存経路保護・FIB を確認しました（共通 Route Diff 原判定: WARN）。",
                evidence=[dict(proof, original_check=original)],
            )
    derived["counts"] = _counts(derived["checks"])
    derived["result"] = _overall(derived["checks"])
    validate_document(derived, kind="HealthResult")
    return derived


def publish(workspace, staged, health, overlay, *, lock):
    """Called before the retained After attempt is committed or published."""
    from .desired_result import _document, pinned_forwarding_verification, staged_configuration_contract
    from .health.profile import load_resolved_profiles
    from .health.report import render_health_summary
    from .operation import atomic_write_json, atomic_write_bytes

    root = staged.operation_root
    candidate_path = root / "plan/desired_candidate.json"
    if not candidate_path.is_file():
        return health
    original_candidate = _document(root, candidate_path)
    if not any(c["kind"] == "route_leaks" for c in original_candidate["changes"]):
        return health
    lock.assert_held()
    staged_configuration_contract(workspace, staged, original_candidate, lock=lock)
    from .lab_route_coverage import phase_candidate
    candidate = phase_candidate(workspace, original_candidate)
    before_path, after_path = (
        root / f"health/{phase}/snapshot.json" for phase in ("before", "after")
    )
    before, after = (_document(root, p) for p in (before_path, after_path))
    profiles = load_resolved_profiles(root / "health/resolved-profiles.yaml")["spec"][
        "resolved"
    ]
    if (
        profiles["effective_sha256"] != before["profile_sha256"]
        or after["profile_sha256"] != before["profile_sha256"]
    ):
        from .desired_state import fail

        fail("経路期待値照合の固定 profile が一致しません。", "DESIRED_CONFLICT")
    assessment = assess_routes(
        before,
        after,
        profiles["effective"],
        [
            load_health_routes(s, p)
            for s, p in ((before, before_path), (after, after_path))
        ],
    )
    bundles = {h: load(before, before_path, h) for h in candidate.get("devices", {})}
    from .lab_a10_origin import evidence as origin_evidence
    from .lab_route_coverage import A10WithdrawalCandidate
    spine_proofs = None
    if isinstance(candidate, A10WithdrawalCandidate) and candidate.check_spines:
        from .lab_a10_spines import observation
        if before["change_id"] != candidate.work:
            return health
        try:
            spine_proofs = observation(before, after, before_path, after_path, bundles)
        except (KeyError, OSError, ValueError, TypeError):
            return health
    derived = classify(health, overlay, candidate, assessment, bundles,
                       origin_proofs=origin_evidence(candidate, before, before_path, bundles), spine_proofs=spine_proofs)
    if derived is None:
        return health
    if isinstance(candidate, A10WithdrawalCandidate):
        from .lab_a10_routes import proofs
        from .lab_route_coverage import A10TeardownCandidate
        conditions = pinned_forwarding_verification(workspace, original_candidate)
        try:
            if isinstance(candidate, A10TeardownCandidate):
                from .lab_a10_teardown import count_proofs
                counts = count_proofs(before, before_path, after, after_path, conditions["communication_plan"], health)
            else:
                counts = proofs(candidate, before, after, before_path, after_path, bundles, health, conditions)
        except (OSError, ValueError, KeyError, TypeError):
            counts = {}
        for check in derived["checks"]:
            if (check["host"] in counts and check["profile"] == "network-baseline-nxos"
                    and check["check_id"] == "ipv4_route_count"):
                original_check = deepcopy(check)
                check.update(result="PASS", classification="expected_change",
                             message=("全撤去で消える各方向の経路・予備 static と残存 FIB を照合しました。"
                                      if isinstance(candidate, A10TeardownCandidate) else
                                      "計画した BGP 経路と送信元の個別経路 4 本の消失を照合しました。"),
                             evidence=[dict(counts[check["host"]], original_check=original_check,
                                            original_health_path=ORIGINAL, original_health_sha256=canonical_sha256(health))])
        derived["counts"] = _counts(derived["checks"])
        derived["result"] = _overall(derived["checks"])
        validate_document(derived, kind="HealthResult")
    original = root / "health/report/common-health-result.json"
    if original.exists():
        from .desired_state import fail

        fail("経路期待値照合の原判定は上書きできません。", "DESIRED_CONFLICT")
    atomic_write_json(root, original, health, kind="HealthResult")
    atomic_write_json(
        root, root / "health/report/health-result.json", derived, kind="HealthResult"
    )
    atomic_write_bytes(
        root,
        root / "health/report/summary.md",
        (
            render_health_summary(derived)
            + "\n## 計画どおりの経路削除\n\n"
            + "\n".join(
                "- " + c["host"] + ": " + c["message"]
                for c in derived["checks"]
                if c["check_id"] == "route_leak_route_diff"
                and c["classification"] == "expected_change"
            )
            + "\n\n原判定: `health/report/common-health-result.json`。Route Diff report は原判定を保持します。\n"
        ).encode(),
    )
    return derived
