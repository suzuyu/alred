"""Allowlisted saved Config details shared by topology presentations."""

from .health.overlay import parse_evpn_control_plane_running_config
from .parsing import normalize_hostname, normalize_interface_name


def device_details(configs, mappings):
    result = {}
    for host, text in sorted(configs.items()):
        parsed = parse_evpn_control_plane_running_config(text)
        interfaces = [
            dict(
                interface=item["name"],
                ipv4=item["addresses"],
                ipv6=item["ipv6_addresses"],
            )
            for item in parsed["interfaces"].values()
            if item["vrf"] == "default"
            and (item["addresses"] or item["ipv6_addresses"])
        ]
        processes = []
        for local_as, process in parsed["processes"].items():
            neighbors = []
            for address, peer in process["neighbors"].items():
                neighbors.append(
                    dict(
                        address=address,
                        remote_as=peer.get("remote_as"),
                        update_source=peer.get("update_source"),
                        evpn="l2vpn-evpn" in peer.get("address_families", {}),
                        rr_client=peer.get("address_families", {})
                        .get("l2vpn-evpn", {})
                        .get("route_reflector_client", False),
                        resolution=peer.get("resolution_status", "unresolved"),
                    )
                )
            processes.append(
                dict(
                    local_as=local_as,
                    router_id=process["router_id"],
                    cluster_id=process["cluster_id"],
                    neighbors=neighbors,
                )
            )
        result[normalize_hostname(host, mappings)] = dict(
            source="生成時に固定した保存 Config",
            parser_version=parsed["parser_version"],
            vrf="default",
            interfaces=interfaces,
            bgp=processes,
            operational_state="未取得（Config の設定情報）",
        )
    return result


def default_underlay(context, details, mappings):
    """Keep evidence-backed default VRF addressed links; never infer adjacency."""
    context = dict(context)
    ips = {}
    for host, item in details.items():
        for interface in item["interfaces"]:
            name = normalize_interface_name(interface["interface"], mappings)
            ips[(host, name)] = ", ".join(interface["ipv4"] + interface["ipv6"])

    def endpoints(link):
        return [tuple(ep.split(":", 1)) for ep in link["endpoints"]]

    for field in ("rendered_links", "rendered_candidate_links"):
        context[field] = [
            link for link in context[field] if all(ep in ips for ep in endpoints(link))
        ]
    context["node_interface_label_map"] = {f"{h}|{i}": ip for (h, i), ip in ips.items()}
    context["link_label_map"] = {
        "|".join(sum((list(ep) for ep in endpoints(link)), [])): " ↔ ".join(
            ips[ep] for ep in endpoints(link)
        )
        for link in context["rendered_links"] + context["rendered_candidate_links"]
    }
    context["node_address_map"] = {
        h: "\n".join(
            ", ".join(i["ipv4"] + i["ipv6"])
            for i in d["interfaces"]
            if i["interface"].lower().startswith("loopback")
        )
        for h, d in details.items()
    }
    context["node_address_label_map"] = {h: "default VRF" for h in details}
    context["node_address_lines_map"] = {
        h: [
            f"{i['interface']}: {', '.join(i['ipv4'] + i['ipv6'])}"
            for i in d["interfaces"]
            if i["interface"].lower().startswith("loopback")
        ]
        for h, d in details.items()
    }
    context["normalized_mgmt_ip_map"] = {}
    context["title"] = "Underlay · VRF default"
    return context


def ip_link_details(links, details, mappings):
    import ipaddress
    addresses = {}
    for host, detail in details.items():
        for item in detail['interfaces']:
            addresses[(host, normalize_interface_name(item['interface'], mappings))] = item['ipv4'] + item['ipv6']
    result = []
    for link in links:
        ends = link['endpoints']
        ips = [addresses.get(tuple(ep.split(':', 1)), []) for ep in ends]
        networks = [{ipaddress.ip_interface(value).network for value in side} for side in ips]
        status = 'unknown' if not all(ips) else 'matching-subnet' if networks[0] & networks[1] else 'different-subnet'
        result.append(dict(endpoints=ends, addresses=ips, status=status))
    return result


def visible_bgp_sessions(sessions, allowed):
    return [session for session in sessions if all(ep['node'] in allowed for ep in session['endpoints'])
            and all(o.get('observer') in allowed and o.get('peer_node') in allowed for o in session['observations'])]
