"""Verify retained collector evidence before read-only lab scope assessment."""

from .health.commands import normalize_command
from .health.parsers import parse_nxos_command
from .health.route_leak_sources import _read_source, load_config
from .lab_scope_dependencies import trunk_projection
from .lab_validation_scope import assess, assess_comparison, validate_contract, validate_references
from .qualification import _normalized_running_config
from .schema import canonical_sha256

COMMANDS = {
    "bgp_ipv4_summary": "show bgp ipv4 unicast summary vrf all",
    "bgp_ipv6_summary": "show bgp ipv6 unicast summary vrf all",
    "interface_status": "show interface status",
    "interface_detail": "show interface",
}


def _matches(actual, expected):
    # Commands merge at the common level, except the two BGP AF containers.
    # Do not allow extra canonical peers/ports absent from the source table.
    for key, value in expected.items():
        if key == "routing_neighbors":
            if any(actual.get(key, {}).get(af) != rows for af, rows in value.items()):
                return False
        elif actual.get(key) != value:
            return False
    return True


def verify_sources(snapshot, snapshot_path, references, dependency_request):
    """Read no unpinned live input and never modify evidence/current pointers."""
    if set(dependency_request) != {"unchanged_hosts", "boundaries", "trial_vlans", "trial_vrfs"}:
        raise ValueError("invalid dependency request")
    if not dependency_request["trial_vlans"] or not dependency_request["trial_vrfs"]:
        raise ValueError("trial scope is required")
    if any(type(v) is not int or not 1 <= v <= 4094 for v in dependency_request["trial_vlans"]):
        raise ValueError("invalid trial VLAN")
    ref_hosts = {r["host"] for r in references}
    if set(dependency_request["unchanged_hosts"]) != ref_hosts:
        raise ValueError("all referenced hosts must have unchanged Config")
    if not ref_hosts <= set(dependency_request["boundaries"]):
        raise ValueError("boundary evidence is missing")
    bodies, verified = {}, {}
    for host in snapshot["hosts"]:
        body, _ = load_config(snapshot, snapshot_path, host)
        common, _ = parse_nxos_command("running_config", body)
        if not _matches(snapshot["hosts"][host]["common"], common):
            raise ValueError("Config and canonical common fields disagree")
        bodies[host] = body
        verified[host] = {"running_config": canonical_sha256(snapshot["hosts"][host]["sources"]["running_config"])}
    dependencies = dict(request=dependency_request, unchanged_hosts={}, boundaries={})
    for host in ref_hosts:
        config = snapshot["hosts"][host]["profiles"]["nxos-overlay"]["config"]
        if (config.get("nve", {}).get("configured") is not False
                or set(config.get("vrfs", {})) & set(dependency_request["trial_vrfs"])):
            raise ValueError("reference host has NVE or a trial VRF")
        dependencies["unchanged_hosts"][host] = canonical_sha256(_normalized_running_config(bodies[host]))
    for host, names in dependency_request["boundaries"].items():
        if not names or host not in bodies:
            raise ValueError("boundary host or interfaces are missing")
        dependencies["boundaries"][host] = trunk_projection(bodies[host], names, dependency_request["trial_vlans"])
    for ref in references:
        host = ref["host"]
        commands = ["interface_status", "interface_detail"] if ref["check_id"] == "interface_health" else [
            "bgp_" + af + "_summary" for af in sorted({r["af"] for r in ref["neighbors"]})
        ]
        for command in commands:
            if command in verified[host]:
                continue
            source = snapshot["hosts"][host]["sources"][command]
            if source.get("parse_status") != "parsed" or source.get("partial_records"):
                raise ValueError("reference source is not completely parsed")
            expected_command = COMMANDS[command]
            output, _ = _read_source(source, snapshot_path, host, lambda text: (
                {"command_id": command} if normalize_command(text) == expected_command else None
            ))
            common, _ = parse_nxos_command(command, output)
            if command == "interface_detail":
                for detail in common["interface_details"].values():
                    detail["line_start"] += source["output_start_line"] - 1
                    detail["line_end"] += source["output_start_line"] - 1
            if not _matches(snapshot["hosts"][host]["common"], common):
                raise ValueError("reference source and canonical observation disagree")
            verified[host][command] = canonical_sha256(source)
    return dependencies, verified


