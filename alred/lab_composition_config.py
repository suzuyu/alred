"""Generate additions only after checking both ends, peers and ownership."""

from collections import defaultdict
import ipaddress
import re
from .project import digest
from .lab_composition import require
from .lab_composition_links import base_id
from .lab_composition_templates import selections, FUNCTIONS
from .lab_composition_allocations import allocate, changes
from .lab_composition_platforms import EOS


def node_lines(record, pair=None):
    features = record["renderers"]
    v = record["values"]
    lines = []
    if "ospf" in features:
        lines += [
            "feature ospf",
            "router ospf UNDERLAY",
            f"  router-id {v['router_id']}",
        ]
    if "evpn" in features:
        if "vtep" in features:
            lines += ["feature nv overlay", "feature vn-segment-vlan-based"]
        lines += ["nv overlay evpn"]
    if "vtep" in features:
        lines += ["interface loopback1", f"  ip address {v['loopback']}/32"]
        if "ospf" in features:
            lines += ["  ip router ospf UNDERLAY area 0.0.0.0"]
        lines += [
            "interface nve1",
            "  no shutdown",
            "  host-reachability protocol bgp",
            "  source-interface loopback1",
        ]
    if "vpc" in features:
        local, remote = pair
        lines += [
            "feature vpc",
            f"vpc domain {v['domain']}",
            f"  peer-keepalive destination {remote} source {local} vrf management",
        ]
    if "asn" in v:
        lines += ["feature bgp", f"router bgp {v['asn']}"]
        if "router_id" in v:
            lines.append(f"  router-id {v['router_id']}")
        if "evpn" in features:
            lines.append("  address-family l2vpn evpn")
        peers = defaultdict(list)
        for fn, key, af in (
            ("rr-evpn", "evpn_peer", "l2vpn evpn"),
            ("rr-underlay", "underlay_peer", "ipv4 unicast"),
        ):
            if fn in features:
                peers[v[key]].append(af)
        if "ebgp" in features:
            require(
                v["asn"] != v["remote_as"] and v["external_peer"] not in peers,
                "外部 peer と RR の peer／AS を確認してください。",
            )
            peers[v["external_peer"]].append("ipv4 unicast")
        for peer, afs in sorted(peers.items()):
            internal = peer != v.get("external_peer")
            require(
                peer not in (v.get("router_id"), v.get("loopback")),
                "peer が自機と同じアドレスです。",
            )
            lines.extend(
                [
                    f"  neighbor {peer}",
                    f"    remote-as {v['asn'] if internal else v['remote_as']}",
                ]
            )
            for af in afs:
                lines.append(f"    address-family {af}")
                if internal:
                    lines.append("      route-reflector-client")
    return lines


def stanza(config, interface):
    key = interface.lower()
    pattern = re.escape(key)
    if key.startswith("ethernet"):
        pattern = r"(?:et|eth|ethernet)" + re.escape(key[8:])
    if key.startswith("port-channel"):
        pattern = r"(?:po|port-channel)" + re.escape(key[12:])
    require(
        not re.search(r"(?im)^interface\s+" + pattern + r"\.", config),
        f"{interface} に既存のサブインターフェースがあります。",
    )
    groups = []
    current = None
    for line in config.splitlines():
        if line and not line[0].isspace():
            current = None
            if re.fullmatch(r"interface\s+" + pattern, line.strip(), re.I):
                current = []
                groups.append(current)
        elif current is not None and line.strip() and not line.strip().startswith("!"):
            current.append(line.strip())
    require(len(groups) <= 1, f"{interface} の既存ブロックが重複しています。")
    return groups[0] if groups else []


def trunk(vlan):
    return [
        "switchport",
        "switchport mode trunk",
        f"switchport trunk allowed vlan {vlan}",
        "no shutdown",
    ]


def eos_delta(spec, name):
    """Recreate EOS-owned lines independently for the transfer boundary."""
    n = next(n for n in spec["nodes"] if n["hostname"] == name)
    from .lab_composition_platforms import eos_port

    params = selections(spec, {})
    lines = []
    for link in sorted(spec.get("links", []), key=lambda l: l["id"]):
        if not link.get("features"):
            continue
        for side in ("a", "b"):
            end = link[side]
            if end["node"] == n["id"]:
                from .lab_composition_templates import dereference, typed

                vlan = typed(
                    dereference(
                        params[link["id"]]["values"]["vlan"],
                        spec.get("parameters", {}),
                        name,
                    ),
                    "vlan",
                    name,
                )
                lines.append("interface Ethernet" + eos_port(end["port"])[3:])
                lines.extend("  " + line for line in trunk(vlan))
    return lines


