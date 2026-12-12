"""Correlate receiver VRF paths with type-5 evidence, not with FIB success."""

from ipaddress import IPv6Address, ip_address

from ..schema import validate_document
from .route_leak_bgp import imported_prefix


def _same_next_hop(receiver, advertised, af):
    try:
        receiver_ip = ip_address(receiver)
        advertised_ip = ip_address(advertised)
    except ValueError:
        return False
    if receiver_ip == advertised_ip:
        return True
    return (
        af == "ipv6"
        and isinstance(receiver_ip, IPv6Address)
        and receiver_ip.scope_id is None
        and receiver_ip.ipv4_mapped == advertised_ip
    )


def correlate(bgp, evpn, *, receiver, source, af, prefix, rts):
    """Inputs must already be bound to one collection's raw evidence.

    All valid paths from the expected RT population are checked, including
    non-best paths. A local import and a remote EVPN import have different
    evidence requirements. EVPN presence alone is not a forbidden VRF import.
    """
    for document in [*bgp, *evpn]:
        validate_document(document, kind="RouteLeakBgpEvidence")
    entries = [
        e
        for d in bgp
        for e in d["entries"]
        if (e["vrf"], e["af"], e["prefix"], e["detail"]) == (receiver, af, prefix, True)
    ]
    if len(entries) != 1 or not rts:
        return dict(
            result="UNKNOWN", reason="receiver_detail_or_origin_missing", paths=[]
        )
    paths = [p for p in entries[0]["paths"] if p["valid"] and not p["deleted"]]
    if any(not p.get("rts_observed") for p in paths):
        return dict(result="UNKNOWN", reason="receiver_rt_attributes_missing", paths=[])
    selected = [p for p in paths if set(rts).intersection(p["rts"])]
    if not selected:
        return dict(result="UNKNOWN", reason="expected_receiver_path_missing", paths=[])
    output = []
    for path in selected:
        evidence = dict(receiver_path=path, evpn_paths=[])
        if imported_prefix(path, af) != prefix:
            output.append(
                dict(evidence, result="UNKNOWN", reason="imported_prefix_unresolved")
            )
            continue
        if path.get("source_vrf"):
            output.append(
                dict(
                    evidence,
                    result="PASS" if path["source_vrf"] == source else "FAIL",
                    reason="local_import_source_vrf",
                )
            )
            continue
        if not path.get("source_rd") or not path.get("imported_from"):
            output.append(
                dict(evidence, result="UNKNOWN", reason="import_origin_missing")
            )
            continue
        origins = [
            e
            for d in evpn
            for e in d["entries"]
            if e.get("route_type") == 5
            and e["detail"]
            and e["af"] == "evpn"
            and e["rd"] == path["source_rd"]
            and e["prefix"] == prefix
        ]
        if len(origins) != 1:
            output.append(
                dict(
                    evidence,
                    result="UNKNOWN",
                    reason="evpn_origin_missing_or_ambiguous",
                )
            )
            continue
        origin_paths = [
            p for p in origins[0]["paths"] if p["valid"] and not p["deleted"]
        ]
        matching = [
            p
            for p in origin_paths
            if p.get("rts_observed")
            and _same_next_hop(path["next_hop"], p["next_hop"], af)
            and set(rts).intersection(p["rts"], path["rts"])
        ]
        evidence["evpn_paths"] = matching
        if any(not p.get("rts_observed") for p in origin_paths):
            status, reason = "UNKNOWN", "evpn_rt_attributes_missing"
        elif matching:
            status, reason = "PASS", "same_prefix_rd_next_hop_and_rt"
        else:
            status, reason = "UNKNOWN", "evpn_path_correlation_unresolved"
        output.append(dict(evidence, result=status, reason=reason))
    result = (
        "FAIL"
        if any(p["result"] == "FAIL" for p in output)
        else "UNKNOWN"
        if any(p["result"] == "UNKNOWN" for p in output)
        else "PASS"
    )
    return dict(result=result, reason="receiver_evpn_correlation", paths=output)
