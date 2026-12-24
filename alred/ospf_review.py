"""NX-OS P2P evidence comparisons. Render bounded review text, never apply it."""

from collections import defaultdict
from dataclasses import dataclass, replace
from ipaddress import IPv4Interface
import re

from .parsing import parse_lldp_file
from .health.parsers import _parse_ospf_neighbors, ParserError


def port(value):
    m = re.fullmatch(
        r"Eth(?:ernet)?([1-9][0-9]{0,3}/[1-9][0-9]{0,3}(?:/[1-9][0-9]{0,3})?)",
        value,
        re.I,
    )
    return "Ethernet" + m[1] if m else ""


def links(host, lines):
    for row in parse_lldp_file("\n".join(lines), host, "nxos", {}):
        local, remote = port(row["src_if"]), port(row["dst_if"])
        if local and remote:
            yield local, row["dst_node"], remote


@dataclass(frozen=True)
class Config:
    ip: IPv4Interface
    area: str
    process: str
    hello: int | None
    dead: int | None


def _one(body, prefix, pattern, optional=False):
    values = [line for line in body if line.startswith(prefix)]
    if not values and optional:
        return None
    if len(values) != 1 or not (match := re.fullmatch(pattern, values[0])):
        raise ValueError
    return match[1]


def _section(lines, interface):
    sections = []
    active = False
    for line in lines:
        if line and not line[0].isspace():
            active = (
                line.startswith("interface ") and port(line[10:].strip()) == interface
            )
            if active:
                sections.append([])
        elif active:
            sections[-1].append(line.strip())
    return sections[0] if len(sections) == 1 else []


def _timer(body, name):
    prefix = "ip ospf " + name + "-interval"
    value = _one(body, prefix, prefix + r" ([1-9][0-9]{0,4})", True)
    if value and int(value) > 65535:
        raise ValueError
    return int(value) if value else None


def config(lines, interface):
    body = _section(lines, interface)
    networks = [line for line in body if line.startswith("ip ospf network ")]
    if networks != ["ip ospf network point-to-point"] or any(
        line.startswith(("vrf ", "shutdown", "ip unnumbered", "no ip ospf", "inherit ", "ip ospf passive"))
        for line in body
    ):
        return None
    try:
        ip = IPv4Interface(_one(body, "ip address ", r"ip address ([0-9.]+/31)"))
        binding = _one(
            body, "ip router ospf ", r"ip router ospf ([\w.-]+ area [0-9.]+)"
        )
        process, area = binding.split(" area ")

        return Config(ip, area, process, _timer(body, "hello"), _timer(body, "dead"))
    except ValueError:
        return None


def _settings_note(lines, host, interface):
    label = f"{host} {interface}"
    if not lines:
        return f"{label}　設定資料なし（show running-config の該当ポートを確認してください）"
    section = _section(lines, interface)
    if not section:
        return f"{label}　設定の対象ポートを一意に確認できません"
    try:
        hello, dead = (_timer(section, name) for name in ("hello", "dead"))
    except ValueError:
        return f"{label}　タイマー設定を一意に確認できません"
    return f"{label}　Hello / Dead 設定 {hello or '明記なし'} / {dead or '明記なし'} 秒"


def timers(lines, interface):
    active = False
    values = []
    for line in lines:
        if line and not line[0].isspace():
            active = port(line.split()[0]) == interface
        if active and (
            m := re.search(
                r"Timer intervals configured,? +Hello (\d{1,5}), +Dead (\d{1,5})\b",
                line,
                re.I,
            )
        ):
            values.append((int(m[1]), int(m[2])))
    return values[0] if len(values) == 1 else (None, None)


def _partial_pair(pair, configs, data, complete):
    notes = ["双方向の LLDP は一致。両端の P2P・IPv4 /31 設定は未確認。"]
    missing = False
    readings = []
    for (host, interface), cfg in zip(pair, configs):
        lines = data("current", host, "show running-config")
        note = _settings_note(lines, host, interface)
        if complete and cfg:
            table = data("current", host, "show ip ospf neighbors")
            if table and neighbor(table, interface, cfg) == ("なし", None):
                note += "。P2P 隣接欠落"
                missing = True
        if complete:
            actual = timers(data("current", host, "show ip ospf interface"), interface)
            if all(v and v <= 65535 for v in actual):
                readings.append(actual)
                note += f"。Hello / Dead 実効値 {actual[0]} / {actual[1]} 秒"
        notes.append(note)
    if len(readings) == 2:
        differences = [
            name for name, a, b in zip(("Hello", "Dead"), *readings) if a != b
        ]
        notes.append(
            "実効値の差　" + "、".join(differences) + "。原因は未確定。"
            if differences else "Hello / Dead の実効値は一致。"
        )
    else:
        notes.append("対向とのタイマー差は未確認。")
    return missing, notes