def append(config, lines):
    return config.rstrip() + "\n!\n" + "\n".join(lines) + "\n" if lines else config


def generate(spec, expectations, configs, hosts, links, summary, subnet, context):
    chosen = selections(spec, expectations)
    for section in ("links", "bundles"):
        for row in spec.get(section, []):
            if row["id"] in chosen:
                require(
                    chosen[row["id"]]["section"] == section,
                    f"{row['id']} の所有 ID は対象区分をまたいで使えません。",
                )
    if (
        not chosen
        and not context.get("previous_assignments")
        and not context.get("previous_interfaces")
    ):
        require(not spec.get("assignments"), "未使用の割当が残っています。")
        return {}, {}
    fixed = allocate(spec, chosen, configs, subnet, context)
    nodes = {n["id"]: n for n in spec.get("nodes", [])}
    labels = {key: n["hostname"] for key, n in nodes.items()}
    names = {**{n: n for n in spec["selected"]}, **labels}
    by_host = {n["hostname"]: n for n in nodes.values()}
    require(
        not any(
            name in chosen and chosen[name]["section"] != "nodes" for name in nodes
        ),
        "機器と結線の所有 ID が重複しています。",
    )
    pairs = defaultdict(list)
    for key, n in nodes.items():
        vpc = "vpc" in chosen.get(key, {}).get("renderers", [])
        require(vpc == bool(n.get("pair")), f"{key} の vPC ペアを確認してください。")
        if vpc:
            pairs[n["pair"]].append(key)
    pairing = {}
    peer_groups = set()
    domains = {
        int(v)
        for text in configs.values()
        for v in re.findall(r"(?im)^vpc domain\s+([0-9]{1,4})\s*$", text)
    }
    for pair, members in pairs.items():
        require(len(members) == 2, f"{pair} の vPC ペアは 2 台必要です。")
        left, right = members
        domain = chosen[left]["values"]["domain"]
        require(
            chosen[right]["values"]["domain"] == domain
            and domain not in domains
            and nodes[left].get("fabric") == nodes[right].get("fabric")
            and nodes[left].get("site") == nodes[right].get("site"),
            f"{pair} のドメイン番号・所属が一致しないか重複しています。",
        )
        domains.add(domain)
        groups = [
            b
            for b in spec.get("bundles", [])
            if b.get("features") and {b["a"]["node"], b["b"]["node"]} == set(members)
        ]
        require(
            len(groups) == 1,
            f"{pair} の peer-link 用 LACP 集約を 1 件指定してください。",
        )
        peer_groups.add(groups[0]["id"])
        for a, b in ((left, right), (right, left)):
            pairing[a] = (
                hosts[names[a]]["ansible_host"],
                hosts[names[b]]["ansible_host"],
            )
    delta = defaultdict(list)
    owners = defaultdict(list)
    evidence = {}

    def emit(host, owner, lines):
        if lines:
            delta[host].extend(lines)
            owners[host].append(owner)

    for key, record in sorted(chosen.items()):
        if record["section"] != "nodes":
            continue
        host = names[key]
        lines = node_lines(record, pairing.get(key))
        emit(host, key, lines)
        evidence[host] = dict(
            desired=expectations.get(host, {}),
            generated={v: k in record["renderers"] for k, v in FUNCTIONS.items()},
            observed=None,
            reason="未収集。稼働状態と正常性は未判定です。",
        )
    ports = {
        r["evidence"] if r.get("protocol") == "lab-intent" else base_id(r): [
            (r["src_node"], r["src_if"]),
            (r["dst_node"], r["dst_if"]),
        ]
        for r in links
    }
    aggregated = {key for b in summary["bundles"] for key in b["members"]}
    changes_by_end = []

    def interface(host, port, commands, owner, *, existing=False):
        config = configs[host]
        current = stanza(config, port)
        require(
            not re.search(r"(?im)^\s*interface\s+range\b", config),
            f"{owner} {host} に未解釈の範囲設定があります。",
        )
        if current:
            require(
                existing
                and len(current) == len(set(current))
                and set(current) <= set(commands)
                and set(commands) - set(current) <= {"no shutdown"},
                f"{owner} {host} {port} の既存設定と競合しています。",
            )
        if not current:
            require(
                not existing or not port.startswith("Ethernet"),
                f"{owner} {host} {port} の既存メンバー設定が不足しています。",
            )
            emit(host, owner, ["interface " + port, *["  " + c for c in commands]])
        changes_by_end.append(
            dict(
                owner=owner,
                host=host,
                interface=port,
                before=current,
                after=current or commands,
                changed=not current,
            )
        )

    for key, record in sorted(chosen.items()):
        if record["section"] != "links":
            continue
        require(key not in aggregated, f"{key} の物理設定と集約設定が重複しています。")
        ends = sorted(ports[key])
        v = record["values"]
        ospf = [
            "ospf" in chosen.get(by_host.get(h, {}).get("id"), {}).get("renderers", [])
            for h, _ in ends
        ]
        for index, (host, port) in enumerate(ends):
            if by_host.get(host, {}).get("kind") == EOS:
                port = "Ethernet" + port[3:]
            if "subnet" in v:
                addr = ipaddress.IPv4Network(v["subnet"])[index]
                commands = ["no switchport", f"ip address {addr}/31"]
                if all(ospf):
                    commands += [
                        "ip router ospf UNDERLAY area 0.0.0.0",
                        "ip ospf network point-to-point",
                    ]
                commands.append("no shutdown")
            else:
                commands = trunk(v["vlan"])
            interface(host, port, commands, key)
    enabled = set()
    for bundle in summary["bundles"]:
        key = bundle["id"]
        if key not in chosen:
            continue
        vlan = chosen[key]["values"]["vlan"]
        inherited = any(m.startswith("base-") for m in bundle["members"])
        for host, number in sorted(bundle["ends"].items()):
            if host not in enabled and not re.search(
                r"(?m)^feature lacp\s*$", configs[host]
            ):
                require(
                    not re.search(r"(?m)^no feature lacp\b", configs[host]),
                    f"{host} で LACP が禁止されています。",
                )
                emit(host, key, ["feature lacp"])
            enabled.add(host)
            po = f"port-channel{number}"
            require(
                not inherited or stanza(configs[host], po),
                f"{host} {po} の集約設定を確認できません。",
            )
            commands = trunk(vlan)
            if key in peer_groups:
                commands += ["vpc peer-link"]
            interface(host, po, commands, key, existing=inherited)
            for member in bundle["members"]:
                for name, p in ports[member]:
                    if name == host:
                        interface(
                            host,
                            p,
                            [f"channel-group {number} mode active", "no shutdown"],
                            key,
                            existing=member.startswith("base-"),
                        )
    old = {
        (r["host"], r["interface"]): r for r in context.get("previous_interfaces", [])
    }
    for row in changes_by_end:
        prior = old.pop((row["host"], row["interface"]), None)
        if prior:
            row.update(before=prior["after"], changed=prior["after"] != row["after"])
    for prior in old.values():
        if not prior["after"]:
            continue
        changes_by_end.append(
            dict(prior, before=prior["after"], after=[], changed=True)
        )
    result = {host: append(configs[host], lines) for host, lines in delta.items()}
    diff = {
        h: dict(
            owners=sorted(set(owners[h])),
            before_sha256=digest(configs[h]),
            after_sha256=digest(text),
            added=delta[h],
        )
        for h, text in result.items()
    }
    return result, dict(
        renderer_version=1,
        settings=chosen,
        assignments=fixed,
        assignment_scope=dict(vrf="default", address_space="lab", owners=sorted(fixed)),
        unconfigured=[
            row["id"]
            for row in summary.get("links", [])
            if row["id"] not in chosen
            and not any(
                b["id"] in chosen and row["id"] in b["members"]
                for b in summary["bundles"]
            )
        ],
        assignment_changes=changes(context.get("previous_assignments", {}), fixed),
        feature_evidence=evidence,
        config_changes=diff,
        interfaces=changes_by_end,
    )
