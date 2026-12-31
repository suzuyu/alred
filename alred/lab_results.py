"""Offline comparisons. Never export configuration values or unparsed output."""

import re

from .health.overlay import parse_overlay_running_config
from .health.parsers import ParserError, parse_nxos_command
from .lab_project_diff import _config_bytes, MAX_CONFIG_VIEW
from .lab_reproduction import vrf_declarations
from .project import fail

COMMANDS = (
    "ospf_neighbors",
    "bgp_ipv4_summary",
    "bgp_ipv6_summary",
    "vpc_brief",
    "nve_peers",
    "nve_vni",
    "bgp_l2vpn_evpn_summary",
    "bgp_l2vpn_evpn",
    "route_ipv4_all_vrfs",
    "route_ipv6_all_vrfs",
)
CONFIG = (
    "vlans",
    "vrfs",
    "svis",
    "interfaces",
    "nve",
    "vpc",
    "bgp_neighbor_config",
    "evpn_l2vnis",
)


def source_reader(root, source):
    """Legacy generations may have no imported command package."""
    from .portable_evidence import resolve_imported_command_paths, EvidencePackageError

    relative = "evidence/" + source["package_id"]
    paths = {}
    if relative + "/package-manifest.yaml" in source["files"]:
        try:
            paths = resolve_imported_command_paths(
                root / relative, set(COMMANDS) | {"running_config"}
            )
        except EvidencePackageError:
            fail("採用資料の整合を確認してください。", "PROJECT_LAB_INSPECTION")

    def read(host, command):
        path = paths.get(command, {}).get(host)
        if not path:
            return None
        entry = source["files"].get(path.relative_to(root).as_posix())
        if not entry or entry["size"] > MAX_CONFIG_VIEW:
            return None
        return _config_bytes(dict(entry, path=path))

    return read


def stable(value):
    if isinstance(value, dict):
        return {
            key: stable(item)
            for key, item in value.items()
            if key not in {"uptime", "age", "elapsed", "last_change", "duration"}
        }
    if isinstance(value, list):
        return [stable(item) for item in value]
    return value


def facts(command, raw):
    if not raw or not raw.strip():
        return None
    try:
        common, vendor = parse_nxos_command(command, raw.decode())
        if not common and not vendor:
            return None
        return stable([common, vendor])
    except (UnicodeError, ParserError, KeyError):
        return None


def equality(a, b):
    if a is None or b is None:
        return "UNKNOWN"
    return "MATCH" if a == b else "DIFFERENT"


def config_facts(raw):
    if not raw or not raw.strip():
        return {}
    try:
        text = raw.decode()
    except UnicodeError:
        return {}
    if not re.search(
        r"^(?:hostname|version|interface|vrf context|vlan|router bgp|vpc domain)\s+\S",
        text,
        re.M,
    ):
        return {}
    state = parse_overlay_running_config(text)
    # Overlay normalizes both L3VNI syntaxes to the same numeric identifier.
    declarations, lines, _ = vrf_declarations(text)
    for name, count in declarations.items():
        vrf = state["vrfs"].get(name)
        if count != 1 or vrf is None or len(lines[name]) > 1:
            state["vrfs"] = None
            break
        if lines[name]:
            declaration = " ".join(lines[name][0][1].split())
            vni = vrf.get("l3vni")
            if vni is None or declaration not in (f"vni {vni}", f"vni {vni} l3"):
                state["vrfs"] = None
                break
            vrf["l3_keyword"] = declaration.endswith(" l3")
    return state


def compare_inputs(original, planned, observed, source, saved):
    a, b, c = map(config_facts, (original, planned, observed))
    result = {}
    for key in CONFIG:
        if any(x.get(key) for x in (a, b, c)):
            result[key] = dict(
                source_plan=equality(a.get(key), b.get(key)),
                plan_observed=equality(b.get(key), c.get(key)),
                source_observed=equality(a.get(key), c.get(key)),
            )
    for key in COMMANDS:
        old, new = facts(key, source(key)), facts(key, saved(key))
        result[key] = dict(
            source_observed=equality(old, new),
            source_available=old is not None,
            observed_available=new is not None,
        )
    return result
