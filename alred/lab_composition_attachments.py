"""Read-only server attachment hints for the composition editor."""

import ipaddress
import re
from bisect import bisect_right
from itertools import islice

from .lab_composition import require
from .lab_composition_links import resolve, port
from .lab_endpoint_candidates import pair_candidates, peer_error
from .lab_endpoint_csv import read_csv, address
from .lab_ports import parse
from .lab_device_review import physical_ports
from .project import ProjectError


def _gateways(gateway, family, management):
    for raw in gateway[f"ipv{family}"]:
        gw = ipaddress.ip_interface(raw)
        if family == 6 or not gw.network.overlaps(management):
            yield gw


def _suggest(gateway, family, used, reserved, management):
    # A bounded search, never a reservation or a claim of live availability.
    result = []
    for gw in _gateways(gateway, family, management):
        hint = ""
        for ip in islice(gw.network.hosts(), 1024):
            if ip in used or (family == 4 and bisect_right(reserved, int(ip)) % 2):
                continue
            try:
                hint, _ = address(f"{ip}/{gw.network.prefixlen}", gateway, family)
            except ProjectError:
                continue
            break
        result.append(dict(gateway=str(gw.ip), prefix=str(gw.network), ip=hint))
    return result


def _device(text, host, obs, occupied, peer, pairs, reasons, rejected):
    """Only return network attributes, never raw Config, provenance or keepalives."""
    ports = physical_ports(text, obs)
    for item in ports:
        item["occupied"] = (host, item["port"]) in occupied
    vlans = []
    overlay = obs["overlay"]
    for vlan in sorted(set(obs["vlans"]) | {int(v) for v in overlay["svis"]}):
        key = str(vlan)
        svi = overlay["svis"].get(key)
        ips = {4: [], 6: []}
        issues = list(obs["svi_errors"].get(key, []))
        if key not in obs["vlan_states"]:
            issues.append("VLAN が定義されていません。")
        if not svi:
            issues.append("SVI がありません。")
        else:
            for family in ips:
                for raw in svi.get(f"ipv{family}_addresses", []):
                    try:
                        ip = ipaddress.ip_interface(raw)
                        if ip.version != family:
                            raise ValueError()
                        ips[family].append(str(ip))
                    except ValueError:
                        issues.append("SVI のアドレス形式を確認してください。")
            if not svi.get("admin_enabled") or not svi.get("anycast_gateway"):
                issues.append("有効な anycast Gateway を確認できません。")
        # Ports in each vPC form a cross product. Count disjoint pairs only.
        candidates = []
        used_left, used_right = set(), set()
        for pair in pairs.get(vlan, ()):
            if pair["left"] in used_left or pair["right"] in used_right:
                continue
            candidates.append(pair)
            used_left.add(pair["left"])
            used_right.add(pair["right"])
        if not candidates:
            issues.extend(rejected.get(vlan, []))
        vlans.append(dict(
            vlan=vlan, has_svi=bool(svi), name=overlay["vlans"].get(key, {}).get("name"),
            state=obs["vlan_states"].get(key, "unknown"),
            vrf=svi.get("vrf", "default") if svi else None,
            ipv4=ips[4], ipv6=ips[6], anycast=bool(svi and svi.get("anycast_gateway")),
            pairs=candidates, reasons=list(dict.fromkeys(issues))[:5],
        ))
    return dict(status=obs["status"], domain=obs["vpc_domain"], peer=peer,
                virtual="virtual_peer" in obs, ports=ports, vlans=vlans,
                reasons=list(dict.fromkeys([*obs["errors"], *reasons]))[:8])


