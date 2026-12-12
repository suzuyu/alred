"""Per-destination FIB evidence lookup, never a reachability verdict."""

from ipaddress import ip_address, ip_network

from ..schema import validate_document


def lookup(documents, *, vrf, address, modules):
    """Caller supplies trusted documents and plan-fixed required modules.

    Missing scope is UNKNOWN; an explicit empty table has no matching route.
    Exact RIB-prefix equality is deliberately not required. Callers still need
    intended-path, adjacency, recursive next-hop and optional probe checks.
    """
    destination = ip_address(address)
    if not vrf or not modules or any(type(m) is not int or m < 1 for m in modules):
        raise ValueError("explicit VRF and required forwarding modules are required")
    if len(set(modules)) != len(modules):
        raise ValueError("duplicate required forwarding module")
    family = f"ipv{destination.version}"
    tables = {}
    for document in documents:
        validate_document(document, kind="RouteForwardingEvidence")
        for scope in document["scopes"]:
            key = (scope["module"], scope["vrf"], scope["af"], scope["table"])
            tables.setdefault(key, []).append(
                [
                    entry
                    for entry in document["entries"]
                    if all(entry[k] == scope[k] for k in scope)
                ]
            )
    output = []
    for module in sorted(modules):
        table = tables.get((module, vrf, family, "base"), [])
        item = dict(
            module=module, vrf=vrf, af=family, address=str(destination), entries=[]
        )
        if len(table) != 1:
            output.append(
                dict(item, status="UNKNOWN", reason="missing_or_ambiguous_scope")
            )
            continue
        selected = [e for e in table[0] if destination in ip_network(e["prefix"])]
        if not selected:
            output.append(dict(item, status="NO_MATCH", reason="no_matching_prefix"))
            continue
        length = max(ip_network(e["prefix"]).prefixlen for e in selected)
        item["entries"] = [
            e for e in selected if ip_network(e["prefix"]).prefixlen == length
        ]
        if len(item["entries"]) != 1:
            output.append(
                dict(item, status="UNKNOWN", reason="ambiguous_longest_match")
            )
        else:
            output.append(dict(item, status="OBSERVED", reason="longest_prefix_match"))
    return output
