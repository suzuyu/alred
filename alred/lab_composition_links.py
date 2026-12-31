"""Resolve physical ports and aggregates without changing collected evidence."""

from __future__ import annotations

import re
from .lab_composition_platforms import NX, EOS, eos_port
from .lab_composition import INVALID, require
from .parsing import normalize_interface_name, is_excluded_interface
from .project import ProjectError, digest, encoded


def port(raw, mappings, kind=NX):
    """Accept the common Ethernet, Eth and Et spellings; never use the management NIC."""
    if kind == EOS:
        return eos_port(raw)
    label = normalize_interface_name(raw, mappings, "nxos")
    found = re.fullmatch(r"(?:Ethernet|Eth|Et)1/([1-9][0-9]?)", label, re.I)
    require(
        found and int(found[1]) <= 64,
        "N9Kv のデータポート Ethernet1/1～64 を指定してください。",
    )
    name = "Ethernet1/" + found[1]
    require(not is_excluded_interface(name, mappings), "除外ポートを使用できません。")
    return name


def base_id(row):
    ends = sorted((row[side + "_node"], row[side + "_if"]) for side in ("src", "dst"))
    return "base-" + digest(encoded(ends))[:24]


def port_settings(config, kind=NX):
    """Reserve ports with a configured stanza, including subinterfaces."""
    settings = {}
    active = None
    for line in config.splitlines():
        if line and not line[0].isspace():
            active = None
            match = re.fullmatch(
                r"interface\s+(?:Ethernet|Eth|Et)(\d+)(\.\d+)?\s*"
                if kind == EOS
                else r"interface\s+(?:Ethernet|Eth|Et)1/(\d+)(\.\d+)?\s*",
                line,
                re.I,
            )
            if match:
                active = settings.setdefault(
                    ("eth" if kind == EOS else "Ethernet1/") + match[1], []
                )
                if match[2]:
                    active.append("subinterface")
        elif active is not None and line.strip() and not line.strip().startswith("!"):
            active.append(line.strip())
    return settings