def neighbor(lines, interface, cfg):
    try:
        result, _ = _parse_ospf_neighbors("\n".join(lines))
    except ParserError:
        return None
    process = result["routing_neighbors"]["ospf"]["processes"].get(
        cfg.process + "@default"
    )
    if not process or process["reported_total"] != len(process["neighbors"]):
        return None
    matches = [
        n for n in process["neighbors"].values() if port(n["interface"]) == interface
    ]
    if not matches:
        return ("なし", None) if process["total_observed"] else None
    if len(matches) == 1:
        return matches[0]["state"], matches[0]["address"]
    return None


def _candidate(pair, current, previous, observations, issue):
    if not all(previous) or any(
        not o
        or o[0]
        not in {"なし", "DOWN", "INIT", "EXSTART", "EXCHANGE", "LOADING", "2WAY"}
        for o in observations
    ):
        return None
    changed = [i for i in range(2) if previous[i] != current[i]]
    if len(changed) != 1:
        return None
    (i,) = changed
    other = previous[1 - i]
    old, new = previous[i], current[i]
    host, interface = pair[i]
    if (
        old.area != other.area
        or old.ip.network != other.ip.network
        or old.ip.ip == other.ip.ip
    ):
        return None
    if issue == "IPv4":
        if old.ip == new.ip or old != replace(new, ip=old.ip):
            return None
        forward, reverse = f"ip address {old.ip}", f"ip address {new.ip}"
    else:
        if old.dead == new.dead or replace(new, dead=old.dead) != old:
            return None

        def dead(c):
            return (
                f"ip ospf dead-interval {c.dead}"
                if c.dead
                else "no ip ospf dead-interval"
            )

        forward, reverse = dead(old), dead(new)
    return dict(
        reason=f"{host} {interface} の {issue} を両端 FULL 時の設定へ戻す",
        forward=f"interface {interface}\n  {forward}",
        rollback=f"interface {interface}\n  {reverse}",
    )


