"""Saved logical interface catalog and evidence-backed L2/L3 render contexts."""

from collections import Counter
from copy import deepcopy
import re

from .health.overlay import parse_evpn_control_plane_running_config
from .lab_ports import parse as parse_ports
from .parsing import normalize_hostname, normalize_interface_name

VERSION = "logical-topology-1"


def catalog(configs, mappings):
    result = {}
    for host, text in sorted(configs.items()):
        # EOS interface VRF spelling is normalized only for the shared IP parser.
        normalized = re.sub(
            r"(?m)^([ \t]+)vrf (?!member\b|forwarding\b)(\S+)[ \t]*$",
            r"\1vrf member \2",
            text,
        )
        parsed = parse_evpn_control_plane_running_config(normalized)
        ports = parse_ports(text)
        occurrences = Counter(
            normalize_interface_name(v, mappings)
            for v in re.findall(r"(?m)^interface ([^\s]+)[ \t]*$", text)
        )
        interfaces = []
        for item in parsed["interfaces"].values():
            if occurrences[
                normalize_interface_name(item["name"], mappings)
            ] != 1 or not (item["addresses"] or item["ipv6_addresses"]):
                continue
            interfaces.append(
                dict(
                    interface=normalize_interface_name(item["name"], mappings),
                    vrf=item["vrf"],
                    ipv4=item["addresses"],
                    ipv6=item["ipv6_addresses"],
                )
            )
        l2 = []
        for name, port in ports["ports"].items():
            e = port["effective"]
            l2.append(
                dict(
                    interface=normalize_interface_name(name, mappings),
                    status=port["status"],
                    mode=e.get("mode"),
                    access_vlan=e.get("access_vlan"),
                    native_vlan=e.get("native_vlan"),
                    allowed_vlans=e.get("allowed_vlans"),
                    port_channel=e.get("port_channel"),
                    lacp_mode=e.get("lacp_mode"),
                    admin_config=port["observed_admin"],
                )
            )
        result[normalize_hostname(host, mappings)] = dict(
            parser_version=VERSION,
            source="running_config",
            interfaces=interfaces,
            ports=l2,
            vlans=ports["vlans"],
            l2_status=ports["status"],
        )
    return result


def vlans(port):
    if not port or port["status"] != "PARSED":
        return None
    if port["mode"] == "access":
        return [port["access_vlan"]] if port["access_vlan"] is not None else None
    if port["mode"] == "trunk":
        return port["allowed_vlans"]
    return None


def vlan_label(values):
    if not values:
        return "なし"
    ranges = []
    start = previous = values[0]
    for current in values[1:] + [None]:
        if current is not None and current == previous + 1:
            previous = current
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = current
    return ",".join(ranges)


def render_context(context, data, *, layer, vrf=None, vlan=None):
    result = deepcopy(context)
    entries = {}
    for host, value in data.items():
        for item in value["interfaces"] if layer == "l3" else value["ports"]:
            if layer == "l3":
                if item["vrf"] == "UNKNOWN" or vrf is not None and item["vrf"] != vrf:
                    continue
                label = item["vrf"] + ": " + ", ".join(item["ipv4"] + item["ipv6"])
            else:
                if item["mode"] not in {"access", "trunk"}:
                    continue
                allowed = vlans(item)
                if vlan is not None and (allowed is None or vlan not in allowed):
                    continue
                label = f"{item['mode']} VLAN " + (
                    vlan_label(allowed) if allowed is not None else "UNKNOWN"
                )
            entries[(host, item["interface"])] = (item, label)
    labels = {}
    for field in ("rendered_links", "rendered_candidate_links"):
        links = []
        for link in result[field]:
            ends = [tuple(ep.split(":", 1)) for ep in link["endpoints"]]
            if not all(ep in entries for ep in ends):
                continue
            parts = [entries[ep][1] for ep in ends]
            if layer == "l2":
                a, b = (entries[ep][0] for ep in ends)
                av, bv = vlans(a), vlans(b)
                parts.append(
                    "共通 VLAN: " + (vlan_label(sorted(set(av) & set(bv))))
                    if av is not None and bv is not None
                    else "共通 VLAN: UNKNOWN"
                )
                if (
                    a["mode"] == b["mode"] == "trunk"
                    and a["native_vlan"] != b["native_vlan"]
                ):
                    parts.append("native VLAN 不一致")
            labels["|".join(sum((list(ep) for ep in ends), []))] = " ↔ ".join(parts)
            links.append(link)
        result[field] = links
    hosts = {h for h, _ in entries}
    # No unscoped Config-only host may be introduced into a projected context.
    scope = set(context["extra_node_names"]) | set(context["normalized_inventory_map"])
    scope |= {
        ep.split(":", 1)[0]
        for key in ("rendered_links", "rendered_candidate_links")
        for link in context[key]
        for ep in link["endpoints"]
    }
    result["extra_node_names"] = sorted(hosts & scope)
    result["link_label_map"] = labels
    result["node_interface_label_map"] = {
        f"{h}|{i}": label for (h, i), (_, label) in entries.items() if h in scope
    }
    result["node_address_map"] = {}
    result["node_address_label_map"] = {}
    result["node_address_lines_map"] = {}
    result["title"] = (
        "Logical "
        + layer.upper()
        + (f" · VRF {vrf}" if vrf else f" · VLAN {vlan}" if vlan else "")
    )
    return result
