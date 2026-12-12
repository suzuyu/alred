"""Desired Config comparison plus existing Overlay operational/impact checks."""

from .desired_state import effective
from .desired_verification import assess
from .health.overlay_evaluator import (
    evaluate_overlay_change,
    _impact_checks,
    _result,
    OverlayEvaluationError,
)
from .qualification import pinned_running_config_bodies
from .schema import validate_document


def evaluate(
    candidate,
    before,
    after,
    *,
    before_path,
    after_path,
    started_at,
    completed_at,
    configuration_contract=None,
    forwarding_verification=None,
):
    """The small ChangeSet below is only an operational-check projection.

    Desired edits/deletions are verified by assess and are never rendered or
    executed as additive changes. Removed placements receive no Up assertion.
    """
    for snapshot in (before, after):
        validate_document(snapshot, kind="HealthSnapshot", allow_unknown_fields=True)
    phase = after["phase"]
    if (
        before["phase"] != "before"
        or phase not in {"after", "rollback"}
        or before["profile_sha256"] != after["profile_sha256"]
        or before["change_id"] != after["change_id"]
        or set(before["hosts"]) != set(after["hosts"])
    ):
        raise OverlayEvaluationError("before/after identity or host set mismatch")
    hosts = sorted(
        {
            h
            for c in candidate["changes"]
            for side in ("before", "after")
            for h in (c[side] or {}).get("targets", {}).get("devices", {})
        }
        | set((configuration_contract or {}).get("devices", {}))
    )
    old = pinned_running_config_bodies(before, hosts, snapshot_path=before_path)
    new = pinned_running_config_bodies(after, hosts, snapshot_path=after_path)
    configuration = assess(
        candidate, old, new, phase=phase, configuration_contract=configuration_contract
    )
    checks = []
    for device in configuration["devices"]:
        checks.append(
            dict(
                check_id="desired_configuration",
                section="configuration",
                host=device["hostname"],
                resource="managed-overlay",
                result=device["result"],
                message="希望状態との構成照合・変更対象外の保全",
                evidence=[device],
            )
        )
    spec = dict(l2vnis=[], l3vnis=[])
    route_bundles = {}
    for change in candidate["changes"]:
        if change["kind"] == "route_leaks":
            expected_change = (
                dict(change, before=change["after"], after=change["before"])
                if phase == "rollback"
                else change
            )
            for host in sorted(
                {
                    h
                    for side in ("before", "after")
                    for h in (change[side] or {}).get("targets", {}).get("devices", {})
                }
            ):
                from .desired_route_health import checks as route_checks
                from .health.route_leak_sources import load as load_route_sources

                if host not in route_bundles:
                    route_bundles[host] = (
                        load_route_sources(before, before_path, host),
                        load_route_sources(after, after_path, host),
                    )
                checks.extend(
                    route_checks(
                        expected_change,
                        host,
                        before,
                        after,
                        before_path,
                        after_path,
                        bundles=route_bundles[host],
                        separate_forwarding=True,
                    )
                )
            continue
        row = change["before" if phase == "rollback" else "after"]
        if row is None:
            continue
        for host in row["targets"]["devices"]:
            item = effective(row, host)
            projected = {k: item[k] for k in ("vni", "vrf", "mode") if k in item}
            if "vlan" in item:
                projected["default_vlan"] = item["vlan"]
            projected["targets"] = dict(devices={host: {}})
            spec[change["kind"]].append(projected)
    projection = dict(
        api_version="alred/v1",
        kind="OverlayChangeSet",
        metadata=dict(change_id=before["change_id"], source="declared"),
        spec=dict(spec, device_groups={}),
    )
    if spec["l2vnis"] or spec["l3vnis"]:
        result = evaluate_overlay_change(
            before,
            dict(after, phase="after"),
            projection,
            started_at=started_at,
            completed_at=completed_at,
        )
        checks.extend(c for c in result["checks"] if c["section"] != "configuration")
    if any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        from .desired_route_forwarding import checks as forwarding_checks
        from .desired_route_fabric import checks as fabric_checks
        from .desired_route_protection import checks as protection_checks
        from .health.route_leak_sources import load as load_route_sources
        from .qualification import QualificationError

        fabric_hosts = set(candidate.get("devices", {}))
        fabric_before = {}
        if fabric_hosts == set(before["hosts"]) == set(after["hosts"]):
            try:
                fabric_before = pinned_running_config_bodies(
                    before, sorted(fabric_hosts), snapshot_path=before_path
                )
            except QualificationError:
                # Missing/tampered observation data cannot become an empty Fabric.
                fabric_before = {}
            for host in sorted(fabric_hosts):
                if host not in route_bundles:
                    route_bundles[host] = (
                        load_route_sources(before, before_path, host),
                        load_route_sources(after, after_path, host),
                    )
        from .lab_route_coverage import RtTrialCandidate
        if isinstance(candidate, RtTrialCandidate):
            from .lab_route_rt_evidence import proofs
            for host, (_, bundle) in route_bundles.items():
                bundle["rt_proofs"] = proofs(after, after_path, host, bundle)
        checks.extend(
            fabric_checks(
                candidate,
                fabric_before,
                {h: v[0] for h, v in route_bundles.items()},
                {h: v[1] for h, v in route_bundles.items()},
                rollback=phase == "rollback",
            )
        )
        from .lab_a10_origin import evidence as origin_evidence
        before_bundles = {h: v[0] for h, v in route_bundles.items()}
        checks.extend(
            protection_checks(
                candidate,
                fabric_before,
                before_bundles,
                {h: v[1] for h, v in route_bundles.items()},
                rollback=phase == "rollback",
                origin_proofs=origin_evidence(candidate, before, before_path, before_bundles) if phase == "after" else None,
            )
        )
        checks.extend(forwarding_checks(
            candidate, after, after_path, forwarding_verification,
            bundles={h: v[1] for h, v in route_bundles.items()},
        ))
        if forwarding_verification and forwarding_verification.get("communication_plan"):
            from .desired_route_communication import checks as communication_checks
            from .desired_route_forwarding import validate as validate_forwarding
            validate_forwarding(candidate, forwarding_verification)
            checks = [c for c in checks if c["check_id"] != "desired_route_leak_communication"]
            route_verified = all(c["result"] in {"PASS", "NOT_APPLICABLE"} for c in checks
                if c["check_id"] != "desired_route_leak_convergence")
            checks.extend(communication_checks(after, after_path, forwarding_verification,
                completed_at=completed_at, route_verified=route_verified))
    for host in hosts:
        if not any(c["host"] == host and c["section"] == "impact" for c in checks):
            checks.extend(_impact_checks(before, after, host))
    return overlay_health_result(before["change_id"], checks, started_at, completed_at)