def compare(documents, complete):
    """Compare only unique reciprocal LLDP endpoints in the selected run."""
    index = {}
    edges = defaultdict(set)
    facts, repairs = [], []
    for number, info, lines in documents:
        period, host, cmd = info
        key = period, host, cmd
        index[key] = (number, lines) if key not in index else None
        if period == "current" and cmd == "show lldp neighbors detail":
            for local, peer, remote in links(host, lines):
                edges[host, local].add((peer, remote))
    # A port with multiple sources is ambiguous even if one of them is reciprocal.
    inbound = defaultdict(set)
    for src, destinations in edges.items():
        for dst in destinations:
            inbound[dst].add(src)
    reviewed = set()
    incomplete = []
    gaps = []
    for a, destinations in sorted(edges.items()):
        if len(destinations) != 1:
            continue
        (b,) = destinations
        if (
            a >= b
            or a[0] == b[0]
            or edges.get(b) != {a}
            or inbound[b] != {a}
            or inbound[a] != {b}
        ):
            continue
        pair = (a, b)
        used = set()

        def data(period, host, cmd):
            record = index.get((period, host, cmd))
            if not record:
                return []
            used.add(record[0])
            return record[1]

        def endpoints(period):
            return [config(data(period, h, "show running-config"), p) for h, p in pair]

        def states(period, configs):
            return [
                neighbor(data(period, h, "show ip ospf neighbors"), p, c) if c else None
                for (h, p), c in zip(pair, configs)
            ]

        if not all(data("current", h, "show lldp neighbors detail") for h, _ in pair):
            continue
        current = endpoints("current")
        reviewed.update(pair)
        if not all(current):
            if len(gaps) < 4:
                missing, notes = _partial_pair(pair, current, data, complete)
                group = gaps if missing else incomplete
                if len(group) < 4:
                    group.append(dict(evidence=sorted(used), lines=notes))
            continue
        obs = states("current", current)
        before = endpoints("earlier")
        old_obs = states("earlier", before)
        healthy = all(before) and all(
            old_obs[i] == ("FULL", str(before[1 - i].ip.ip)) for i in range(2)
        )
        measured = [data("current", h, "show ip ospf interface") for h, _ in pair]
        observed = [timers(lines, p) for lines, (_, p) in zip(measured, pair)]
        unreadable = any(lines and not all(t) for lines, t in zip(measured, observed))
        conflict = any(
            cfg is not None and actual is not None and cfg != actual
            for c, t in zip(current, observed)
            for cfg, actual in zip((c.hello, c.dead), t)
        )
        dead = [t[1] or c.dead for t, c in zip(observed, current)]
        hello = [t[0] or c.hello for t, c in zip(observed, current)]
        x, y = current
        issues = []
        if x.ip.network != y.ip.network or x.ip.ip == y.ip.ip:
            issues.append("IPv4")
        if x.area != y.area:
            issues.append("Area")
        for label, values in (("Hello", hello), ("Dead", dead)):
            field = label.lower()
            if all(values):
                if values[0] != values[1]:
                    issues.append(label)
            elif getattr(x, field) != getattr(y, field) or (
                healthy and any(getattr(old, field) != getattr(new, field)
                                for old, new in zip(before, current))
            ):
                issues.append(f"{label} 設定差（実効値未確認）")
        details = [
            f"{h} {p}　{c.ip}　Area {c.area}　Hello / Dead {hello[i] or '?'} / {dead[i] or '?'} 秒"
            f"（{'実効値' if observed[i][0] else '設定値'}）　{obs[i][0] if obs[i] else '隣接不明'}"
            for i, ((h, p), c) in enumerate(zip(pair, current))
        ]
        verdict = (
            "不整合候補　" + "、".join(issues) if issues else "比較可能な範囲に差なし"
        )
        if issues and all("未確認" in issue for issue in issues):
            verdict = "、".join(issues) + "。実効タイマーの不一致は未確定"
        if any(o and o[0] == "なし" for o in obs):
            verdict = "P2P 隣接欠落。" + verdict
        if conflict:
            verdict += "。設定値と実効値が矛盾"
        if unreadable:
            verdict += "。実効タイマーの記録を照合できません"
        if healthy:
            for (h, p), c in zip(pair, before):
                details.append(
                    f"正常時 {h} {p}　{c.ip}　Dead 設定 {c.dead or '明記なし'}　FULL"
                )
            verdict += "。以前は両端 FULL"
        else:
            verdict += "。以前の両端 FULL は未確認"
        # Reserve the bounded comparison space for anomalies, not healthy links.
        if not issues and not conflict and not unreadable and all(o and o[0] == "FULL" for o in obs):
            if not facts:
                facts.append(dict(evidence=sorted(used), lines=details + [verdict]))
            continue
        facts.append(dict(evidence=sorted(used), lines=details + [verdict]))
        if (
            complete
            and healthy
            and not (conflict or unreadable)
            and issues in (["IPv4"], ["Dead"], ["Dead 設定差（実効値未確認）"])
        ):
            candidate = _candidate(pair, current, before, obs, issues[0])
            if candidate:
                candidate["evidence"] = sorted(used)
                repairs.append(candidate)
        if len(facts) == 16:
            break
    facts.extend((gaps + incomplete)[:min(4, 16 - len(facts))])
    if not facts:
        facts.append(
            dict(
                evidence=[],
                lines=["双方向に一致する LLDP の機器・ポートを一意に照合できません。"],
            )
        )
    if complete and len(facts) < 16:
        facts.extend(_unpaired(index, reviewed, 16 - len(facts)))
    if not complete:
        facts.append(
            dict(evidence=[], lines=["抜粋が分割されています。復元案は提示しません。"])
        )
    return facts, repairs


def _unpaired(index, reviewed, limit):
    """Show local observations even when reciprocal LLDP cannot be verified."""
    for (period, host, cmd), record in index.items():
        if not record or period != "current" or cmd != "show running-config":
            continue
        number, lines = record
        table = index.get((period, host, "show ip ospf neighbors"))
        if not table:
            continue
        ports = {port(line[10:].strip()) for line in lines if line.startswith("interface ")}
        for name in sorted(ports - {""}):
            if (host, name) in reviewed:
                continue
            cfg = config(lines, name)
            if not cfg or neighbor(table[1], name, cfg) != ("なし", None):
                continue
            yield dict(evidence=sorted([number, table[0]]), lines=[
                f"{host} {name}　P2P 隣接欠落。Hello / Dead 設定 "
                f"{cfg.hello or '明記なし'} / {cfg.dead or '明記なし'} 秒。"
                "対向とのタイマー差は未確認。両端の設定と LLDP を追加してください。"
            ])
            limit -= 1
            if not limit:
                return
