"""Config-backed NX-OS OSPF applicability; preserve original command evidence."""

from collections import defaultdict
import re

from .interface_state import physical_interface_identity


def _p2p_interfaces(text):
    """Extract explicit, unambiguous default VRF Ethernet bindings only."""
    ports = defaultdict(list)
    disabled = set()
    section = process = None
    for line in text.splitlines():
        value = line.strip()
        if not value:
            continue
        if not line[0].isspace():
            section = None
            if value.startswith("interface "):
                port = physical_interface_identity(value[10:])
                if port:
                    section = []
                    ports[port].append(section)
            process = re.fullmatch(r"router ospf (\S+)", value)
        elif section is not None:
            section.append(value)
        elif process and value in {"passive-interface default", "shutdown"}:
            disabled.add(process[1])

    result = []
    for name, sections in sorted(ports.items()):
        if len(sections) != 1:
            continue
        body = sections[0]
        networks = [v for v in body if v.startswith("ip ospf network ")]
        bindings = [v for v in body if v.startswith("ip router ospf ")]
        if (
            networks != ["ip ospf network point-to-point"]
            or len(bindings) != 1
            or any(v.startswith(("shutdown", "ip ospf passive", "vrf ", "inherit ",
                                 "no ip ospf network", "no ip router ospf")) for v in body)
        ):
            continue
        match = re.fullmatch(r"ip router ospf ([\w.-]+) area [0-9.]+", bindings[0])
        if match and match[1] not in disabled:
            result.append(dict(process=match[1], interface=name))
    return result


def parse_ospf_config(text):
    """Record conservative adjacency configuration from a full running Config."""
    if not re.search(r"^version\s+\S+", text, re.M) or not re.search(
        r"^hostname\s+\S+", text, re.M
    ):
        return None
    feature_enabled, adjacency_configured = False, False
    processes = []
    in_process = False
    for line in text.splitlines():
        value = line.strip().lower()
        if line and not line[0].isspace():
            in_process = bool(re.fullmatch(r"router ospf\s+\S+", value))
        if value == "feature ospf":
            feature_enabled = True
        elif re.fullmatch(r"router ospf\s+\S+", value):
            processes.append(line.strip().split()[-1])
        elif re.match(r"ip (?:router )?ospf\b", value):
            adjacency_configured = True
        elif re.match(r"(?:feature|router) ospf\b", value):
            return None  # Unknown syntax cannot prove absence.
        if in_process and (
            re.match(r"(?:network|neighbor)\b", value) or "virtual-link" in value
        ):
            adjacency_configured = True
    return dict(
        feature_enabled=feature_enabled,
        processes=sorted(set(processes)),
        adjacency_configured=adjacency_configured,
        p2p_interfaces=_p2p_interfaces(text),
    )


def optional_ospf_absence(record):
    """Return an evidence-based reason, or None for missing/uncertain evidence."""
    if record.get("platform") != "nxos":
        return None
    sources = record.get("sources", {})
    config_source, source = sources.get("running_config", {}), sources.get("ospf_neighbors", {})
    config = record.get("common", {}).get("ospf_config", {})
    if not isinstance(config, dict):
        return None
    if not (
        config_source.get("status") == "success"
        and config_source.get("parse_status") == "parsed"
        and source.get("status") == "success"
        and source.get("parse_status") == "unknown"
        and config.get("adjacency_configured") is False
    ):
        return None
    if source.get("parse_warning") == "command output is empty":
        return "OSPF has no adjacency configuration in the pinned running Config; the neighbor command returned no output."
    if (
        source.get("parse_warning") == "NX-OS OSPF command is unavailable"
        and config.get("feature_enabled") is False
        and config.get("processes") == []
    ):
        return "OSPF feature and processes are absent from the pinned running Config; the neighbor command is unavailable."
    return None
