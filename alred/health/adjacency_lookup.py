"""Resolve a specific observed adjacency without inferring packet delivery."""

from ipaddress import ip_address

from ..route_diff.domain import canonical_interface
from ..schema import validate_document


def lookup(documents, *, vrf, address, interface, interface_vrfs):
    """Inputs must be pinned to one host/collection by the source loader.

    interface_vrfs comes from that same generation's Config, not a live
    inventory or a saved Config fallback. Missing IPv4 VRF columns remain
    unresolved unless the outgoing interface has one explicit Config binding.
    """
    destination = ip_address(address)
    interface = canonical_interface(interface)
    if not vrf or not isinstance(interface_vrfs, dict):
        raise ValueError("explicit VRF and fixed interface mapping required")
    af = f"ipv{destination.version}"
    tables = []
    for document in documents:
        validate_document(document, kind="RouteAdjacencyEvidence")
        if document["af"] == af:
            tables.append(document)
    base = dict(vrf=vrf, address=str(destination), interface=interface, entries=[])
    if len(tables) != 1:
        return dict(base, status="UNKNOWN", reason="missing_or_ambiguous_scope")
    mapping = {}
    for name, value in interface_vrfs.items():
        key = canonical_interface(name).casefold()
        if key in mapping and mapping[key] != value:
            return dict(base, status="UNKNOWN", reason="ambiguous_interface_vrf")
        mapping[key] = value
    bound = mapping.get(interface.casefold())
    if not isinstance(bound, str) or not bound or bound == "UNKNOWN":
        return dict(base, status="UNKNOWN", reason="interface_vrf_unresolved")
    if bound != vrf:
        return dict(base, status="UNKNOWN", reason="different_interface_vrf")
    selected = []
    for entry in tables[0]["entries"]:
        if (
            entry["address"] != str(destination)
            or entry["interface"].casefold() != interface.casefold()
        ):
            continue
        if entry["vrf"] is not None and entry["vrf"] != bound:
            return dict(
                base, status="UNKNOWN", reason="config_and_neighbor_vrf_disagree"
            )
        selected.append(entry)
    if len(selected) > 1:
        return dict(base, status="UNKNOWN", reason="ambiguous_adjacency")
    return dict(
        base,
        entries=selected,
        status="OBSERVED" if selected else "NO_MATCH",
        reason="exact_address_interface_vrf" if selected else "adjacency_not_observed",
    )
