"""Saved NX-OS operational tables for topology; never infer protocol from link."""

import re
import ipaddress
from .health.parsers import parse_nxos_command, ParserError
from .parsing import normalize_hostname, normalize_interface_name
from .portable_evidence import load_collection_command_inputs


IP_STATE_PARSER_VERSION = "nxos-ip-interface-state-3"

def ip_states(text, selected_vrf="default"):
    vrf, header, rows = None, False, {}
    for line in text.splitlines():
        match = re.search(
            r'IP Interface Status for VRF\s+["\']?([^"\'\s]+)', line, re.I
        )
        if match:
            vrf, header = match[1], False
            continue
        if "Interface" in line and "IP Address" in line and "Interface Status" in line:
            header = True
            continue
        if vrf != selected_vrf or not header:
            continue
        match = re.fullmatch(
            r"\s*(\S+)\s+(\S+)\s+((?:up|down)/(?:up|down)/(?:up|down)|protocol-(?:up|down)/link-(?:up|down)/admin-(?:up|down))\s*(?:\([^\n]*\))?\s*",
            line,
            re.I,
        )
        if not match:
            continue
        try:
            ipaddress.ip_address(match[2])
        except ValueError:
            continue
        name = match[1]
        if name in rows:
            rows[name] = dict(
                protocol="unknown", link="unknown", admin="unknown", address=match[2]
            )
        else:
            rows[name] = dict(
                zip(
                    ("protocol", "link", "admin"),
                    [v.rsplit("-", 1)[-1].lower() for v in match[3].split("/")],
                ),
                address=match[2],
            )
    return rows


def read(source, mappings):
    commands = {"ospf_neighbors", "ip_interface_brief_all"}
    outputs = load_collection_command_inputs(source, commands)
    import yaml

    metadata = yaml.safe_load(source.collection_manifest.read_text())["spec"]["hosts"]
    result = {
        normalize_hostname(host, mappings): dict(
            ospf=[],
            interfaces={},
            sources={
                command: dict(
                    command=command,
                    status=(
                        "missing"
                        if command not in item.get("commands", {})
                        else "collection_failed"
                    ),
                    collected_at=item.get("commands", {})
                    .get(command, {})
                    .get("collected_at"),
                )
                for command in sorted(commands)
            },
        )
        for host, item in metadata.items()
        if item.get("platform") == "nxos"
    }
    for command, hosts in outputs.items():
        for host, raw in hosts.items():
            if metadata.get(host, {}).get("platform") != "nxos":
                continue
            value = result.setdefault(
                normalize_hostname(host, mappings),
                dict(ospf=[], interfaces={}, sources={}),
            )
            record = metadata.get(host, {}).get("commands", {}).get(command, {})
            value["sources"][command] = dict(
                command=command,
                collected_at=record.get("collected_at"),
                sha256=record.get("sha256"),
                status="parsed",
            )
            try:
                text = raw.decode("utf-8")
                if command == "ip_interface_brief_all":
                    value["sources"][command]["parser_version"] = IP_STATE_PARSER_VERSION
                    value["vrf_interfaces"] = {
                        vrf: {normalize_interface_name(k, mappings): v for k, v in ip_states(text, vrf).items()}
                        for vrf in sorted(set(re.findall(r'IP Interface Status for VRF\s+["\']([^"\']+)', text, re.I)))
                    }
                    value["interfaces"] = {
                        normalize_interface_name(k, mappings): v
                        for k, v in ip_states(text).items()
                    }
                    if not value["interfaces"]:
                        value["sources"][command]["status"] = "unrecognized"
                else:
                    parsed, _ = parse_nxos_command(command, text)
                    for process in parsed["routing_neighbors"]["ospf"][
                        "processes"
                    ].values():
                        if process["vrf"] == "default":
                            for neighbor, observation in process["neighbors"].items():
                                value["ospf"].append(
                                    dict(
                                        observation,
                                        neighbor_id=neighbor,
                                        process=process["process_id"],
                                        interface=normalize_interface_name(
                                            observation["interface"], mappings
                                        ),
                                    )
                                )
            except (UnicodeError, ParserError):
                value["sources"][command]["status"] = "unrecognized"
    return result
