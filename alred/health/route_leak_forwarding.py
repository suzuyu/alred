"""Plan-fixed FIB/adjacency checks; never infer successful packet delivery.

The caller binds all inputs to one host and immutable collection generation.
Targets are Operation verification inputs, not desired-state resource fields.
NVE uses pinned peer and direct underlay evidence. Unsupported recursion remains
explicit UNKNOWN. Direct paths use the existing lookups.
"""

from ipaddress import ip_address

from ..route_diff.domain import canonical_interface
from ..schema import validate_document
from .adjacency_lookup import lookup as adjacency_lookup
from .forwarding_lookup import lookup as forwarding_lookup


def _interface(value):
    return (
        value.casefold()
        if value == "sup-eth1"
        else canonical_interface(value).casefold()
    )


def _key(path):
    return (
        path["action"],
        _interface(path["interface"]),
        path["next_hop"],
        path["vni"],
    )


def validate_target(target):
    """Reject absent or contradictory inputs before an execution plan is sealed."""
    validate_document(target, kind="RouteLeakForwardingTarget")
    destination = ip_address(target["address"])
    if (
        target["address"] != str(destination)
        or target["af"] != f"ipv{destination.version}"
        or destination.is_unspecified
        or destination.is_multicast
        or destination.is_link_local
        or getattr(destination, "scope_id", None)
        or any(type(m) is not int for m in target["modules"])
    ):
        raise ValueError("a canonical, unicast route-leak destination IP is required")
    expected = target["expectation"]
    if bool(target["paths"]) != (expected != "no_route"):
        raise ValueError("explicit expected forwarding paths are required")
    seen = set()
    for path in target["paths"]:
        key = _key(path)
        if key in seen:
            raise ValueError("duplicate or ambiguous expected path")
        seen.add(key)
        if (
            expected == "forward"
            and path["action"] not in {"attached", "next_hop"}
            or expected in {"drop", "receive"}
            and path["action"] != expected
        ):
            raise ValueError("path action disagrees with expectation")
        if path["action"] == "next_hop":
            if path["next_hop"] is None:
                raise ValueError("next-hop IP is required")
            address = ip_address(path["next_hop"])
            if (
                str(address) != path["next_hop"]
                or address.is_unspecified
                or address.is_multicast
                or getattr(address, "scope_id", None)
            ):
                raise ValueError("invalid next-hop IP")
            if not key[1].startswith("nve") and address.version != destination.version:
                raise ValueError("direct next-hop AF mismatch")
        elif path["next_hop"] is not None:
            raise ValueError("only next_hop actions have a next-hop IP")
        if path["vni"] is not None and (
            path["action"] != "next_hop" or not key[1].startswith("nve")
        ):
            raise ValueError("VNI belongs only to an NVE next-hop")
        if path["action"] in {"attached", "next_hop"}:
            if not path["resolution_vrf"]:
                raise ValueError("explicit resolution VRF is required")
        elif path["resolution_vrf"] is not None:
            raise ValueError("local/drop actions do not resolve a neighbor")
        extensions = {"nve_vrf", "underlay_paths"} & set(path)
        if extensions:
            if extensions != {"nve_vrf", "underlay_paths"} or not key[1].startswith("nve") or path["vni"] is None:
                raise ValueError("NVE VRF and underlay paths must be fixed together")
            underlay = _underlay_target(target, path)
            if any(not _interface(p["interface"]).startswith(("vlan", "ethernet", "port-channel"))
                   for p in underlay["paths"]):
                raise ValueError("only direct physical underlay paths are supported")
            validate_target(underlay)
    return target


def _underlay_target(target, path):
    return dict(schema_version=1, host=target["host"], vrf=path["resolution_vrf"],
        af=f"ipv{ip_address(path['next_hop']).version}", address=path["next_hop"],
        modules=target["modules"], expectation="forward", paths=[dict(p, vni=None,
            resolution_vrf=path["resolution_vrf"]) for p in path["underlay_paths"]])


