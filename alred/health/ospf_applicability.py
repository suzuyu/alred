"""Config-backed NX-OS OSPF applicability; preserve original command evidence."""

import re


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
