"""Read only normalized, verified snapshots. No command execution or raw log fallback."""

from collections import defaultdict
from datetime import datetime
from ipaddress import ip_address, ip_interface, ip_network

from .route_diff.domain import canonical_interface
from .health.route_leak_bgp import imported_prefix

CONFIG = "running_config"
ARP = "arp_all_vrfs"
ND = "ipv6_neighbor_all_vrfs"
EVPN = "bgp_l2vpn_evpn"
NVE = "nve_interface"
MAC = "mac_address_table"
PO = "port_channel_summary"
VPC = "vpc_brief"
LLDP = "lldp_neighbors_detail"
RIB = {"route_ipv4_all_vrfs": "ipv4", "route_ipv6_all_vrfs": "ipv6"}


def freshness(iso, source, nowepoch):
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        seconds = nowepoch - then.timestamp()
    except (AttributeError, ValueError, OverflowError):
        return "時刻不明"
    if then.tzinfo is None or seconds < 0:
        return "時刻不明"
    return "基準内" if seconds <= (3600 if source == CONFIG else 300) else "要更新"


def _status(data):
    if not data:
        return "未取得"
    error = str(data.get("error_code") or data.get("error", "")).lower()
    if "timeout" in error or "timed out" in error:
        return "時間切れ"
    if data.get("status") != "success":
        return {
            "timeout": "時間切れ",
            "unsupported": "未対応",
            "skipped": "未取得",
        }.get(data.get("status"), "取得失敗")
    return {"unsupported": "未対応", "parsed": "成功"}.get(
        data.get("parse_status"), "解析不能"
    )


def _endpoint(value):
    if not isinstance(value, str):
        return None
    try:
        addr = ip_address(value)
    except ValueError:
        return None
    if not (addr.is_unspecified or addr.is_multicast or addr.is_link_local):
        return str(addr)
    return None


def vtep_index(hosts, rows):
    """Only use NVE observations within this authorized snapshot and Fabric."""
    index = defaultdict(set)
    for name, fabric in rows.items():
        host = hosts.get(name, {})
        if _status(host.get("sources", {}).get(NVE)) != "成功":
            continue
        nve = host["profiles"].get("nxos-overlay", {}).get(NVE, {})
        if not nve.get("applicable", True):
            continue
        for key in ("primary_address", "secondary_address"):
            if endpoint := _endpoint(nve.get(key)):
                index[fabric, endpoint].add(name)
    return index


def attachment_index(hosts, rows):
    """Index only the inventory rows authorized for this generation and Fabric."""
    import re

    index = defaultdict(list)
    for name, fabric in rows.items():
        device = hosts.get(name, {})
        sources = device.get("sources", {})
        common = device.get("common", {})

        def ok(key):
            return _status(sources.get(key)) == "成功"

        if not ok(CONFIG) or not ok(MAC):
            continue
        cfg = device.get("profiles", {}).get("nxos-overlay", {}).get("config", {})
        channels = common.get("port_channels", {}).get("channels", {}) if ok(PO) else {}
        vpc = common.get("vpc", {}) if ok(VPC) else {}
        peer_ports = {p["port"].casefold() for p in vpc.get("peer_links") or []}
        bundled = {m for c in channels.values() for m in c["bundled_members"]}
        neighbors = defaultdict(list)
        if ok(LLDP):
            for row in common.get("lldp", {}).get("neighbors", []):
                if rows.get(row["host"]) == fabric:
                    neighbors[row["port"].casefold()].append(row)
        for entry in common.get("mac_table", {}).get("entries", []):
            if entry["type"] != "dynamic":
                continue
            port, vlan = entry["port"], str(entry["vlan"])
            vrf = cfg.get("svis", {}).get(vlan, {}).get("vrf")
            if not vrf:
                continue
            vni = cfg.get("vlans", {}).get(vlan, {}).get("vni")
            member = (vpc.get("members") or {}).get(port)
            if port.startswith("Po"):
                if (
                    "port-channel" + port[2:] in peer_ports
                    or not vpc
                    or (
                        vpc.get("applicable")
                        and (not peer_ports or vpc.get("members") is None)
                    )
                    or not channels.get(port, {}).get("up")
                    or (
                        member
                        and (
                            member["status"] != "up"
                            or member["consistency"] != "success"
                        )
                    )
                ):
                    continue
                members = channels[port]["bundled_members"]
            elif port in bundled:
                continue
            else:
                members = []
            ports = [port, *members]
            links = []
            for p in ports:
                if re.fullmatch(
                    r"(?:Eth(?:ernet)?\d+/\d+(?:/\d+)?|Po(?:rt-channel)?\d+)", p, re.I
                ):
                    links.extend(neighbors.get(canonical_interface(p).casefold(), []))
            link = dict(
                host=name,
                port=port,
                vlan=entry["vlan"],
                vpc=member["id"] if member else None,
                members=members,
                neighbors=links,
                at=sources[MAC].get("collected_at"),
                line=entry["line"],
                source=MAC,
            )
            index[fabric, vrf, entry["mac"], "vlan", name, int(vlan)].append(link)
            if vni:
                index[fabric, vrf, entry["mac"], "vni", name, vni].append(link)
    return index


