"""Project an authorized allocation snapshot without altering allocation semantics."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from ipaddress import ip_address, ip_interface, ip_network
import json

from .desired_state import effective

USED = {"config", "arp", "nd", "evpn"}
RESERVED = {"default", "management"}


def hierarchy(space, members, project, settings, targets):
    """Only a scope common to all selected placements can supply the default."""
    path = ["vrf:" + space["key"]]
    for field in ("scope", "site_id"):
        candidates = {m[field] for m in members}
        if len(candidates) == 1:
            path.extend(candidates)
    path.append(project)
    result = {}
    for af, default in (
        (
            "4",
            {"management": [24], "underlay": [16, 18, 24]}.get(
                space["layer"], [16, 24]
            ),
        ),
        ("6", [48, 64]),
    ):
        result[af] = dict(lengths=default, source="組込")
        for key in path:
            lengths = settings.get(key, {}).get(space["layer"] + af)
            if lengths:
                result[af] = dict(lengths=lengths, source=targets[key]["name"])
                break
    return result


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def boundaries(net):
    return (
        [str(net.network_address), str(net.broadcast_address)]
        if net.version == 4 and net.prefixlen < 31
        else []
    )


def summarize(cidr, facts):
    """Sparse host table. All cardinalities that can exceed JS safe integers are strings."""
    net = ip_network(cidr)
    edges = boundaries(net)
    target = net.num_addresses - len(edges)
    grouped = defaultdict(list)
    for fact in facts:
        addr = ip_address(fact["ip"])
        if addr in net:
            grouped[addr].append(fact)
    used = reference = 0
    hosts = []
    for addr in sorted(grouped):
        rows = grouped[addr]
        ip = str(addr)
        edge = (
            ("ネットワーク" if ip == edges[0] else "ブロードキャスト")
            if ip in edges
            else ""
        )
        live = any(row["kind"] in USED for row in rows)
        if not edge:
            used += int(live)
            reference += int(not live)
        hosts.append(
            dict(
                ip=ip,
                edge=edge,
                status="edge" if edge else "used" if live else "reference",
                evidence=rows,
                alerts=conflicts(rows, edge),
            )
        )
    stats = dict(
        target=str(target),
        used=used,
        reference=reference,
        unseen=str(target - used - reference),
        rate=format(Decimal(used * 100) / target, ".2f"),
    )
    return dict(cidr=str(net), af=net.version, edges=edges, stats=stats, hosts=hosts)


def aggregate_stats(cidr, segments):
    """Each segment contributes just the positions it owns by longest match."""
    total = ip_network(cidr).num_addresses
    area = sum(int(s["coverage"]["area"]) for s in segments)
    excluded = sum(s["coverage"]["excluded"] for s in segments)
    target = total - excluded
    used = sum(s["stats"]["used"] for s in segments)
    reference = sum(s["stats"]["reference"] for s in segments)
    return dict(
        target=str(target),
        used=used,
        reference=reference,
        unseen=str(target - used - reference),
        rate=format(Decimal(used * 100) / target, ".2f"),
        area=str(area),
        inside=str(area - excluded - used - reference),
        outside=str(total - area),
    )


def conflicts(rows, edge):
    alerts = ["境界に記録あり"] if edge else []
    local = [r for r in rows if r["kind"] in ("arp", "nd")]
    if len({r["mac"] for r in local if r.get("mac")}) > 1:
        stamps = [datetime.fromisoformat(r["at"]) for r in local if r.get("at")]
        if len(stamps) != len(local):
            alerts.append("異なる MAC・観測時刻未確認")
        elif (max(stamps) - min(stamps)).total_seconds() > 300:
            alerts.append("時刻差のある MAC 変更・移動を確認")
        else:
            alerts.append("異なる MAC の競合候補・移動時刻を確認")
    if any(r["kind"] == "evpn" for r in rows):
        alerts.append("EVPN 広告・学習元を確認")
    if len({r.get("host") for r in rows if r["kind"] == "config"}) > 1:
        alerts.append("複数機器の設定・Anycast や vPC の共有を確認")
    return alerts


def host_rows(segment, *, full=False):
    net = ip_network(segment["cidr"])
    known = {row["ip"]: row for row in segment["hosts"]}
    for edge, label in zip(segment["edges"], ("ネットワーク", "ブロードキャスト")):
        known.setdefault(
            edge, dict(ip=edge, status="edge", edge=label, evidence=[], alerts=[])
        )
    if full and net.version == 4:
        for addr in net:
            ip = str(addr)
            yield known.get(ip) or dict(
                ip=ip, status="unseen", edge="", evidence=[], alerts=[]
            )
    else:
        yield from sorted(known.values(), key=lambda r: ip_address(r["ip"]))


def compare(before, after, cidr, *, common=True):
    if before["id"] == after["id"] or datetime.fromisoformat(
        before["at"]
    ) >= datetime.fromisoformat(after["at"]):
        raise ValueError("基準より新しい別の世代を選択してください。")
    a, b = ({tuple(k) for k in g["success"]} for g in (before, after))
    shared = a & b
    if not a or not b or (common and not shared):
        raise ValueError("比較可能な取得結果がありません。")

    def measured(generation):
        rows = [
            f
            for f in generation["facts"]
            if f["kind"] in USED
            and (not common or (f["device"], f["source"]) in shared)
        ]
        return {
            r["ip"]: r["evidence"]
            for r in summarize(cidr, rows)["hosts"]
            if not r["edge"]
        }

    old, new = measured(before), measured(after)

    def changes(field):
        def values(records):
            return {r[field] for r in records if r.get(field)}

        return sorted(
            ip
            for ip in new.keys() & old.keys()
            if values(old[ip])
            and values(new[ip])
            and values(old[ip]) != values(new[ip])
        )

    return dict(
        before=len(old),
        after=len(new),
        devices=len({d for d, _ in shared}),
        coverage_changed=a != b,
        added=sorted(new.keys() - old.keys(), key=ip_address),
        missing=sorted(old.keys() - new.keys(), key=ip_address),
        mac=changes("mac"),
        port=changes("interface"),
    )


def _layer(vrf, rows):
    if vrf.casefold() == "management" or (
        rows
        and all(r["interface"].lower().startswith(("mgmt", "management")) for r in rows)
    ):
        return "management"
    if vrf.casefold() == "default":
        return "underlay"
    if rows and not any(
        r.get("l2vni") or r.get("l3vni") or r.get("vlan") for r in rows
    ):
        return "other"
    return "overlay"


def _intent(documents):
    for fabric, doc in documents.items():
        for row in doc["spec"]["l2vnis"]:
            for hostname in row["targets"]["devices"]:
                placement = effective(row, hostname)
                svi = placement.get("svi") or {}
                for af in (4, 6):
                    for address in svi.get(f"ipv{af}_addresses", []):
                        ip = ip_interface(address)
                        yield dict(
                            fabric_id=fabric,
                            vrf=placement.get("vrf") or "default",
                            subnet=str(ip.network),
                            gateway=str(ip),
                            interface="Vlan" + str(placement.get("vlan", "")),
                            l2vni=row["vni"],
                            vlan=placement.get("vlan"),
                            origin="希望",
                            revision=doc["metadata"]["revision"],
                            host=hostname,
                        )


def _candidates(spaces):
    eligible = [
        s for s in spaces if not s["shared"] and s["name"].casefold() not in RESERVED
    ]
    indexes = defaultdict(list)
    matches = {}
    for space in eligible:
        m = space["members"][0]
        for label, value in (("VRF 名", m["vrf"]), ("L3VNI", m["vni"])):
            if not value:
                continue
            key = (label, value)
            for other in indexes[key]:
                if other["members"][0]["fabric"] == m["fabric"]:
                    continue
                pair = (other["key"], space["key"])
                if pair in matches:
                    matches[pair]["reason"] += "・" + label
                else:
                    matches[pair] = dict(left=pair[0], right=pair[1], reason=label)
                if len(matches) >= 1000:
                    return list(matches.values()), True
            indexes[key].append(space)
    return list(matches.values()), False


def _identity(row):
    # A management port without explicit membership must not relabel routed default interfaces.
    management = row["vrf"].casefold() == "default" and (
        row.get("interface") or ""
    ).lower().startswith(("mgmt", "management"))
    return row.get("fabric_id", row.get("fabric")), row["vrf"], management


def _bind_history(generations, spaces, lookup, evidence):
    """A gap or different binding cuts the chain. Never join old addresses by IP alone."""
    provisioned = {
        (m["fabric"], m["vrf"], m["vni"]): space["key"]
        for space in spaces.values()
        for m in space["members"]
        if not m["conflict"] and (m["vni"] or m["vrf"].casefold() in RESERVED)
    }
    continuous = set(provisioned)
    latest = True
    for g in reversed(generations):
        if not g.get("at", True):
            g["comparable"] = []
            if not latest:
                continuous.clear()
            continue
        if "identities" in g:
            anchors = set(g.pop("identities"))
            continuous.intersection_update(anchors)
            numbers = defaultdict(set)
            for fabric, name, vni in anchors:
                if vni:
                    numbers[fabric, name].add(vni)
            continuous = {
                anchor for anchor in continuous if len(numbers[anchor[:2]]) <= 1
            }
        # A shared VRF cannot silently change the member set used in its denominator.
        g["comparable"] = sorted(
            {
                key
                for key, space in spaces.items()
                if all(
                    (m["fabric"], m["vrf"], m["vni"]) in continuous
                    for m in space["members"]
                )
            }
        )
        linked = []
        for row in g["facts"]:
            key = lookup.get(_identity(row))
            if not key:
                continue
            if (
                not latest
                and (row["fabric"], row["vrf"], row.get("l3vni")) not in continuous
            ):
                continue
            row["space"] = key
            if "origin" in row and (row["fabric"], row["origin"], False) not in lookup:
                row["origin"] = None
            if g is generations[-1]:
                evidence[key].append(row)
            linked.append(row)
        g["facts"] = linked
        latest = False


def build_view(
    pools, observed, reservations, *, desired=None, generations=(), bindings_only=False
):
    """Only accept pre-authorized inputs. Do not infer sharing from display values."""
    spaces, lookup, configs = {}, {}, defaultdict(list)
    networks, evidence = defaultdict(dict), defaultdict(list)
    known = defaultdict(set)
    for fid, doc in (desired or {}).items():
        for l3 in doc["spec"].get("l3vnis", []):
            known[fid, l3["vrf"]].add(l3["vni"])
    for r in observed:
        configs[_identity(r)].append(r)
    for r in _intent(desired or {}):
        configs[_identity(r)].append(r)
    if generations:
        for r in generations[-1]["facts"]:
            rows = configs[_identity(r)]
            if r["kind"] == "config" and r.get("cidr"):
                length = ip_network(r["cidr"]).prefixlen
                rows.append(
                    dict(
                        subnet=r["cidr"],
                        gateway=f"{r['ip']}/{length}",
                        interface=r["interface"],
                        origin="Health Config",
                        l3vni=r.get("l3vni"),
                    )
                )
    for pool in pools:
        fid = pool["fabric_id"]
        by_name = {r["name"]: r for r in pool.get("vrfs", [])}
        for name, vni in pool.get("observed_vrfs", {}).items():
            known[fid, name].add(vni)
        names = {(v, False) for v in by_name} | {
            (v, False) for f, v in known if f == fid
        }
        names |= {(v, mgmt) for f, v, mgmt in configs if f == fid}
        for name, mgmt in sorted(names):
            policy = by_name.get(name, {}) if not mgmt else {}
            local = policy.get("id")
            shared = policy.get("address_space_id")
            key = digest(
                ["shared", shared] if shared else ["local", fid, local, name, mgmt]
            )[:32]
            lookup[fid, name, mgmt] = key
            rows = configs[fid, name, mgmt]
            vnis = {r["l3vni"] for r in rows if r.get("l3vni")}
            if not mgmt:
                vnis.update(v for v in known.get((fid, name), ()) if v)
            if policy.get("l3vni"):
                vnis.add(policy["l3vni"])
            member = dict(
                fabric=fid,
                name=pool["fabric_name"],
                site=pool["site"],
                site_id=pool["site_id"],
                scope=pool.get("scope_id"),
                manage=pool["can_manage"],
                vrf=name,
                vrf_id=local,
                vni=next(iter(vnis))
                if len(vnis) == 1 and not pool.get("conflict")
                else None,
                conflict=len(vnis) > 1 or bool(pool.get("conflict")),
            )
            space = spaces.setdefault(
                key,
                dict(
                    key=key,
                    name=policy.get("address_space_name") or name,
                    shared=bool(shared),
                    layer="overlay"
                    if vnis and name.casefold() not in RESERVED
                    else _layer(name, rows),
                    members=[],
                    ranges=[],
                    segments=[],
                    unplaced=[],
                ),
            )
            space["members"].append(member)
            if bindings_only:
                continue
            for af in (4, 6):
                for field, label in (("ranges", "プール"), ("exclusions", "除外")):
                    for cidr in policy.get(f"ipv{af}_{field}", []):
                        item = dict(
                            cidr=cidr, kind=label, fabric=None if shared else fid
                        )
                        if item not in space["ranges"]:
                            space["ranges"].append(item)
            for r in rows:
                cidr = r["subnet"]
                net = ip_network(cidr)
                info = networks[key].setdefault(net, [])
                origin = r.get("origin", "Config")
                info.append(
                    dict(
                        origin=origin,
                        fabric=fid,
                        gateway=r["gateway"],
                        vlan=r.get("vlan"),
                        vni=r.get("l2vni"),
                        interface=r["interface"],
                        revision=r.get("revision"),
                    )
                )
                for e in r.get("evidence", []):
                    evidence[key].append(
                        dict(
                            ip=str(ip_interface(r["gateway"]).ip),
                            kind="config",
                            source="running_config",
                            host=e["hostname"],
                            interface=e["interface"],
                            fabric=fid,
                            vrf=name,
                            at=e["collected_at"],
                            record=e["record_id"],
                        )
                    )
    if bindings_only:
        # The address lookup only needs observation-to-space bindings and the VRF chain.
        _bind_history(generations, spaces, lookup, evidence)
        return dict(spaces=list(spaces.values()))
    for r in reservations:
        if r["state"] == "released":
            continue
        fid = r["request"]["fabric_id"]
        name = r.get("vrf_name") or r["request"]["vrf_id"]
        key = lookup.get((fid, name, False))
        if not key:
            continue
        for s in r["segments"]:
            for af in (4, 6):
                if cidr := (s.get(f"ipv{af}") or {}).get("subnet"):
                    spaces[key]["ranges"].append(
                        dict(cidr=cidr, kind="予約", state=r["state"], fabric=fid)
                    )
    _bind_history(generations, spaces, lookup, evidence)
    for key, space in spaces.items():
        # Longest-prefix lookup bounds work by AF width, irrespective of host count.
        index = {
            (n.version, n.prefixlen, int(n.network_address)): n for n in networks[key]
        }
        masks = {
            v: sorted(
                {
                    (n.prefixlen, int(n.netmask))
                    for n in networks[key]
                    if n.version == v
                },
                reverse=True,
            )
            for v in (4, 6)
        }
        assigned = defaultdict(list)
        for row in evidence[key]:
            addr = ip_address(row["ip"])
            for length, mask in masks[addr.version]:
                net = index.get((addr.version, length, int(addr) & mask))
                if net:
                    assigned[net].append(row)
                    break
            else:
                space["unplaced"].append(row)
        # CIDRs sort parent first. Subtract only direct children; each address
        # and each real boundary therefore belongs to exactly one contribution.
        stack = []
        for net in sorted(networks[key], key=lambda n: (n.version, n)):
            while stack and (
                stack[-1][0].version != net.version or not net.subnet_of(stack[-1][0])
            ):
                stack.pop()
            if stack:
                parent, coverage = stack[-1]
                coverage["area"] = str(int(coverage["area"]) - net.num_addresses)
                if parent.version == 4 and parent.prefixlen < 31:
                    coverage["excluded"] -= int(
                        net.network_address == parent.network_address
                    )
                    coverage["excluded"] -= int(
                        net.broadcast_address == parent.broadcast_address
                    )
            segment = summarize(str(net), assigned[net])
            segment["coverage"] = dict(
                area=str(net.num_addresses), excluded=len(segment["edges"])
            )
            stack.append((net, segment["coverage"]))
            segment["placements"] = networks[key][net]
            space["segments"].append(segment)
    values = list(spaces.values())
    candidates, truncated = _candidates(values)
    return dict(spaces=values, candidates=candidates, candidates_truncated=truncated)
