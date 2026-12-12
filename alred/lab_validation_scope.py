"""Read-only, exact-observation lab scope assessment. Never authorizes apply.

Raw HealthResult is retained, including its counts and UNKNOWN classification.
Only the three explicitly supported baseline checks can be reference candidates.
"""

from datetime import datetime
import ipaddress

from .health.completeness import unresolved_profiles
from .health.evaluator import (
    _configured_bgp_neighbors,
    _evaluate_bgp_dynamic_neighbors,
    _evaluate_bgp_ipv4,
    _evaluate_interfaces,
)
from .health.interface_state import interface_state_view, physical_interface_identity
from .schema import canonical_sha256, validate_document

VERSION = 1
CHECKS = {
    "bgp_ipv4_health": _evaluate_bgp_ipv4,
    "bgp_dynamic_neighbor_health": _evaluate_bgp_dynamic_neighbors,
    "interface_health": _evaluate_interfaces,
}
CONTEXT_KEYS = {
    "candidate_sha256", "forward_sha256", "rollback_sha256", "inventory_sha256",
    "devices", "targets", "endpoint_binding_sha256",
}


def _context(context):
    if not isinstance(context, dict) or set(context) != CONTEXT_KEYS:
        raise ValueError("incomplete lab execution context")
    if (not isinstance(context["devices"], dict) or not context["devices"]
            or not isinstance(context["targets"], list) or not context["targets"]
            or any(not isinstance(h, str) or not h for h in [*context["devices"], *context["targets"]])
            or len(set(context["targets"])) != len(context["targets"])):
        raise ValueError("empty lab execution scope")
    if not set(context["targets"]) < set(context["devices"]):
        raise ValueError("lab requires distinct target and observation devices")
    ids = list(context["devices"].values())
    if any(not isinstance(v, str) or not v for v in ids) or len(set(ids)) != len(ids):
        raise ValueError("invalid device identity mapping")
    import re
    for key in CONTEXT_KEYS - {"devices", "targets"}:
        if not isinstance(context[key], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", context[key]):
            raise ValueError("missing fixed context hash")


def validate_contract(contract, context):
    _context(context)
    if not isinstance(contract, dict) or set(contract) != {
        "schema_version", "lab_id", "change_id", "context_sha256", "profile_sha256",
        "reviewed_by", "reason", "references", "dependency_sha256",
    } or type(contract["schema_version"]) is not int or contract["schema_version"] != VERSION:
        raise ValueError("unsupported lab scope contract")
    import re
    if any(not isinstance(contract[k], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", contract[k])
           for k in ("context_sha256", "profile_sha256", "dependency_sha256")):
        raise ValueError("invalid scope binding hash")
    if any(not isinstance(contract[k], str) or not contract[k].strip()
           for k in ("lab_id", "change_id", "reviewed_by", "reason")):
        raise ValueError("lab identity and review reason are required")
    if contract["context_sha256"] != canonical_sha256(context):
        raise ValueError("lab execution context changed")
    validate_references(contract["references"], context)


def validate_references(refs, context):
    if not isinstance(refs, list) or not refs:
        raise ValueError("explicit reference items are required")
    keys = set()
    for ref in refs:
        if not isinstance(ref, dict) or ref.get("check_id") not in CHECKS:
            raise ValueError("unsupported lab reference check")
        key = (ref.get("host"), ref["check_id"])
        if key in keys or key[0] not in context["devices"] or key[0] in context["targets"]:
            raise ValueError("duplicate, unknown or mutation-target reference")
        keys.add(key)
        scope_key = "interfaces" if ref["check_id"] == "interface_health" else "neighbors"
        if set(ref) != {"host", "device_id", "check_id", scope_key}:
            raise ValueError("unknown reference selector")
        if ref["device_id"] != context["devices"][ref["host"]] or not ref[scope_key]:
            raise ValueError("missing reference identity or resource scope")
        if scope_key == "interfaces":
            from .health.interface_state import physical_interface_identity
            if not isinstance(ref[scope_key], list) or any(
                not isinstance(n, str) or physical_interface_identity(n) != n for n in ref[scope_key]
            ) or len(set(ref[scope_key])) != len(ref[scope_key]):
                raise ValueError("invalid reference interfaces")
        else:
            if not isinstance(ref[scope_key], list):
                raise ValueError("invalid neighbor selector")
            seen = set()
            for row in ref[scope_key]:
                if not isinstance(row, dict) or set(row) != {"local_as", "vrf", "address", "af"}:
                    raise ValueError("invalid neighbor identity")
                net = ipaddress.ip_network(row["address"], strict=True)
                if row["af"] != ("ipv4" if net.version == 4 else "ipv6") or not row["vrf"] or not row["local_as"]:
                    raise ValueError("invalid neighbor family")
                if ("/" in row["address"]) != (ref["check_id"] == "bgp_dynamic_neighbor_health"):
                    raise ValueError("static peer and dynamic range must be distinct")
                ident = canonical_sha256(row)
                if ident in seen:
                    raise ValueError("duplicate neighbor selector")
                seen.add(ident)


def _time(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError("observation timestamp requires timezone")
    return value


def _reference(snapshot, check, selector):
    host, ident = check["host"], check["check_id"]
    if check["profile"] != "network-baseline-nxos":
        raise ValueError("only baseline observations can be reference candidates")
    record = snapshot["hosts"][host]
    regenerated = CHECKS[ident](snapshot, host, dict(id=ident, profile=check["profile"]), {})
    if any(regenerated.get(k) != check.get(k) for k in ("result", "classification", "resource")):
        raise ValueError("check disagrees with canonical observation")
    if ident == "interface_health":
        if check["result"] == "PASS":
            return []
        if check["result"] != "UNKNOWN":
            raise ValueError("only observed operational contradictions can be referenced")
        view = interface_state_view(record)
        conflict = view["interface_state_conflicts"]
        identities = [physical_interface_identity(n) for n in conflict]
        if (not conflict or None in identities or len(set(identities)) != len(identities)
                or not set(identities) <= set(selector["interfaces"])):
            raise ValueError("interface conflict outside reviewed scope")
        if set(conflict.values()) != {"operational state conflicts between status and detail"}:
            raise ValueError("interface identity or administrative state is uncertain")
        for name, row in view["interfaces"].items():
            if name not in conflict and (
                row.get("admin_state") not in {"up", "down"}
                or row.get("operational_state") not in {"up", "down"}
                or row["admin_state"] == "up" and row["operational_state"] == "down"
            ):
                raise ValueError("other interface anomaly must remain blocking")
        return sorted(identities)
    if check["result"] not in {"PASS", "WARN", "FAIL"} or check.get("classification") == "collection_error":
        raise ValueError("BGP collection uncertainty cannot be referenced")
    expected = selector["neighbors"]
    actual = []
    for af in ("ipv4", "ipv6"):
        if ident == "bgp_ipv4_health" and af == "ipv6":
            continue
        rows, available, unresolved = _configured_bgp_neighbors(snapshot, host, af)
        if not available or unresolved or any(row["resolution_status"] != "resolved" for row in rows):
            raise ValueError("unresolved BGP configuration")
        for row in rows:
            if row["dynamic"] == (ident == "bgp_dynamic_neighbor_health"):
                actual.append(dict(local_as=row["local_as"], vrf=row["vrf"], address=row["address"], af=af))
    if {canonical_sha256(r) for r in actual} != {canonical_sha256(r) for r in expected}:
        raise ValueError("configured BGP resource scope changed")
    return actual


def assess(snapshot, health, contract, context, *, dependency_sha256, verified_sources):
    """Source adapter supplies verified input hashes; result is review-only.

    This pure evaluator must not be used to grant execution. Admission requires
    a separate managed boundary with current reservation and approval checks.
    """
    validate_contract(contract, context)
    validate_document(snapshot, kind="HealthSnapshot")
    validate_document(health, kind="HealthResult")
    if (snapshot["change_id"] != contract["change_id"] or health["change_id"] != contract["change_id"]
            or snapshot["profile_sha256"] != contract["profile_sha256"]
            or health["profile_sha256"] != contract["profile_sha256"]
            or snapshot["phase"] != health["phase"]
            or snapshot["phase"] not in {"before", "after", "rollback"}
            or set(snapshot["hosts"]) != set(context["devices"])
            or dependency_sha256 != contract["dependency_sha256"]):
        raise ValueError("lab observation identity or dependencies changed")
    start, end = _time(health["started_at"]), _time(health["completed_at"])
    if not start <= _time(snapshot["created_at"]) <= end:
        raise ValueError("observation time is inconsistent")
    from .health.evaluator import RESULT_ORDER
    counts = {v.lower(): sum(c["result"] == v for c in health["checks"])
              for v in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE")}
    if (not health["checks"] or counts != health["counts"]
            or max((c["result"] for c in health["checks"]), key=RESULT_ORDER.get) != health["result"]
            or unresolved_profiles(health)):
        raise ValueError("health aggregation or profile coverage is incomplete")
    selectors = {(r["host"], r["check_id"]): r for r in contract["references"]}
    candidates, required, problems, seen = [], [], [], set()
    for check in health["checks"]:
        key = (check["host"], check["check_id"])
        if key in selectors:
            if key in seen:
                raise ValueError("ambiguous health check identity")
            seen.add(key)
        if check["result"] in {"PASS", "NOT_APPLICABLE"} and key not in selectors:
            continue
        item = dict(host=check["host"], check_id=check["check_id"], result=check["result"],
                    resource=check.get("resource"), check_sha256=canonical_sha256(check))
        if key not in selectors:
            required.append(item)
            continue
        try:
            commands = ["running_config"]
            if key[1] == "interface_health":
                commands += ["interface_status", "interface_detail"]
            else:
                commands += ["bgp_" + af + "_summary" for af in sorted({n["af"] for n in selectors[key]["neighbors"]})]
            for command in commands:
                source = snapshot["hosts"][key[0]]["sources"].get(command, {})
                if (source.get("status") != "success" or source.get("parse_status") != "parsed"
                        or source.get("partial_records") or not start <= _time(source.get("collected_at", "")) <= end
                        or verified_sources.get(key[0], {}).get(command) != canonical_sha256(source)):
                    raise ValueError("missing, partial, stale or unverified source")
            item["resources"] = _reference(snapshot, check, selectors[key])
            if check["result"] not in {"PASS", "NOT_APPLICABLE"}:
                candidates.append(item)
        except ValueError as exc:
            problems.append(dict(**item, reason=str(exc)))
            required.append(item)
    if seen != set(selectors):
        raise ValueError("reviewed check is missing from observation")
    return dict(schema_version=VERSION, kind="LabValidationScopeAssessment", review_only=True,
                execution_authorized=False, change_id=snapshot["change_id"], phase=snapshot["phase"],
                collection_id=snapshot["collection_id"], original_result=health["result"],
                snapshot_sha256=canonical_sha256(snapshot), health_sha256=canonical_sha256(health),
                contract_sha256=canonical_sha256(contract), dependency_sha256=dependency_sha256,
                reference_candidates=candidates, required_anomalies=required, problems=problems)


def assess_comparison(before, before_health, after, after_health, comparison, contract, context,
                      *, before_dependencies, after_dependencies, before_sources, after_sources):
    """Verify both observations; never apply a Before receipt to a comparison."""
    from .health.evaluator import _compare_bgp_ipv4, _compare_interfaces, RESULT_ORDER, compare_check_observation

    old = assess(before, before_health, contract, context,
                 dependency_sha256=before_dependencies, verified_sources=before_sources)
    new = assess(after, after_health, contract, context,
                 dependency_sha256=after_dependencies, verified_sources=after_sources)
    validate_document(comparison, kind="HealthResult")
    if (before["phase"] != "before" or after["phase"] not in {"after", "rollback"}
            or before["collection_id"] == after["collection_id"]
            or comparison["phase"] not in {"compare", "rollback"}
            or comparison["change_id"] != contract["change_id"]
            or comparison.get("profile_sha256") != contract["profile_sha256"]
            or unresolved_profiles(comparison)
            or _time(after_health["started_at"]) <= _time(before_health["completed_at"])
            or _time(after["created_at"]) < _time(before["created_at"])):
        raise ValueError("comparison identity or sequence is invalid")
    counts = {v.lower(): sum(c["result"] == v for c in comparison["checks"])
              for v in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE")}
    if (not comparison["checks"] or counts != comparison["counts"]
            or max((c["result"] for c in comparison["checks"]), key=RESULT_ORDER.get) != comparison["result"]):
        raise ValueError("comparison aggregation is invalid")
    selectors = {(r["host"], r["check_id"]): r for r in contract["references"]}
    unavailable = {(r["host"], r["check_id"]) for report in (old, new) for r in report["problems"]}
    required, candidates, seen = [], [], set()
    problems = [dict(item, phase=report["phase"])
                for report in (old, new) for item in report["problems"]]
    for check in comparison["checks"]:
        key = (check["host"], check["check_id"])
        if key in selectors:
            if key in seen:
                raise ValueError("duplicate comparison check")
            seen.add(key)
        anomaly = check["result"] not in {"PASS", "NOT_APPLICABLE"}
        if not anomaly and key not in selectors:
            continue
        item = dict(host=key[0], check_id=key[1], result=check["result"], resource=check.get("resource"),
                    check_sha256=canonical_sha256(check))
        if key not in selectors or key in unavailable:
            if anomaly:
                required.append(item)
            continue
        if check["profile"] != "network-baseline-nxos":
            problems.append(dict(**item, reason="comparison is not a baseline observation"))
            if anomaly:
                required.append(item)
            continue
        definition = dict(id=key[1], profile=check["profile"])
        if key[1] == "bgp_ipv4_health":
            expected = _compare_bgp_ipv4(before, after, key[0], definition)
            # Compare includes every observed IPv4 peer, including dynamic ones.
            permitted = [r for ref in contract["references"] if ref["host"] == key[0]
                         for r in ref.get("neighbors", []) if r["af"] == "ipv4"]
            covered = True
            for data in (before, after):
                summaries = data["hosts"][key[0]]["common"]["routing_neighbors"]["bgp_ipv4"]["vrfs"]
                for vrf, summary in summaries.items():
                    for address in summary.get("neighbors", {}):
                        covered = covered and any(
                            vrf == row["vrf"] and ipaddress.ip_address(address) in ipaddress.ip_network(row["address"])
                            for row in permitted
                        )
            if not covered:
                if anomaly:
                    required.append(item)
                problems.append(dict(**item, reason="comparison includes an unreviewed peer"))
                continue
        elif key[1] == "interface_health":
            expected = _compare_interfaces(before, after, key[0], definition, {})
            if anomaly and expected["result"] not in {"PASS", "UNKNOWN"}:
                required.append(item)
                continue
        else:
            expected = compare_check_observation(
                _evaluate_bgp_dynamic_neighbors(before, key[0], definition, {}),
                _evaluate_bgp_dynamic_neighbors(after, key[0], definition, {}), dynamic=True)
        if any(expected.get(k) != check.get(k) for k in ("result", "classification", "resource")):
            if anomaly:
                required.append(item)
            problems.append(dict(**item, reason="comparison disagrees with canonical observations"))
        elif anomaly:
            candidates.append(item)
    if seen != set(selectors):
        raise ValueError("reviewed comparison check is missing")
    return dict(schema_version=VERSION, kind="LabValidationScopeAssessment", review_only=True,
                execution_authorized=False, phase=comparison["phase"], change_id=comparison["change_id"],
                before_assessment_sha256=canonical_sha256(old), after_assessment_sha256=canonical_sha256(new),
                health_sha256=canonical_sha256(comparison), contract_sha256=canonical_sha256(contract),
                original_result=comparison["result"], reference_candidates=candidates,
                required_anomalies=required, problems=problems)
