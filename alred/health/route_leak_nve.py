"""Strict NVE evidence for route-leak forwarding, bound to one Snapshot.

The legacy Overlay projection remains unchanged. This stricter read contract
rejects rows the general summary parser could skip or overwrite.
"""

from ipaddress import ip_address, ip_interface
import re

from .commands import normalize_command
from .parsers import parse_nxos_command, parser_provenance
from .route_leak_sources import _read_source, load_config
from .overlay import parse_evpn_control_plane_running_config
from .snapshot import SnapshotBuildError

VERSION = "1.0"
COMMANDS = dict(nve_interface="show nve interface", nve_peers="show nve peers", nve_vni="show nve vni")


def parse(identifier, output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines or re.search(r"(?im)^\s*(?:%|ERROR:)|--More--|\x1b", output):
        raise ValueError("incomplete NVE output")
    if identifier == "nve_interface":
        headers = [line for line in lines if line.startswith("Interface:")]
        sources = [line for line in lines if line.startswith("Source-Interface:")]
        if len(headers) != 1 or len(sources) != 1:
            raise ValueError("ambiguous NVE interface")
        if not re.fullmatch(r"Interface: nve\d+, State: (?:Up|Down), encapsulation: VXLAN", headers[0]):
            raise ValueError("unsupported NVE interface summary")
        if any(not line.startswith(("Interface:", "Source-Interface:", "VPC Capability:",
                "Local Router MAC:", "Host Learning Mode:")) for line in lines):
            raise ValueError("unknown NVE interface field")
    elif identifier in {"nve_peers", "nve_vni"}:
        headings = [i for i, line in enumerate(lines) if line.startswith("Interface ")]
        if len(headings) != 1:
            raise ValueError("missing or duplicate NVE table heading")
        index = headings[0]
        heading = lines[index].split()
        if identifier == "nve_peers":
            if heading != ["Interface", "Peer-IP", "State", "LearnType", "Uptime", "Router-Mac"] or index:
                raise ValueError("unknown NVE peer columns")
        elif heading != ["Interface", "VNI", "Multicast-group", "State", "Mode", "Type", "[BD/VRF]", "Flags"]:
            raise ValueError("unknown NVE VNI columns")
        elif any(not line.startswith(("Codes:", "UC -", "S-ND -", "SU -", "Xconn -", "SAS-VLAN -",
                                       "MS-IR -", "HYB -")) for line in lines[:index]):
            raise ValueError("unknown NVE VNI preamble")
        seen = set()
        for line in lines[index + 1:]:
            if re.fullmatch(r"[-\s]+", line):
                continue
            if identifier == "nve_peers":
                fields = line.split()
                if (len(fields) != 6 or not re.fullmatch(r"nve\d+", fields[0])
                        or fields[2] not in {"Up", "Down"} or fields[3] not in {"CP", "DP"}
                        or not re.fullmatch(r"(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}|n/a|--", fields[5])):
                    raise ValueError("unknown NVE peer row")
                address = ip_address(fields[1])
                if address.is_unspecified or address.is_multicast or address.is_link_local or getattr(address, "scope_id", None) or str(address) != fields[1]:
                    raise ValueError("invalid NVE peer address")
                key = str(address)
            else:
                match = re.fullmatch(r"(nve\d+)\s+(\d+)\s+(\S+)\s+(Up|Down)\s+(CP|DP)\s+L([23])\s+\[([^\]]+)\](?:\s+(.*))?", line)
                if not match or not 1 <= int(match[2]) <= 16777215:
                    raise ValueError("unknown NVE VNI row")
                if set((match[8] or "").split()) - {"SA", "S-ND", "SU", "MS-IR", "Xconn", "HYB", "SAS-VLAN"}:
                    raise ValueError("unknown NVE VNI flags")
                key = str(int(match[2]))
            if key in seen:
                raise ValueError("duplicate NVE row")
            seen.add(key)
        if not seen:
            raise ValueError("empty NVE table")
    else:
        raise ValueError("unsupported NVE command")
    _, projected = parse_nxos_command(identifier, output, device_type="nxos")
    value = projected["nxos-overlay"]
    if identifier == "nve_interface":
        row = value["nve_interface"]
        for name in ("primary_address", "secondary_address"):
            if name in row:
                address = ip_address(row[name])
                if (address.is_multicast or address.is_link_local or getattr(address, "scope_id", None)
                        or (name == "primary_address" and address.is_unspecified)):
                    raise ValueError("invalid NVE source address")
        if not row.get("source_interface") or not row.get("primary_address"):
            raise ValueError("NVE source address is missing")
    return value


def load(snapshot, snapshot_path, host):
    """Missing, altered or different-generation evidence never proves NVE Up."""
    data = snapshot["hosts"][host]
    values, sources = {}, []
    for identifier, command in COMMANDS.items():
        source = data["sources"][identifier]
        if (source.get("parse_status") != "parsed"
                or source.get("parser_version") != parser_provenance(identifier)["parser_version"]):
            raise SnapshotBuildError("unrecognized NVE parser provenance")
        output, path = _read_source(source, snapshot_path, host,
            lambda text: {"identifier": identifier} if normalize_command(text) == command else None)
        value = parse(identifier, output)
        if any(data.get("profiles", {}).get("nxos-overlay", {}).get(key) != row for key, row in value.items()):
            raise SnapshotBuildError("NVE output disagrees with canonical Snapshot")
        values.update(value)
        sources.append(dict(source, file=str(path), strict_nve_version=VERSION))
    body, config_source = load_config(snapshot, snapshot_path, host)
    configured = parse_evpn_control_plane_running_config(body)["interfaces"]
    interface = values["nve_interface"]
    nve = configured.get(interface["name"].lower(), {})
    source = configured.get(interface["source_interface"].lower(), {})
    addresses = {str(ip_interface(address).ip) for address in source.get("addresses", []) + source.get("ipv6_addresses", [])}
    observed = {interface[name] for name in ("primary_address", "secondary_address")
        if name in interface and not ip_address(interface[name]).is_unspecified}
    if (str(nve.get("source_interface", "")).lower() != interface["source_interface"].lower()
            or not observed <= addresses):
        raise SnapshotBuildError("NVE source interface/address disagrees with Config")
    sources.append(dict(config_source, strict_nve_version=VERSION))
    return dict(values, sources=sources)