def options(spec, configs, records, mappings, left, right, exclusions, parameters, *, observations=None):
    """Build the same occupied-port map as the planner, before transformation."""
    try:
        network = parameters["spec"]["management"]["ipv4_subnet"]
        if not isinstance(network, str):
            raise ValueError()
        management = ipaddress.IPv4Network(network, strict=False)
    except (KeyError, TypeError, ValueError):
        require(False, "Lab 変換設定の管理 IPv4 subnet を確認してください。")
    names = {h: h for h in spec["selected"]}
    configs = dict(configs)
    inspect = right is None
    # Ignore isolated placeholders only for read-only device inspection. Never
    # discard a cable or aggregate that could reserve a port.
    connected = {
        link.get(side, {}).get("node")
        for section in ("links", "bundles")
        for link in spec.get(section, [])
        for side in ("a", "b")
    }
    if inspect:
        spec = dict(spec, nodes=[
            n for n in spec.get("nodes", [])
            if n.get("hostname") or n["id"] == left or n["id"] in connected
        ])
    for node in spec.get("nodes", []):
        host = node.get("hostname")
        require(host, "生成予定図の「名称未設定」の追加機器に機器名を入力してください。")
        require(host not in configs, f"追加機器名 {host} が重複しています。別の機器名を入力してください。")
        configs[host] = f"hostname {host}\n" + (node.get("config") or "")
        if (
            node.get("management", "managed") == "managed"
            and node.get("kind", "cisco_n9kv") == "cisco_n9kv"
        ):
            names[node["id"]] = host
    require(left in names and (inspect or (right in names and left != right)),
            "管理対象の異なる 2 台を選択してください。")
    links, _ = resolve(spec, records, configs, mappings)
    links = [dict(link) for link in links]
    managed = set(names.values())
    for link in links:
        for side in ("src", "dst"):
            if link[side + "_node"] in managed:
                link[side + "_if"] = port(link[side + "_if"], mappings)
    a = names[left]
    def observation(host):
        if observations is not None and host in spec["selected"]:
            return observations(host, configs[host])
        return parse(configs[host])

    observed = {a: observation(a)}
    context = dict(generation_id=None, hosts=observed, links=links)
    reasons = []
    if inspect:
        local = observed[a]
        neighbors = set()
        if "virtual_peer" in local:
            neighbors = {h for h in managed if re.search(r"(?im)^\s*virtual\s+peer-link\b", configs[h])}
        else:
            for link in links:
                for side, other in (("src", "dst"), ("dst", "src")):
                    if link[side + "_node"] == a and local["ports"].get(
                        link[side + "_if"], {}
                    ).get("effective", {}).get("vpc_peer_link"):
                        neighbors.add(link[other + "_node"])
        matches = []
        if local["status"] == "PARSED" and local["vpc_domain"]:
            for host in sorted((neighbors & managed) - {a}):
                remote = observation(host)
                if remote["status"] != "PARSED" or local["vpc_domain"] != remote["vpc_domain"]:
                    continue
                observed[host] = remote
                issue = peer_error(context, a, host)
                if not issue:
                    matches.append(host)
                    if len(matches) > 1:
                        break
                else:
                    del observed[host]
                    reasons.append(issue)
        if len(matches) == 1:
            right = next(k for k, v in names.items() if v == matches[0])
            reasons.clear()
        else:
            reasons.append("vPC 対向が複数あります。" if matches else
                           "生成範囲内で vPC Domain と peer-link が一致する対向を確認できません。")
    else:
        observed[names[right]] = observation(names[right])
    occupied = {
        (link[side + "_node"], link[side + "_if"])
        for link in links for side in ("src", "dst")
    }
    # Boundary links keep their ports reserved even outside the selected hosts.
    for link in records:
        for side, other in (("src", "dst"), ("dst", "src")):
            host = link[side + "_node"]
            if host in observed and link[other + "_node"] not in spec["selected"]:
                occupied.add((host, port(link[side + "_if"], mappings)))
    endpoints = spec.get("endpoints", {})
    used = set()
    for key in ("linux_csv", "kind_cluster_csv"):
        for row in read_csv(endpoints.get(key, ""), kind=key == "kind_cluster_csv"):
            for side in ("LEAF1", "LEAF2"):
                occupied.add((row[side], row[side + "_IF"]))
            for field in ("IP_CIDR", "IPV6_CIDR"):
                if row.get(field):
                    try:
                        used.add(ipaddress.ip_interface(row[field]).ip)
                    except ValueError:
                        require(
                            False, "既存のサーバーの IP／prefix を確認してください。"
                        )
    if not inspect:
        for text in configs.values():
            for raw in re.findall(r"(?im)^\s*(?:ip|ipv6) address\s+(\S+)", text):
                try:
                    used.add(ipaddress.ip_interface(raw).ip)
                except ValueError:
                    continue
    networks = (
        ipaddress.IPv4Network(n)
        for n in (
            *exclusions,
            *spec.get("reserved", []),
            *spec.get("assignments", {}).values(),
        )
    )
    # Ledger and allocation ranges are IPv4. Odd insertion positions fall
    # inside the merged half-open ranges, even with adjacent reservations.
    reserved = [
        boundary
        for net in ipaddress.collapse_addresses(networks)
        for boundary in (int(net.network_address), int(net.broadcast_address) + 1)
    ]
    if right is None:
        return _device(configs[a], a, observed[a], occupied, None, {}, reasons, {})
    candidates, rejected = {}, {}

    def ports(host):
        obs = observed[host]
        if obs["status"] != "PARSED":
            reasons.extend(f"{host}：{error}" for error in dict.fromkeys(obs["errors"]))
            return []
        return [
            (key, p["effective"]["vpc_id"])
            for key, p in obs["ports"].items()
            if re.fullmatch(r"Ethernet1/(?:[1-9]|[1-5]\d|6[0-4])", key)
            and (host, key) not in occupied
            and p["status"] == "PARSED"
            and p["effective"].get("vpc_id")
            and not p["effective"].get("vpc_peer_link")
        ]

    b = names[right]
    first, second = ports(a), ports(b)
    result = []
    attempted = count = 0
    hints = {}
    overlap = "接続先の SVI が Lab 管理 subnet と重複しています。Lab 変換設定を確認してください。"
    for p, vpc in first:
        for q, other in second:
            if vpc != other:
                continue
            attempted += 1
            require(
                attempted <= 256,
                "候補の組が多すぎます。CSV でポートを指定してください。",
            )
            group = pair_candidates(context, a, p, b, q)
            reasons.extend(group["reasons"])
            vlans = []
            for row in group["vlans"]:
                if not row["selectable"]:
                    if inspect:
                        rejected.setdefault(row["vlan"], row["reasons"])
                    elif len(reasons) < 8:
                        reasons.extend(
                            f"VLAN {row['vlan']}：{r}" for r in row["reasons"]
                        )
                    continue
                count += 1
                require(
                    count <= 4096, "候補 VLAN が多すぎます。CSV で指定してください。"
                )
                gw = row["gateway"]
                vlan = row["vlan"]
                if inspect:
                    # The device panel counts port pairs. Search for free IP hints only
                    # after the operator chooses to add an endpoint.
                    if gw["ipv6"] or any(_gateways(gw, 4, management)):
                        candidates.setdefault(vlan, []).append(dict(left=p, right=q, vpc=vpc))
                    else:
                        rejected[vlan] = [overlap]
                    continue
                if vlan not in hints:
                    hints[vlan] = dict(
                        vlan=vlan,
                        vrf=gw["vrf"],
                        ipv4=_suggest(gw, 4, used, reserved, management),
                        ipv6=_suggest(gw, 6, used, reserved, management),
                    )
                if hints[vlan]["ipv4"] or hints[vlan]["ipv6"]:
                    vlans.append(hints[vlan])
                elif overlap not in reasons:
                    reasons.insert(0, overlap)
            if vlans:
                result.append(dict(left=p, right=q, vpc=vpc, vlans=vlans))
    if not (result or candidates or reasons or rejected):
        reasons.append("両 Leaf で一致する未使用の vPC メンバーポートがありません。")
    if inspect:
        return _device(configs[a], a, observed[a], occupied, right, candidates, [] if candidates else reasons, rejected)
    return dict(
        pairs=result, reasons=[] if result else list(dict.fromkeys(reasons))[:8]
    )