def resolve(spec, records, configs, mappings):
    """Return canonical physical rows, cross-checked bundles and pending settings."""
    names = {h: h for h in spec["selected"]}
    names.update({item["id"]: item["hostname"] for item in spec.get("nodes", [])})
    occupied = {}
    removed = set(spec.get("removed_links", []))
    edges = {}
    result = []
    pending = []
    kinds = {n["hostname"]: n.get("kind", NX) for n in spec.get("nodes", [])}
    manual = {
        n["hostname"]: digest(n["config"])
        for n in spec.get("nodes", [])
        if n.get("config")
    }
    # Only new cables and bundles need the configured port stanzas.
    settings = {}

    def configured_ports(host):
        if host not in settings:
            settings[host] = port_settings(configs[host], kinds.get(host, NX))
        return settings[host]

    def check_port(endpoint, ident, ok, message):
        if not ok:
            error = ProjectError(INVALID, message)
            error.lab_focus = dict(hosts=[endpoint[0]], port=endpoint[1], link_id=ident)
            raise error

    def reserve(endpoint, ident):
        check_port(endpoint, ident,
            endpoint not in occupied,
            f"{ident} の {endpoint[0]} {endpoint[1]} は {occupied.get(endpoint)} で使用中です。",
        )
        occupied[endpoint] = ident

    for row in records:
        ident = base_id(row)
        a, b = row["src_node"], row["dst_node"]
        if ident in removed:
            require(
                a in spec["selected"] and b in spec["selected"],
                "対象外の結線は削除できません。",
            )
            removed.remove(ident)
            continue
        pair = []
        for side, host in (("src", a), ("dst", b)):
            if host in spec["selected"]:
                endpoint = (
                    host,
                    port(row[side + "_if"], mappings),
                )
                reserve(endpoint, ident)
                pair.append(endpoint)
        if len(pair) == 2:
            edges[ident] = pair
            result.append(row)
    require(not removed, "除去する基準結線が変更されています。")
    for link in sorted(spec.get("links", []), key=lambda l: l["id"]):
        ident = link["id"]
        require(not ident.startswith("base-"), "base- は基準結線の予約 ID です。")
        pair = []
        for side in ("a", "b"):
            endpoint = link.get(side, {})
            host = names.get(endpoint.get("node"))
            require(host, f"{ident} の両端に生成対象の機器を指定してください。")
            interface = port(endpoint.get("port", ""), mappings, kinds.get(host, NX))
            configured = configured_ports(host).get(interface)
            if configured:
                check_port((host, interface), ident,
                    endpoint.get("confirm_sha256") == digest(encoded(configured))
                    or host in manual
                    and endpoint.get("confirm_sha256") == manual[host],
                    f"{ident} の {host} {interface} は設定済みです。内容を再確認してください。",
                )
            reserve((host, interface), ident)
            pair.append((host, interface))
        (a, p), (b, q) = sorted(pair)
        require(a != b, f"{ident} の接続先には異なる機器が必要です。")
        edges[ident] = pair
        result.append(
            dict(
                src_node=a,
                src_if=p,
                dst_node=b,
                dst_if=q,
                protocol="lab-intent",
                confidence="high",
                evidence=ident,
                remote_mgmt_ip="",
                rule_name="",
                warning="",
            )
        )
        pending.append(
            dict(
                id=ident,
                mode=link.get("mode", "cable-only"),
                endpoints=[f"{a}:{p}", f"{b}:{q}"],
            )
        )

    member_ids = set()
    used_groups = set()
    bundles = []
    for bundle in sorted(spec.get("bundles", []), key=lambda b: b["id"]):
        ident = bundle["id"]
        groups = {}
        for side in ("a", "b"):
            item = bundle.get(side, {})
            host = names.get(item.get("node"))
            number = item.get("number")
            require(
                kinds.get(host) != EOS,
                "cEOS の集約は未対応です。物理結線を選んでください。",
            )
            require(
                host and number and host not in groups,
                f"{ident} の両端と各番号を指定してください。",
            )
            require(
                (host, number) not in used_groups,
                f"{host} の Po{number} が重複しています。",
            )
            used_groups.add((host, number))
            groups[host] = number
        members = bundle.get("members", [])
        require(members, f"{ident} のメンバーを選択してください。")
        modes = set()
        for host, number in groups.items():
            declared = {
                port
                for member in members
                for owner, port in edges.get(member, [])
                if owner == host
            }
            attached = {
                port
                for port, commands in configured_ports(host).items()
                if any(
                    re.match(rf"channel-group {number}\b", line) for line in commands
                )
            }
            require(
                attached <= declared,
                f"{host} の既存 Po{number} メンバーが不足しています。",
            )
        vlans = set()
        for member in members:
            require(
                member in edges and member not in member_ids,
                f"{ident} のメンバーが未登録または重複しています。",
            )
            member_ids.add(member)
            require(
                {host for host, _ in edges[member]} == set(groups),
                f"{ident} の結線の両端が一致しません。",
            )
            for host, interface in edges[member]:
                for command in configured_ports(host).get(interface, []):
                    if command.startswith("switchport trunk allowed vlan "):
                        vlans.add(command)
                    if command in ("switchport", "no switchport"):
                        modes.add("l2" if command == "switchport" else "l3")
                    if command.startswith("channel-group "):
                        match = re.fullmatch(
                            r"channel-group (\d+)(?: mode (active|passive|on))?",
                            command,
                        )
                        require(
                            match
                            and int(match[1]) == groups[host]
                            and (match[2] in ("active", "passive"))
                            == (bundle.get("mode", "lacp") == "lacp"),
                            f"{host} {interface} の既存集約設定と競合しています。",
                        )
        modes.update(
            l["mode"]
            for l in spec.get("links", [])
            if l["id"] in members and l.get("mode") in ("l2", "l3")
        )
        require(len(vlans) <= 1, f"{ident} の allowed VLAN が不一致です。")
        require(len(modes) <= 1, f"{ident} に L2 と L3 を混在できません。")
        bundles.append(
            dict(
                id=ident,
                ends=groups,
                members=sorted(members),
                mode=bundle.get("mode", "lacp"),
                added=sum(not m.startswith("base-") for m in members),
                total=len(members),
            )
        )
    return result, dict(
        links=pending,
        bundles=bundles,
        removed_links=sorted(spec.get("removed_links", [])),
    )
