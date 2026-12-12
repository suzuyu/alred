"""Observed NX-OS all-VRF adjacency tables, without reachability inference."""

from ipaddress import ip_address
import re

from ..route_diff.domain import canonical_interface
from ..schema import validate_document

VERSION = "1.3"
VERSIONS = ("1.0", "1.1", "1.2", VERSION)
COMMANDS = {
    "arp_all_vrfs": "show ip arp vrf all",
    "ipv6_neighbor_all_vrfs": "show ipv6 neighbor vrf all",
}
FLAGS = {"*", "+", "#", "CP", "PS", "RO", "D", "G", "R", "CC"}


class AdjacencyParseError(ValueError):
    pass


def offset_lines(document, offset):
    for entry in document["entries"]:
        entry["line_start"] += offset
        entry["line_end"] += offset


def parse(text, af, *, version=VERSION):
    if (
        version not in VERSIONS
        or af not in {"ipv4", "ipv6"}
        or not text.strip()
        or re.search(r"(?im)^\s*(?:%|ERROR:)|--More--|\x1b", text)
    ):
        raise AdjacencyParseError("invalid or incomplete adjacency output")
    heading = (
        "IP ARP Table for all contexts"
        if af == "ipv4"
        else "IPv6 Adjacency Table for all VRFs"
    )
    lines = [(i, s.strip()) for i, s in enumerate(text.splitlines(), 1) if s.strip()]
    anchors = [i for i, (_, s) in enumerate(lines) if s == heading]
    if len(anchors) != 1:
        raise AdjacencyParseError("ambiguous adjacency scope")
    index = anchors[0]
    if any(
        not re.fullmatch(r"(?:Flags:\s*)?(?:\*|\+|#|CP|PS|RO|D|G|R|CC)\s+-\s+.+", s)
        for _, s in lines[:index]
    ):
        raise AdjacencyParseError("unknown adjacency preamble")
    rows = lines[index + 1 :]
    if len(rows) < 2 or not (
        total := re.fullmatch(r"Total number of entries:\s*(\d+)", rows[0][1])
    ):
        raise AdjacencyParseError("missing adjacency count/header")
    header = (
        "Address Age MAC Address Interface Flags"
        if af == "ipv4"
        else "Address Age MAC Address Pref Source Interface Mobility Flags VRF Name"
    )
    if " ".join(rows[1][1].split()) != header:
        raise AdjacencyParseError("unsupported adjacency columns")
    entries, seen = [], set()
    pending = None
    for number, line in rows[2:]:
        fields = line.split()
        first_line = number
        if pending is not None:
            first_line, address = pending
            fields.insert(0, address)
            pending = None
        if af == "ipv6" and len(fields) == 1:
            try:
                if ip_address(fields[0]).version != 6:
                    raise ValueError("wrong AF")
            except ValueError as exc:
                raise AdjacencyParseError("invalid wrapped address") from exc
            pending = (number, fields[0])
            continue
        if len(fields) < (4 if af == "ipv4" else 7):
            raise AdjacencyParseError("incomplete adjacency row")
        try:
            address = ip_address(fields[0])
            if address.version != int(af[-1]):
                raise ValueError("wrong AF")
            age, raw_mac = fields[1:3]
            fractional_age = ((version in ("1.2", "1.3") or (version == "1.1" and af == "ipv4"))
                              and re.fullmatch(r"[0-9]+\.[0-9]+", age))
            week_age = version == "1.3" and af == "ipv6" and re.fullmatch(r"[0-9]+w[0-6]d", age)
            if not fractional_age and not week_age and not re.fullmatch(r"(?:\d+:\d{2}:\d{2}|\d+d\d+h|\d+h\d+m|\d+|\-)", age):
                raise ValueError("unknown age")
            if raw_mac.casefold() == "incomplete":
                mac = None
            elif re.fullmatch(r"[0-9a-fA-F]{4}(?:\.[0-9a-fA-F]{4}){2}", raw_mac):
                value = raw_mac.replace(".", "").lower()
                mac = ":".join(value[i : i + 2] for i in range(0, 12, 2))
            else:
                raise ValueError("invalid MAC")
            preference = source = mobility = vrf = None
            if af == "ipv4":
                interface = canonical_interface(fields[3])
                flags = fields[4:]
            else:
                if not fields[3].isdigit() or not re.fullmatch(
                    r"[A-Za-z0-9_-]+", fields[4]
                ):
                    raise ValueError("invalid preference/source")
                preference, source = int(fields[3]), fields[4]
                interface, vrf = canonical_interface(fields[5]), fields[-1]
                if (
                    not re.fullmatch(r"[A-Za-z0-9_.-]+", vrf)
                    or vrf in FLAGS
                    or vrf.isdigit()
                ):
                    raise ValueError("invalid VRF")
                flags = fields[6:-1]
                if flags and flags[0].isdigit():
                    mobility, flags = int(flags[0]), flags[1:]
            if any(f not in FLAGS for f in flags) or len(set(flags)) != len(flags):
                raise ValueError("unknown or duplicate flags")
        except ValueError as exc:
            raise AdjacencyParseError(str(exc)) from exc
        key = (vrf, str(address), interface.casefold())
        if key in seen:
            raise AdjacencyParseError("duplicate adjacency")
        seen.add(key)
        entries.append(
            dict(
                af=af,
                vrf=vrf,
                address=str(address),
                interface=interface,
                mac=mac,
                resolution="incomplete" if mac is None else "resolved",
                age=age,
                preference=preference,
                source=source,
                mobility=mobility,
                flags=flags,
                line_start=first_line,
                line_end=number,
            )
        )
    if pending or len(entries) != int(total.group(1)):
        raise AdjacencyParseError("truncated adjacency table or inconsistent count")
    result = dict(
        schema_version=1,
        parser_version=version,
        af=af,
        scope="all_vrfs",
        vrf_column=af == "ipv6",
        total=len(entries),
        entries=entries,
    )
    validate_document(result, kind="RouteAdjacencyEvidence")
    return result