def review_retained(snapshot, health, snapshot_path, contract, context, dependency_request):
    """Assess retained evidence through the source verifier, without granting access.

    A consumer must not replace this verification with caller-supplied booleans
    or hashes. Context (especially live endpoint binding) remains a separate
    managed admission obligation; this API only produces review evidence.
    """
    validate_contract(contract, context)
    dependencies, sources = verify_sources(
        snapshot, snapshot_path, contract["references"], dependency_request)
    report = assess(snapshot, health, contract, context,
                    dependency_sha256=canonical_sha256(dependencies), verified_sources=sources)
    return dict(assessment=report, dependencies=dependencies, verified_sources=sources)


def review_retained_comparison(before, after, comparison, contract, context, dependency_request):
    """Read both immutable phases; each is (snapshot, health, snapshot_path)."""
    old = review_retained(*before, contract, context, dependency_request)
    new = review_retained(*after, contract, context, dependency_request)
    # assess_comparison revalidates the observations with exactly the metadata
    # covered by source verification above. It cannot reuse a previous receipt.
    report = assess_comparison(
        before[0], before[1], after[0], after[1], comparison, contract, context,
        before_dependencies=canonical_sha256(old["dependencies"]),
        after_dependencies=canonical_sha256(new["dependencies"]),
        before_sources=old["verified_sources"], after_sources=new["verified_sources"])
    return dict(assessment=report, before=old, after=new)


def plan_evidence(*, scope, candidate, review, snapshot, snapshot_path, health, inventory_hash,
                  bindings, lab_id, actor, reason):
    """Build a review-only receipt from this Operation, never from a previous receipt."""
    from .desired_state import fail

    communication = review.get("forwarding_verification", {}).get("communication_plan")
    if (not communication or not isinstance(scope, dict)
            or set(scope) != {"references", "boundaries"} or not isinstance(scope["boundaries"], dict)
            or not all(isinstance(names, list) and all(isinstance(n, str) for n in names)
                       for names in scope["boundaries"].values())):
        fail("ラボ依存確認には参考項目・境界ポート・承認対象の通信端点が必要です。", "DESIRED_INCOMPLETE")
    measured = review.get("lab_measured_endpoints")
    if measured != {name: ep["binding_sha256"] for name, ep in communication["endpoints"].items()}:
        fail("全試験端点の実測が必要です。", "DESIRED_INCOMPLETE")
    context = dict(candidate_sha256=candidate["candidate_hash"], inventory_sha256=inventory_hash,
                   devices=candidate["devices"], targets=sorted(review["devices"]),
                   endpoint_binding_sha256=canonical_sha256(measured))
    for side in ("forward", "rollback"):
        context[side + "_sha256"] = canonical_sha256({
            h: v[side + "_config"] for h, v in review["devices"].items()})
    contract = dict(schema_version=1, lab_id=lab_id, change_id=snapshot["change_id"],
                    context_sha256=canonical_sha256(context), profile_sha256=snapshot["profile_sha256"],
                    reviewed_by=actor, reason=reason, references=scope["references"])
    try:
        validate_references(contract["references"], context)
        request = dict(unchanged_hosts=sorted({r["host"] for r in scope["references"]}),
                       boundaries=scope["boundaries"],
                       trial_vlans=sorted({v["vlan_id"] for v in bindings.values()}),
                       trial_vrfs=sorted({ep["vrf"] for ep in communication["endpoints"].values()}))
        dependencies, verified = verify_sources(snapshot, snapshot_path, scope["references"], request)
        contract["dependency_sha256"] = canonical_sha256(dependencies)
        assessment = assess(snapshot, health, contract, context, dependency_sha256=contract["dependency_sha256"],
                            verified_sources=verified)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        fail(f"ラボ依存確認の原本・参考範囲を確認してください。{exc}", "DESIRED_INCOMPLETE")
    if assessment["problems"]:
        fail("参考候補の範囲外または根拠不足です。ラボ依存確認をやり直してください。", "DESIRED_INCOMPLETE")
    return dict(context=context, contract=contract, dependencies=dependencies,
                verified_sources=verified, assessment=assessment)



def recheck_plan_evidence(receipt, snapshot, health, snapshot_path):
    """Verify the original scope report against the immutable Before inputs."""
    from .desired_state import fail
    try:
        report = review_retained(snapshot, health, snapshot_path, receipt["contract"], receipt["context"],
                                 receipt["dependencies"]["request"])
    except (ValueError, KeyError, OSError, TypeError) as exc:
        fail(f"計画のラボ依存確認を原本から再検証できません。{exc}", "DESIRED_INCOMPLETE")
    if any(receipt.get(k) != value for k, value in report.items()):
        fail("計画時のラボ依存確認と作業 Before が一致しません。", "DESIRED_STALE")