def _nve_check(target, path, nve, forwarding, adjacency, interface_vrfs):
    if not nve or not path.get("underlay_paths") or not path.get("nve_vrf"):
        return "UNKNOWN", "nve_peer_underlay_unverified", {}
    interface = nve["nve_interface"]
    peer = nve["nve_peers"]["peers"].get(path["next_hop"])
    vni = nve["nve_vnis"]["vnis"].get(str(path["vni"]))
    proof = dict(interface=interface, peer=peer, vni=vni, sources=nve["sources"])
    if not peer or not vni:
        return "FAIL", "nve_peer_or_vni_missing", proof
    if any(_interface(row[k]) != _interface(path["interface"]) for row, k in
           ((interface, "name"), (peer, "interface"), (vni, "interface"))):
        return "FAIL", "nve_interface_mismatch", proof
    if any(row["state"].lower() != "up" for row in (interface, peer, vni)):
        return "FAIL", "nve_not_up", proof
    if interface["encapsulation"].lower() != "vxlan" or vni["type"] != "L3" or vni["context"] != path["nve_vrf"]:
        return "FAIL", "nve_vni_context_mismatch", proof
    source = _interface(interface["source_interface"])
    matching = [value for name, value in interface_vrfs.items() if _interface(name) == source]
    if len(matching) != 1 or matching[0] != path["resolution_vrf"]:
        return "UNKNOWN", "nve_underlay_vrf_unverified", proof
    underlay = assess(_underlay_target(target, path), forwarding=forwarding,
        adjacency=adjacency, interface_vrfs=interface_vrfs)
    proof["underlay"] = underlay
    return underlay["result"], "nve_and_underlay_observed" if underlay["result"] == "PASS" else "nve_underlay_unverified", proof


def assess(target, *, forwarding, adjacency, interface_vrfs, nve=None):
    """Check every required module/path, preserving raw evidence coordinates."""
    validate_target(target)
    expected_paths = {_key(p): p for p in target["paths"]}
    findings = []

    def emit(result, reason, evidence):
        findings.append(dict(result=result, reason=reason, evidence=evidence))

    for observed in forwarding_lookup(
        forwarding,
        vrf=target["vrf"],
        address=target["address"],
        modules=target["modules"],
    ):
        if observed["status"] == "UNKNOWN":
            emit("UNKNOWN", observed["reason"], observed)
            continue
        if observed["status"] == "NO_MATCH":
            emit(
                "PASS" if target["expectation"] == "no_route" else "FAIL",
                "no_matching_route",
                observed,
            )
            continue
        if target["expectation"] == "no_route":
            emit("FAIL", "unexpected_route", observed)
            continue
        entry = observed["entries"][0]
        if entry["partial_install"] is True:
            emit("FAIL", "partial_install", observed)
            continue
        actual_paths = {_key(p) for p in entry["paths"]}
        if len(actual_paths) != len(entry["paths"]):
            emit("UNKNOWN", "duplicate_observed_paths", observed)
            continue
        if actual_paths != set(expected_paths):
            emit("FAIL", "forwarding_paths_changed", observed)
            continue
        for path in entry["paths"]:
            expected = expected_paths[_key(path)]
            proof = dict(forwarding=observed, path=path)
            if path["action"] in {"drop", "receive"}:
                emit("PASS", "expected_" + path["action"], proof)
                continue
            if _interface(path["interface"]).startswith("nve"):
                result, reason, nve_proof = _nve_check(target, expected, nve, forwarding, adjacency, interface_vrfs)
                proof["nve"] = nve_proof
                emit(result, reason, proof)
                continue
            if not _interface(path["interface"]).startswith(
                ("vlan", "ethernet", "port-channel")
            ):
                emit("UNKNOWN", "recursive_or_unsupported_interface", proof)
                continue
            neighbor = adjacency_lookup(
                adjacency,
                vrf=expected["resolution_vrf"],
                address=path["next_hop"] or target["address"],
                interface=path["interface"],
                interface_vrfs=interface_vrfs,
            )
            proof["adjacency"] = neighbor
            if neighbor["status"] != "OBSERVED":
                emit("UNKNOWN", neighbor["reason"], proof)
                continue
            row = neighbor["entries"][0]
            if row["resolution"] != "resolved" or not row["mac"]:
                emit("FAIL", "adjacency_incomplete", proof)
            elif "D" in row["flags"]:
                emit("FAIL", "drop_adjacency", proof)
            else:
                emit("PASS", "fib_and_adjacency_observed", proof)
    # A confirmed unsafe path is never hidden by a missing second module.
    result = next(
        (
            s
            for s in ("FAIL", "UNKNOWN", "PASS")
            if any(f["result"] == s for f in findings)
        ),
        "UNKNOWN",
    )
    return dict(
        result=result,
        host=target["host"],
        vrf=target["vrf"],
        af=target["af"],
        address=target["address"],
        findings=findings,
        communication="NOT_TESTED",
    )
