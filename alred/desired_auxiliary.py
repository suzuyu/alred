"""Explicit auxiliary static ownership and conservative offline removal review.

No device access. Public desired YAML is unchanged; ownership is an independently
versioned, auditable receipt in the common management database.
"""

from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import ipaddress
import re

from .desired_state import effective, fail, identity
from .desired_store import encoded, label
from .desired_leaks import prefix_map
from .desired_observation import differences
from .route_leak_config import graph, project
from .schema import canonical_sha256
from .transform import split_config_sections

VERSION = 1
TABLE = "desired_auxiliary_revisions"


def registry(store, db=None):
    if db is None:
        with store._read() as connection:
            return _registry(store, connection)
    return _registry(store, db)


def project_registries(store, db):
    """Read the validated latest auxiliary route registry in each Fabric."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        for (fabric,) in db.execute(f"SELECT DISTINCT fabric FROM {TABLE} ORDER BY fabric"):
            yield _registry(store, db, fabric)


def _registry(store, db, fabric=None):
    fabric = store.fabric if fabric is None else fabric
    row = None
    if (
        db
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
        ).fetchone()
    ):
        row = db.execute(
            f"SELECT body,hash,revision FROM {TABLE} WHERE fabric=? ORDER BY revision DESC LIMIT 1",
            (fabric,),
        ).fetchone()
    if row is None:
        return dict(version=VERSION, fabric=fabric, revision=0, routes={})
    value = store._decode(row[0], row[1])
    if (
        value.get("version") != VERSION
        or value.get("fabric") != fabric
        or value.get("revision") != row[2]
        or not isinstance(value.get("routes"), dict)
    ):
        fail("補助経路の管理情報を検証できません。", "DESIRED_STORAGE")
    for rid, receipt in value["routes"].items():
        try:
            item = receipt["route"]
            fields = {
                k: item[k]
                for k in (
                    "hostname",
                    "device_id",
                    "vrf",
                    "address_family",
                    "prefix",
                    "interface",
                    "command",
                )
            }
            if (
                item["id"] != rid
                or canonical_sha256(fields) != rid
                or not all(isinstance(v, str) and v for v in fields.values())
            ):
                raise ValueError("route identity")
            if not all(
                isinstance(receipt[k], str) and receipt[k]
                for k in (
                    "review_hash",
                    "actor",
                    "reason",
                    "candidate_id",
                    "candidate_hash",
                    "confirmed_at",
                    "source_hash",
                )
            ):
                raise ValueError("receipt")
        except (KeyError, TypeError, ValueError):
            fail("補助経路の登録根拠・識別情報を検証できません。", "DESIRED_STORAGE")
    return value


def inventory(text, host, device_id):
    """Only exact interface-only routes with an exact SVI subnet are eligible."""
    sections = split_config_sections(text)
    svis = {}
    for section in sections:
        m = re.fullmatch(r"interface (Vlan\d+)", section[0].strip())
        if not m:
            continue
        members = [
            s.strip().split()[-1]
            for s in section[1:]
            if re.fullmatch(r"\s+vrf member \S+", s)
        ]
        nets = []
        for s in section[1:]:
            n = re.fullmatch(r"\s+(ip|ipv6) address (\S+)(?: secondary)?", s)
            if n and "/" in n[2]:
                try:
                    address = ipaddress.ip_interface(n[2])
                    if address.version == (4 if n[1] == "ip" else 6):
                        nets.append(str(address.network))
                except ValueError:
                    pass
        # Duplicate interface sections are ambiguous, even if identical.
        value = (members[0], nets) if len(members) == 1 else None
        svis[m[1]] = None if m[1] in svis else value
    rows = []
    for section in sections:
        m = re.fullmatch(r"vrf context (\S+)", section[0].strip())
        if not m:
            continue
        for line in section[1:]:
            raw = line.strip()
            n = re.match(r"(ip|ipv6) route (\S+)(?: (.*))?$", raw)
            if not n:
                continue
            af = "ipv4" if n[1] == "ip" else "ipv6"
            try:
                net = ipaddress.ip_network(n[2], strict=True)
            except ValueError:
                net = None
            interface = n[3] or ""
            reason = None
            if (
                len(line) - len(line.lstrip()) != 2
                or not net
                or net.version != (4 if af == "ipv4" else 6)
                or not re.fullmatch(r"Vlan\d+", interface)
            ):
                reason = "追加属性・next-hop・prefix 形式が対応範囲外です。"
            elif (
                not svis.get(interface)
                or svis[interface][0] != m[1]
                or str(net) not in svis[interface][1]
            ):
                reason = "同じ VRF の SVI subnet と一致する根拠がありません。"
            item = dict(
                hostname=host,
                device_id=device_id,
                vrf=m[1],
                address_family=af,
                prefix=str(net) if net else n[2],
                interface=interface,
                command=raw,
            )
            item["id"] = canonical_sha256(item)
            item.update(
                supported=reason is None,
                parser_reason=reason,
                config_hash=hashlib.sha256(text.encode()).hexdigest(),
            )
            rows.append(item)
    counts = Counter((r["vrf"], r["address_family"], r["prefix"]) for r in rows)
    for r in rows:
        if counts[r["vrf"], r["address_family"], r["prefix"]] > 1:
            r.update(
                supported=False,
                parser_reason="同じ prefix の複数経路があり一意に判定できません。",
            )
    return rows


def _source(row):
    return (
        row["peer_vrf"]["name"]
        if row["policy"]["type"] == "import"
        else row["vrf"]["name"]
    )


def _matches(row, route):
    if _source(row) != route["vrf"] or row["address_family"] != route["address_family"]:
        return False
    net = ipaddress.ip_network(route["prefix"])
    return any(
        net.subnet_of(ipaddress.ip_network(p)) and lo <= net.prefixlen <= hi
        for p, lo, hi in prefix_map(row["prefixes"], row["address_family"])
    )


def _outbound_permits(g, name, route):
    """Tri-state evaluation of a simple AF prefix-only BGP output map."""
    rules = g["maps"].get(name, {})
    if not rules or any(name in line.split() for line in g["unsupported"]):
        return None
    net = ipaddress.ip_network(route["prefix"])
    af = route["address_family"]
    for _, entry in sorted(rules.items()):
        commands = entry["commands"]
        if not commands:
            return entry["action"] == "permit"
        stem = "ip" if af == "ipv4" else "ipv6"
        if len(commands) != 1 or not (
            m := re.fullmatch(
                r"match " + stem + r" address prefix-list (\S+)", commands[0]
            )
        ):
            return None
        plist = g["prefixes"].get((af, m[1]))
        if not plist or any(m[1] in line.split() for line in g["unsupported"]):
            return None
        matched = False
        for _, condition in sorted(plist.items()):
            for prefix, lo, hi in prefix_map([condition["rule"]], af):
                if (
                    net.subnet_of(ipaddress.ip_network(prefix))
                    and lo <= net.prefixlen <= hi
                ):
                    matched = condition["action"] == "permit"
                    break
            else:
                continue
            break
        if matched:
            return entry["action"] == "permit"
    return False  # the map's implicit deny


def _external_reasons(body, g, route):
    reasons = []
    for section in split_config_sections(body):
        if not section[0].startswith("router bgp "):
            continue
        active = False
        lines = section[1:]
        for i, line in enumerate(lines):
            if re.fullmatch(r"  vrf \S+", line):
                active = line.split()[-1] == route["vrf"]
            if not active or not re.fullmatch(r"    neighbor \S+", line):
                continue
            commands = []
            for following in lines[i + 1 :]:
                if following.strip() and len(following) - len(following.lstrip()) <= 4:
                    break
                commands.append(following)
            family, outbound, has_af = None, None, False
            for cmd in commands:
                if m := re.fullmatch(r"      address-family (ipv[46]) unicast", cmd):
                    family = m[1]
                    has_af |= family == route["address_family"]
                elif family == route["address_family"] and (
                    m := re.fullmatch(r"        route-map (\S+) out", cmd)
                ):
                    outbound = m[1]
            if has_af and (
                not outbound or _outbound_permits(g, outbound, route) is not False
            ):
                reasons.append(
                    "起点 VRF の BGP 出力が当該 prefix を拒否する根拠がありません。"
                )
            elif not any("address-family " in c for c in commands):
                reasons.append("起点 VRF の BGP neighbor の AF が未確認です。")
    return reasons


def analyze(current, candidate, bodies, devices, managed):
    changes = [c for c in candidate["changes"] if c["kind"] == "route_leaks"]
    affected = {
        (_source(r), r["address_family"])
        for c in changes
        for r in (c["before"], c["after"])
        if r
    }
    old, new = {}, {}
    for host in bodies:
        for doc, target in ((current, old), (candidate["document"], new)):
            target[host] = {
                identity("route_leaks", r): effective(r, host)
                for r in doc["spec"]["route_leaks"]
                if host in r["targets"]["devices"]
            }
    facts = {}
    uncertain = []
    drifted = {}
    for host, body in bodies.items():
        try:
            g = graph(body)
            observed, notes = project(body)

            observed = {identity("route_leaks", r): r for r in observed}
            for key, row in old[host].items():
                if key not in observed or differences(row, observed[key]):
                    drifted.setdefault(
                        (_source(row), row["address_family"]), []
                    ).append(f"{host}: 管理状態と保存 Config の関係が一致しません。")
            after = dict(observed)
            for key in old[host]:
                after.pop(key, None)
            after.update(new[host])
            facts[host] = (g, list(observed.values()), list(after.values()), notes)
        except ValueError:
            uncertain.append(f"{host}: ポリシーの解析結果が一意ではありません。")
    mixed = any(c["kind"] != "route_leaks" for c in candidate["changes"])
    rows = [
        r
        for h, text in bodies.items()
        for r in inventory(text, h, devices[h])
        if (r["vrf"], r["address_family"]) in affected
    ]
    present = {r["id"] for r in rows}
    for rid, receipt in managed["routes"].items():
        r = receipt["route"]
        if rid not in present and (r["vrf"], r["address_family"]) in affected:
            rows.append(
                dict(
                    r,
                    supported=False,
                    parser_reason="登録した機器 ID・原文経路を現在の Config で確認できません。",
                )
            )
    for route in rows:
        problems = list(uncertain) + drifted.get(
            (route["vrf"], route["address_family"]), []
        )
        if mixed:
            problems.append("L2／L3 資源編集との混在は補助経路削除の対応範囲外です。")
        before_refs, after_refs = [], []
        if route["supported"]:
            for host, (g, before, after, notes) in facts.items():
                source = (
                    g["vrfs"]
                    .get(route["vrf"], {})
                    .get("afs", {})
                    .get(route["address_family"], {})
                )
                source_rts = {
                    rt
                    for graph_value, _, _, _ in facts.values()
                    for key in ("export_rts", "export_evpn")
                    for rt in graph_value["vrfs"]
                    .get(route["vrf"], {})
                    .get("afs", {})
                    .get(route["address_family"], {})
                    .get(key, [])
                }
                if (
                    not source_rts
                    or "auto" in source_rts
                    or (g["vrfs"].get(route["vrf"], {}).get("vni") and not source)
                ):
                    problems.append(f"{host}: 起点 VRF の RT が未解決です。")
                # Only relevant policies participate; unrelated external-router
                # maps must not block every route in the Fabric.
                if source.get("export_map"):
                    problems.append(
                        f"{host}: 起点 VRF の export map の依存は未確認です。"
                    )
                if host == route["hostname"] or source:
                    problems.extend(
                        f"{host}: {reason}"
                        for reason in _external_reasons(bodies[host], g, route)
                    )
                relevant = {route["vrf"]}
                relevant.update(
                    name
                    for name, v in g["vrfs"].items()
                    if source_rts
                    & (
                        set(
                            v["afs"]
                            .get(route["address_family"], {})
                            .get("import_rts", [])
                        )
                        | set(
                            v["afs"]
                            .get(route["address_family"], {})
                            .get("import_evpn", [])
                        )
                    )
                )
                if any(
                    n["key"]
                    in {f"{name}/{route['address_family']}" for name in relevant}
                    for n in notes
                ):
                    problems.append(
                        f"{host}: 対象 VRF／AF に未解析のポリシー参照があります。"
                    )
                for name, vrf in g["vrfs"].items():
                    if name == route["vrf"]:
                        continue
                    af = vrf["afs"].get(route["address_family"], {})
                    imports = set(af.get("import_rts", [])) | set(
                        af.get("import_evpn", [])
                    )
                    if "auto" in imports:
                        problems.append(f"{host}/{name}: import RT が未解決です。")
                    covered = any(
                        r["policy"]["type"] == "import"
                        and r["vrf"]["name"] == name
                        and _source(r) == route["vrf"]
                        and r["address_family"] == route["address_family"]
                        for r in before
                    )
                    # Ordinary import maps do not prove EVPN filtering. If
                    # this import relationship remains after a prefix edit,
                    # retain the static even when its ordinary map rejects it.
                    remaining = [
                        r
                        for r in after
                        if r["policy"]["type"] == "import"
                        and r["vrf"]["name"] == name
                        and _source(r) == route["vrf"]
                        and r["address_family"] == route["address_family"]
                    ]
                    if (
                        source_rts & set(af.get("import_evpn", []))
                        and remaining
                        and not any(_matches(r, route) for r in remaining)
                    ):
                        problems.append(
                            f"{host}/{name}: EVPN import が残り、通常 import map の prefix 除外だけでは不要と判定できません。"
                        )
                    if source_rts & imports and not covered:
                        problems.append(
                            f"{host}/{name}: 無フィルターまたは管理できない import 参照があります。"
                        )
                for relations, refs in ((before, before_refs), (after, after_refs)):
                    for row in relations:
                        if _matches(row, route):
                            refs.append(
                                dict(
                                    hostname=host,
                                    vrf=row["vrf"]["name"],
                                    peer_vrf=row["peer_vrf"]["name"],
                                    type=row["policy"]["type"],
                                )
                            )
        else:
            problems.append(route["parser_reason"])
        owned = route["id"] in managed["routes"]
        route.update(
            managed=owned,
            before_consumers=before_refs,
            after_consumers=after_refs,
            eligible=route["supported"] and bool(before_refs) and not problems,
            unknown_reasons=sorted(set(problems)),
        )
        if problems:
            route.update(
                decision="UNKNOWN", reason="依存・原文が未確認のため保持します。"
            )
        elif not owned:
            route.update(
                decision="KEEP",
                reason="未登録の経路を保持します。専用用途の明示確認が必要です。",
            )
        elif after_refs:
            route.update(decision="KEEP", reason="変更後も利用関係があります。")
        elif not before_refs:
            route.update(
                decision="KEEP",
                reason="今回の変更との依存を確認できないため保持します。",
            )
        else:
            route.update(
                decision="DELETE",
                reason="登録済みの専用経路で、最後の利用関係がなくなります。",
            )
    return dict(version=VERSION, registry=managed, routes=rows)


def supplement(result, report):
    from .desired_plan import _commands, _body_commands

    for row in report["routes"]:
        if row["decision"] != "DELETE":
            continue
        device = result["devices"].setdefault(
            row["hostname"], dict(forward_config="", rollback_config="")
        )
        forward = _body_commands(device["forward_config"]) + [
            f"vrf context {row['vrf']}",
            "  no " + row["command"],
        ]
        rollback = [
            f"vrf context {row['vrf']}",
            "  " + row["command"],
        ] + _body_commands(device["rollback_config"])
        device["forward_config"], device["rollback_config"] = (
            _commands(forward),
            _commands(rollback),
        )
        for direction in ("forward", "rollback"):
            device[direction + "_sha256"] = hashlib.sha256(
                device[direction + "_config"].encode()
            ).hexdigest()
    result["auxiliary_routes"] = report


def register(
    store,
    ident,
    *,
    review_hash,
    route_ids,
    reason,
    actor,
    confirm_exclusive,
    guard=None,
):
    from .desired_plan import review

    label(reason, "補助経路の管理理由")
    label(actor, "確認者")
    if (
        confirm_exclusive is not True
        or not route_ids
        or len(set(route_ids)) != len(route_ids)
    ):
        fail("補助経路の選択と専用用途の確認が必要です。")
    # Replay is allowed only for the same committed receipt, never for new rows.
    store.candidate(ident)
    existing = registry(store)
    if all(
        r in existing["routes"]
        and existing["routes"][r]["review_hash"] == review_hash
        and existing["routes"][r]["actor"] == actor
        and existing["routes"][r]["candidate_id"] == ident
        and existing["routes"][r]["reason"] == reason
        for r in route_ids
    ):
        return existing
    checked = review(store, ident)
    if checked["hash"] != review_hash:
        fail(
            "Config・候補・管理情報が更新されています。生成確認をやり直してください。",
            "DESIRED_STALE",
        )
    report = checked.get("auxiliary_routes", {})
    selected = {r["id"]: r for r in report.get("routes", []) if r["id"] in route_ids}
    if len(selected) != len(route_ids) or any(
        not r["eligible"] or r["managed"] for r in selected.values()
    ):
        fail("選択した補助経路は登録条件を満たしていません。", "DESIRED_CONFLICT")
    candidate = store.candidate(ident)
    with store.project.locked(readonly=True) as pdb:
        context = store._context(pdb)
        if (
            context["inventory"] != candidate["inventory"]
            or context["devices"] != candidate["devices"]
        ):
            fail("台帳が更新されています。", "DESIRED_STALE")
        # Same freshness contract as desired-state adoption; no Config parsing
        # is performed while holding the allocation writer.
        from .desired_observation import observe

        if (
            observe(store.project.root, store.fabric)["source_hash"]
            != checked["source_hash"]
        ):
            fail("保存 Config が更新されています。", "DESIRED_STALE")
        with store.allocation._db(write=True) as (db, _):
            store._migrate(db)
            from .desired_work import DesiredWork
            DesiredWork(store).require_publishable(db)
            store._candidate(db, ident)
            previous = registry(store, db)
            if (
                previous != report["registry"]
                or store._current(db, context)["metadata"]["revision"]
                != checked["base_revision"]
            ):
                fail("管理 revision が更新されています。", "DESIRED_STALE")
            with guard() if guard else nullcontext():
                body = deepcopy(previous)
                body["revision"] += 1
                now = datetime.now(timezone.utc).isoformat()
                for rid, row in selected.items():
                    body["routes"][rid] = dict(
                        route={
                            k: row[k]
                            for k in (
                                "id",
                                "hostname",
                                "device_id",
                                "vrf",
                                "address_family",
                                "prefix",
                                "interface",
                                "command",
                                "config_hash",
                            )
                        },
                        actor=actor,
                        reason=reason,
                        confirmed_at=now,
                        review_hash=review_hash,
                        candidate_id=ident,
                        candidate_hash=checked["candidate_hash"],
                        source_hash=checked["source_hash"],
                        source=report["sources"][row["hostname"]],
                        before_consumers=row["before_consumers"],
                    )
                db.execute(
                    f"CREATE TABLE IF NOT EXISTS {TABLE} (fabric TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(fabric,revision))"
                )
                db.execute(
                    f"INSERT INTO {TABLE} VALUES(?,?,?,?)",
                    (
                        store.fabric,
                        body["revision"],
                        encoded(body),
                        canonical_sha256(body),
                    ),
                )
                store._event(
                    db,
                    actor,
                    "auxiliary.manage",
                    ident,
                    reason,
                    dict(
                        revision=body["revision"],
                        route_ids=sorted(route_ids),
                        review_hash=review_hash,
                    ),
                )
                return body