def overlay_health_result(change_id, checks, started_at, completed_at):
    status = _result(checks)
    result = dict(
        schema_version=1,
        change_id=change_id,
        source="declared",
        started_at=started_at.isoformat(),
        completed_at=completed_at.isoformat(),
        result="VERIFIED" if status in {"PASS", "NOT_APPLICABLE"} else status,
        sections={
            s: _result([c for c in checks if c["section"] == s])
            for s in ("configuration", "operational", "impact")
        },
        counts={
            s.lower(): sum(c["result"] == s for c in checks)
            for s in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE", "PLAN_ERROR")
        },
        checks=checks,
        warnings=[],
        conflicts=[],
        convergence=None,
    )
    validate_document(result, kind="OverlayHealthResult")
    return result


def add_safety_checks(health, desired_health):
    """Preserve the common result and add non-waivable desired safety checks."""
    from .health.evaluator import _counts, _overall, RESULT_ORDER

    original = health["result"]
    for check in desired_health["checks"]:
        if check["section"] not in {"configuration", "operational"}:
            continue
        health["checks"].append(
            dict(
                check_id=check["check_id"],
                profile="nxos-route-leak",
                host=check["host"],
                resource=check["resource"],
                result=check["result"],
                message=check["message"],
                evidence=check["evidence"],
                classification=(
                    "normal"
                    if check["result"] in {"PASS", "NOT_APPLICABLE"}
                    else "collection_error"
                    if check["result"] == "UNKNOWN"
                    else "unexpected_change"
                ),
            )
        )
    health["counts"] = _counts(health["checks"])
    health["result"] = max(
        original, _overall(health["checks"]), key=RESULT_ORDER.__getitem__
    )
    validate_document(health, kind="HealthResult")