def _attachments(fact, index):
    key = (fact["fabric"], fact["vrf"], fact["mac"])
    if fact["kind"] in {"arp", "nd"}:
        interface = fact["interface"].lower()
        if interface.startswith("vlan") and interface[4:].isdigit():
            return index.get((*key, "vlan", fact["host"], int(interface[4:])), [])
    if fact["kind"] == "evpn" and fact.get("l2vni"):
        candidates = {fact["host"]} if fact.get("local") else set()
        for path in fact["paths"]:
            if not path.get("local"):
                candidates.update(path["candidates"])
        return [
            row
            for name in sorted(candidates)
            for row in index.get((*key, "vni", name, fact["l2vni"]), [])
        ]
    return []


def observations(
    fabric, hostname, device_id, host, *, vteps=None, attachments=None, address=None
):
    profiles = host["profiles"]
    overlay = profiles.get("nxos-overlay", {})
    leak = profiles.get("route-leak", {})
    bgp = leak.get("bgp", {})
    tables = {
        CONFIG: overlay.get("config"),
        EVPN: overlay.get("evpn_routes"),
        NVE: overlay.get(NVE),
        **{k: leak.get("adjacency", {}).get(k) for k in (ARP, ND)},
        **{k: overlay.get("vrf_routes", {}).get(v) for k, v in RIB.items()},
        **bgp,
    }
    if MAC in host["sources"]:
        tables[MAC] = host.get("common", {}).get("mac_table")
    quality = []
    success = {}
    base = dict(device=device_id, host=hostname, fabric=fabric)
    for key, table in tables.items():
        data = host["sources"].get(key, {})
        status = _status(data)
        if status == "成功":
            if table is None:
                status = "解析不能"
            elif table.get("applicable") is False:
                status = "未対応"
        q = dict(
            **base,
            source=key,
            status=status,
            at=data.get("collected_at"),
            sha256=data.get("sha256"),
            parser=data.get("parser_version"),
            count=0,
            unresolved=0,
        )
        quality.append(q)
        if status == "成功":
            success[key] = q

    facts = []
    if MAC in success:
        success[MAC]["count"] = tables[MAC]["total"]
    if attachments is None:
        attachments = attachment_index({hostname: host}, {hostname: fabric})
    if NVE in success:
        success[NVE]["count"] = len(
            {
                endpoint
                for key in ("primary_address", "secondary_address")
                if (endpoint := _endpoint(tables[NVE].get(key)))
            }
        )

    # Keep all Config anchors: the VRF chain and L3VNI conflict rules need them.
    selected_ip = address

    def add(source, kind, address, vrf, **fields):
        q = success[source]
        ip = ip_address(address)
        if selected_ip is not None and source != CONFIG and str(ip) != selected_ip:
            return
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            return
        if not vrf:
            q["unresolved"] += 1
            return
        l3vni = config.get("vrfs", {}).get(vrf, {}).get("l3vni")
        facts.append(
            dict(
                **base,
                ip=str(ip),
                vrf=vrf,
                l3vni=l3vni,
                kind=kind,
                source=source,
                at=q["at"],
                **fields,
            )
        )
        q["count"] += 1

    def route(source, prefix, vrf, **fields):
        if prefix:
            net = ip_network(prefix)
            if net.num_addresses == 1:
                add(source, "route", net.network_address, vrf, **fields)

    def unique(values):
        if len(values) == 1:
            return next(iter(values))
        return None

    config = tables[CONFIG] if CONFIG in success else {}
    ifaces = defaultdict(set)
    vnis = defaultdict(set)
    for name, interface in config.get("interfaces", {}).items():
        vrf = interface.get("vrf") or "default"
        ifaces[canonical_interface(name).lower()].add(vrf)
        for af in (4, 6):
            for value in interface.get(f"ipv{af}_addresses", []):
                addr = ip_interface(value)
                add(
                    CONFIG,
                    "config",
                    addr.ip,
                    vrf,
                    interface=name,
                    cidr=str(addr.network),
                )
    for vlan, values in config.get("vlans", {}).items():
        if values.get("vni"):
            vnis[2, values["vni"]].add(config.get("svis", {}).get(vlan, {}).get("vrf"))
    for name, values in config.get("vrfs", {}).items():
        if values.get("l3vni"):
            vnis[5, values["l3vni"]].add(name)
    for key, kind in ((ARP, "arp"), (ND, "nd")):
        if key not in success:
            continue
        for r in tables[key]["entries"]:
            if (
                selected_ip is not None
                and r["address"] != selected_ip
                and ":" not in r["address"]
            ):
                continue
            vrf = r.get("vrf") or unique(
                ifaces[canonical_interface(r["interface"]).lower()]
            )
            add(
                key,
                kind if r["resolution"] == "resolved" else "incomplete",
                r["address"],
                vrf,
                interface=r["interface"],
                mac=r.get("mac"),
                line=r.get("line_start"),
                flags=r.get("flags", []),
            )
    if EVPN in success:
        for r in tables[EVPN]["routes"]:
            if not r["best"]:
                continue
            if r["route_type"] == 2 and r.get("ip") and r.get("mac"):
                paths = []
                for path in r.get("paths", []):
                    if not path.get("best"):
                        continue
                    hop = _endpoint(path.get("next_hop"))
                    paths.append(
                        dict(
                            local=path.get("local"),
                            next_hop=hop,
                            candidates=sorted((vteps or {}).get((fabric, hop), ()))
                            if hop
                            else [],
                        )
                    )
                add(
                    EVPN,
                    "evpn",
                    r["ip"],
                    unique(vnis[2, r.get("l2vni")]),
                    mac=r["mac"],
                    l2vni=r.get("l2vni"),
                    local=any(p["local"] for p in paths) if paths else r.get("local"),
                    paths=paths,
                )
            if r["route_type"] == 5:
                route(
                    EVPN,
                    r.get("prefix"),
                    unique(vnis[5, r.get("l3vni")]),
                    protocol="Type 5",
                )
    for key in RIB:
        if key in success:
            for r in tables[key]["routes"]:
                route(key, r["prefix"], r["vrf"], protocol=r.get("protocol"))
    for key, table in bgp.items():
        if key not in success:
            continue
        for r in table["entries"]:
            for p in r["paths"]:
                if p["valid"] and not p["deleted"]:
                    fields = {"protocol": "BGP"}
                    if p.get("imported_from"):
                        fields["origin"] = (
                            p.get("source_vrf")
                            if imported_prefix(p, r["af"]) == r["prefix"]
                            else None
                        )
                    route(key, r["prefix"], r["vrf"], **fields)
    for fact in facts:
        if fact.get("mac") and (links := _attachments(fact, attachments)):
            fact["attachments"] = links[:32]
            fact["attachment_count"] = len(links)
    return facts, quality
