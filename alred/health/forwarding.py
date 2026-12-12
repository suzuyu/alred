"""Strict NX-OS forwarding-table observations; no reachability inference."""

import ipaddress
import re

from ..route_diff.domain import canonical_interface
from ..schema import validate_document

VERSION = "1.0"
COMMANDS = {
    "forwarding_ipv4_all_vrfs": "show forwarding route vrf all",
    "forwarding_ipv6_all_vrfs": "show forwarding ipv6 route vrf all",
}


class ForwardingParseError(ValueError):
    pass


def offset_lines(document, offset):
    """Convert command-local line numbers to immutable raw-file coordinates."""
    for entry in document["entries"]:
        entry["line_start"] += offset
        entry["line_end"] += offset
        for path in entry["paths"]:
            path["line"] += offset


def parse(text, af):
    if af not in {"ipv4", "ipv6"}:
        raise ForwardingParseError("unsupported forwarding AF")
    if not text.strip() or re.search(r"(?im)^\s*(?:%|ERROR:)|--More--|\x1b", text):
        raise ForwardingParseError("empty or failed forwarding output")
    scopes, entries = [], []
    module = scope = entry = None
    scope_keys, prefix_keys = set(), set()
    empty_scopes = set()

    def finish():
        if entry is not None and not entry["paths"]:
            raise ForwardingParseError("forwarding prefix has no path")

    def path(line, number):
        if entry is None:
            raise ForwardingParseError("forwarding path without prefix")
        fields = line.replace(",", " ").split()
        if len(fields) not in {2, 4}:
            raise ForwardingParseError("unknown forwarding path columns")
        action, raw_interface = fields[:2]
        nexthop = None
        if action in {"Receive", "Attached", "Drop"}:
            action = action.lower()
        else:
            try:
                nexthop = str(ipaddress.ip_address(action))
            except ValueError as exc:
                raise ForwardingParseError("unknown forwarding action") from exc
            action = "next_hop"
        if raw_interface == "sup-eth1" and action == "receive":
            interface = raw_interface
        else:
            try:
                interface = canonical_interface(raw_interface)
            except ValueError as exc:
                raise ForwardingParseError("unknown forwarding interface") from exc
        vni = None
        if len(fields) == 4:
            if fields[2] != "vni:" or not fields[3].isdigit():
                raise ForwardingParseError("unknown forwarding attributes")
            vni = int(fields[3])
            if (
                not 1 <= vni <= 16777215
                or action != "next_hop"
                or not interface.lower().startswith("nve")
            ):
                raise ForwardingParseError("invalid forwarding VNI")
        value = dict(
            action=action, next_hop=nexthop, interface=interface, vni=vni, line=number
        )
        if any(
            {k: v for k, v in p.items() if k != "line"}
            == {k: v for k, v in value.items() if k != "line"}
            for p in entry["paths"]
        ):
            raise ForwardingParseError("duplicate forwarding path")
        entry["paths"].append(value)
        entry["line_end"] = number

    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or re.fullmatch(r"[=+\-]+", line):
            continue
        if match := re.fullmatch(r"slot\s+(\d+)", line):
            finish()
            module = int(match[1])
            if module < 1:
                raise ForwardingParseError("invalid forwarding module")
            scope = entry = None
            continue
        if match := re.fullmatch(r"(IPv[46]) routes for table (\S+)/base", line):
            finish()
            if module is None or match[1].lower() != af:
                raise ForwardingParseError("forwarding module/AF mismatch")
            scope = dict(module=module, vrf=match[2], af=af, table="base")
            key = (module, match[2], af)
            if key in scope_keys:
                raise ForwardingParseError("duplicate forwarding scope")
            scope_keys.add(key)
            scopes.append(scope)
            entry = None
            continue
        if scope is None:
            raise ForwardingParseError("forwarding data without scope")
        key = (scope["module"], scope["vrf"], af)
        if line == "No routes":
            if entry is not None or key in empty_scopes:
                raise ForwardingParseError("contradictory empty forwarding table")
            empty_scopes.add(key)
            continue
        if line.startswith("Prefix"):
            if af != "ipv4" or [v.strip() for v in line.split("|")] != [
                "Prefix",
                "Next-hop",
                "Interface",
                "Labels",
                "Partial Install",
            ]:
                raise ForwardingParseError("unknown forwarding header")
            continue
        if match := re.fullmatch(r"Partial Install: (Yes|No)", line):
            if entry is None or entry["partial_install"] is not None:
                raise ForwardingParseError("ambiguous partial-install flag")
            entry["partial_install"] = match[1] == "Yes"
            entry["line_end"] = number
            continue
        first, *rest = line.split(maxsplit=1)
        try:
            network = (
                ipaddress.ip_network(first.removeprefix("*"), strict=True)
                if "/" in first
                else None
            )
        except ValueError as exc:
            raise ForwardingParseError("invalid forwarding prefix") from exc
        if network is not None:
            finish()
            if network.version != int(af[-1]) or key in empty_scopes:
                raise ForwardingParseError("forwarding prefix AF/empty-table mismatch")
            prefix = str(network)
            if (*key, prefix) in prefix_keys:
                raise ForwardingParseError("duplicate forwarding prefix")
            prefix_keys.add((*key, prefix))
            entry = dict(
                scope,
                prefix=prefix,
                marked=first.startswith("*"),
                partial_install=None,
                paths=[],
                line_start=number,
                line_end=number,
            )
            entries.append(entry)
            if rest:
                if af != "ipv4":
                    raise ForwardingParseError("unknown inline IPv6 forwarding row")
                path(rest[0], number)
        else:
            path(line, number)
    finish()
    if not scopes or scope_keys - {k[:3] for k in prefix_keys} - empty_scopes:
        raise ForwardingParseError(
            "forwarding scope is empty without explicit evidence"
        )
    result = dict(
        schema_version=1, parser_version=VERSION, scopes=scopes, entries=entries
    )
    validate_document(result, kind="RouteForwardingEvidence")
    return result
