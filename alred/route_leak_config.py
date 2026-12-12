"""Conservative NX-OS policy graph, saved-config adoption and prefix deltas.

Names are observed identities, never evidence of policy ownership. Unknown
syntax and external references prevent edits, not visibility of other VRFs.
"""

from copy import deepcopy
import re

from .desired_leaks import prefix_map
from .desired_state import fail, identity
from .transform import split_config_sections

VERSION = "route-leak-config-1"


def graph(text):
    maps, prefixes, rt_lists, vrfs = {}, {}, {}, {}
    unsupported = []
    asns = re.findall(r"(?m)^router bgp (\d+)\s*$", text)
    asn = asns[0] if len(set(asns)) == 1 else None
    for section in split_config_sections(text):
        if not section:
            continue
        head = section[0].strip()
        body = [s.strip() for s in section[1:] if s.strip() and s.strip() != "exit"]
        if m := re.fullmatch(r"route-map (\S+) (permit|deny) (\d+)", head):
            seqs = maps.setdefault(m[1], {})
            seq = int(m[3])
            if seq in seqs:
                raise ValueError("duplicate route-map sequence")
            seqs[seq] = dict(action=m[2], commands=body)
        elif m := re.fullmatch(
            r"(ip|ipv6) prefix-list (\S+) seq (\d+) (permit|deny) (\S+)(.*)", head
        ):
            af = "ipv4" if m[1] == "ip" else "ipv6"
            rules = prefixes.setdefault((af, m[2]), {})
            rule = dict(prefix=m[5])
            tail = m[6].strip()
            if tail and not re.fullmatch(r"(?:ge \d+)(?: le \d+)?|le \d+", tail):
                unsupported.append(head)
                continue
            for key, value in re.findall(r"(ge|le) (\d+)", tail):
                rule[key] = int(value)
            rule = list(prefix_map([rule], af).values())[0]
            seq = int(m[3])
            if seq in rules:
                raise ValueError("duplicate prefix-list sequence")
            rules[seq] = dict(action=m[4], rule=rule, raw=head)
        elif m := re.fullmatch(
            r"ip extcommunity-list (standard|expanded) (\S+) (?:seq (\d+) )?permit (?:rt )?(.+)",
            head,
        ):
            expression = m[4].strip('"')
            # Only reversible forms observed in DS-05a. Preserve original raw.
            rt = expression
            if m[1] == "expanded":
                if expression.startswith("(^|[^0-9])") and expression.endswith(
                    "([^0-9]|$)"
                ):
                    rt = expression[len("(^|[^0-9])") : -len("([^0-9]|$)")]
                elif expression.startswith("[^0-9]") and expression.endswith("[^0-9]"):
                    rt = expression[6:-6]
                rt = rt.replace(r"\.", ".")
            entries = rt_lists.setdefault(m[2], [])
            entries.append(
                dict(
                    type=m[1],
                    rt=rt if re.fullmatch(r"[0-9.]+:\d+", rt) else None,
                    raw=head,
                )
            )
        elif head.startswith("ip extcommunity-list ") or head.startswith(
            ("ip prefix-list ", "ipv6 prefix-list ", "route-map ")
        ):
            unsupported.append(head)
        elif m := re.fullmatch(r"vrf context (\S+)", head):
            vrf = vrfs.setdefault(m[1], dict(afs={}, vni=None))
            af = None
            for command in body:
                if n := re.fullmatch(r"vni (\d+)(?: l3)?", command):
                    vrf["vni"] = int(n[1])
                elif n := re.fullmatch(r"address-family (ipv[46]) unicast", command):
                    af = vrf["afs"].setdefault(
                        n[1],
                        dict(
                            import_rts=[], export_rts=[], import_evpn=[], export_evpn=[]
                        ),
                    )
                elif af is not None and (
                    n := re.fullmatch(r"(import|export) map (\S+)", command)
                ):
                    af[n[1] + "_map"] = n[2]
                elif af is not None and (
                    n := re.fullmatch(
                        r"route-target (import|export|both) (\S+)( evpn)?", command
                    )
                ):
                    for direction in (
                        ("import", "export") if n[1] == "both" else (n[1],)
                    ):
                        af[direction + ("_evpn" if n[3] else "_rts")].append(n[2])
    for v in vrfs.values():
        for a in v["afs"].values():
            for key in ("import_rts", "export_rts", "import_evpn", "export_evpn"):
                a[key] = sorted(
                    set(
                        f"{asn}:{v['vni']}"
                        if r == "auto" and asn and int(asn) <= 65535 and v["vni"]
                        else r
                        for r in a[key]
                    )
                )
    return dict(
        maps=maps,
        prefixes=prefixes,
        rt_lists=rt_lists,
        vrfs=vrfs,
        unsupported=unsupported,
        text=text,
    )


def _rts(g, name):
    rows = g["rt_lists"].get(name, [])
    if any(name in line.split() for line in g["unsupported"]):
        raise ValueError("RT list に未対応の permit／deny 条件があります。")
    if (
        not rows
        or any(r["rt"] is None for r in rows)
        or len({r["type"] for r in rows}) != 1
    ):
        raise ValueError("RT list の式・種類を一意に解析できません。")
    return sorted(set(r["rt"] for r in rows)), rows[0]["type"]


def project(text):
    g = graph(text)
    rows, notes = [], []
    for name, vrf in g["vrfs"].items():
        for af, settings in vrf["afs"].items():
            if settings.get("export_map"):
                try:
                    rows.extend(_project_export(g, name, af, settings))
                except ValueError as exc:
                    notes.append(
                        dict(
                            kind="route_leaks",
                            key=f"{name}/{af}",
                            section=f"vrf context {name} / {af}",
                            message=str(exc),
                        )
                    )
            map_name = settings.get("import_map")
            if not map_name:
                continue
            try:
                seqs = g["maps"].get(map_name, {})
                own_list = None
                conditions = []
                for seq, item in sorted(seqs.items()):
                    commands = item["commands"]
                    if item["action"] == "deny" and not commands:
                        if seq != max(seqs):
                            raise ValueError("途中の deny seq は対応範囲外です。")
                        continue
                    ext = [
                        c.split()[-1]
                        for c in commands
                        if re.fullmatch(r"match extcommunity \S+", c)
                    ]
                    lists = [
                        c.split()[-1]
                        for c in commands
                        if re.fullmatch(
                            r"match "
                            + ("ip" if af == "ipv4" else "ipv6")
                            + r" address prefix-list \S+",
                            c,
                        )
                    ]
                    if (
                        item["action"] != "permit"
                        or len(commands) != len(ext) + len(lists)
                        or len(ext) > 1
                        or len(lists) > 1
                    ):
                        raise ValueError("route-map の条件が対応範囲外です。")
                    if ext and not lists and own_list is None and not conditions:
                        own_rts, own_type = _rts(g, ext[0])
                        if own_rts != settings["export_rts"]:
                            raise ValueError("自 VRF RT の許可条件を確認できません。")
                        own_list = ext[0]
                    elif lists:
                        conditions.append((seq, lists[0], ext[0] if ext else None))
                    else:
                        raise ValueError("無条件 permit は管理開始できません。")
                if not own_list or not conditions:
                    raise ValueError("自 VRF の保持と prefix 条件が必要です。")
                local = []
                for seq, list_name, rt_name in conditions:
                    rules = g["prefixes"].get((af, list_name), {})
                    if not rules or any(
                        r["action"] != "permit" for r in rules.values()
                    ):
                        raise ValueError(
                            "prefix-list の欠落または deny 条件があります。"
                        )
                    if any(list_name in s.split() for s in g["unsupported"]):
                        raise ValueError("prefix-list に未対応構文があります。")
                    wanted = (
                        _rts(g, rt_name)[0]
                        if rt_name
                        else sorted(
                            set(settings["import_rts"]) - set(settings["export_rts"])
                        )
                    )
                    peers = []
                    for rt in wanted:
                        names = [
                            peer
                            for peer, v in g["vrfs"].items()
                            if peer != name
                            and rt in v["afs"].get(af, {}).get("export_rts", [])
                        ]
                        if len(names) != 1 or rt not in settings["import_rts"]:
                            raise ValueError(
                                "起源 VRF を一意に解決できない RT は DCI 等の保持対象です。"
                            )
                        peers.append((names[0], rt))
                    if not peers:
                        raise ValueError("対向 RT を解決できません。")
                    for peer in sorted(set(p for p, _ in peers)):
                        policy = dict(
                            type="import",
                            import_route_map=map_name,
                            own_rt_list=own_list,
                            import_prefix_list=list_name,
                            rt_list_type=own_type,
                            preserve_self=True,
                            match_mode="rt_and_prefix" if rt_name else "prefix",
                        )
                        if rt_name:
                            if _rts(g, rt_name)[1] != own_type:
                                raise ValueError(
                                    "自 RT と対向 RT の list 種類が異なります。"
                                )
                            policy["source_rt_list"] = rt_name
                        if own_type == "expanded":
                            # This marker is only for future new lists; existing raw
                            # expressions are always retained by the delta renderer.
                            policy["expanded_rt_pattern_template"] = "{{ RT }}"
                        local.append(
                            dict(
                                vrf=dict(name=name),
                                peer_vrf=dict(name=peer, auxiliary_routes=False),
                                address_family=af,
                                source_rts=sorted(
                                    set(rt for p, rt in peers if p == peer)
                                ),
                                prefixes=[
                                    dict(r["rule"], expectation="allowed")
                                    for _, r in sorted(rules.items())
                                ],
                                policy=policy,
                            )
                        )
                keys = [identity("route_leaks", r) for r in local]
                if len(keys) != len(set(keys)):
                    raise ValueError(
                        "同じ関係に複数の条件 seq があり、単一 entry へ変換できません。"
                    )
                rows.extend(local)
            except ValueError as exc:
                notes.append(
                    dict(
                        kind="route_leaks",
                        key=f"{name}/{af}",
                        section=f"vrf context {name} / {af} / import map {map_name}",
                        message=str(exc),
                    )
                )
    return rows, notes


def prefix_delta(before_rows, after_rows, text):
    """Edit shared prefix lists only when every reference is managed consistently."""
    g = graph(text)
    old_by = {identity("route_leaks", r): r for r in before_rows}
    new_by = {identity("route_leaks", r): r for r in after_rows}
    if old_by.keys() != new_by.keys():
        fail(
            "関係の新規・削除は policy graph の生成受入が必要です。",
            "DESIRED_UNSUPPORTED",
        )
    observed, _ = project(text)
    observed_by = {identity("route_leaks", r): r for r in observed}
    changes = {}
    for key, old in old_by.items():
        new = new_by[key]
        if old == new:
            continue
        semantic = lambda r: {
            k: v for k, v in r.items() if k not in {"id", "device_id", "prefixes"}
        }
        if semantic(old) != semantic(new):
            fail(
                "prefix 以外の変更は新しい policy graph の確認が必要です。",
                "DESIRED_UNSUPPORTED",
            )
        actual = observed_by.get(key)
        if (
            actual is None
            or prefix_map(actual["prefixes"], old["address_family"]).keys()
            != prefix_map(old["prefixes"], old["address_family"]).keys()
            or semantic(actual) != semantic(old)
        ):
            fail(
                "固定 Config と管理状態の policy／prefix が異なります。",
                "DESIRED_CONFLICT",
            )
        af = new["address_family"]
        name = new["policy"][new["policy"]["type"] + "_prefix_list"]
        rules = prefix_map(new["prefixes"], af)
        rules = {
            k: {f: v for f, v in r.items() if f != "expectation"}
            for k, r in rules.items()
        }
        if (af, name) in changes and changes[(af, name)] != rules:
            fail(
                "共有 prefix-list の全関係を同じ条件へ更新してください。",
                "DESIRED_CONFLICT",
            )
        changes[(af, name)] = rules
    forward, rollback = [], []
    for (af, name), wanted in sorted(changes.items()):
        refs = {
            (map_name, seq)
            for map_name, seqs in g["maps"].items()
            for seq, item in seqs.items()
            if any(
                re.fullmatch(
                    r"match (?:ip|ipv6) address prefix-list " + re.escape(name), c
                )
                for c in item["commands"]
            )
        }
        owned_maps = set()
        for row in observed:
            if (
                row["address_family"] == af
                and row["policy"][row["policy"]["type"] + "_prefix_list"] == name
            ):
                key = identity("route_leaks", row)
                if (
                    key not in new_by
                    or {
                        k: {f: v for f, v in r.items() if f != "expectation"}
                        for k, r in prefix_map(new_by[key]["prefixes"], af).items()
                    }
                    != wanted
                ):
                    fail(
                        f"共有 prefix-list {name}（{af}）を参照する "
                        f"{row['vrf']['name']} → {row['peer_vrf']['name']} "
                        f"({row['policy']['type']}, route-map "
                        f"{row['policy'][row['policy']['type'] + '_route_map']}) が"
                        + ("候補に含まれていません。" if key not in new_by else "同じ prefix 条件へ更新されていません。")
                        + "共有する全関係の影響を確認し、同じ候補で条件を揃えてください。"
                        "管理外の参照は取込範囲を確認してください。自動では変更しません。",
                        "DESIRED_CONFLICT",
                    )
                owned_maps.add(row["policy"][row["policy"]["type"] + "_route_map"])
        _assert_maps_owned(g, owned_maps, before_rows)
        if any(m not in owned_maps for m, _ in refs):
            fail(
                "prefix-list に管理外 route-map の参照があります。", "DESIRED_CONFLICT"
            )
        # Direct references from other routing protocols cannot be inferred safe.
        if any(
            name in line.split()
            and "prefix-list" not in line
            and not line.startswith("!")
            for line in text.splitlines()
        ):
            fail("prefix-list に未確認の参照があります。", "DESIRED_CONFLICT")
        existing = g["prefixes"][(af, name)]
        old_rules = {
            next(iter(prefix_map([r["rule"]], af))): (seq, r)
            for seq, r in existing.items()
        }
        base = f"{'ip' if af == 'ipv4' else 'ipv6'} prefix-list {name}"
        for key, (seq, r) in sorted(old_rules.items()):
            if key not in wanted:
                forward.append(f"no {base} seq {seq}")
                rollback.insert(0, r["raw"])
        occupied = set(existing)
        for key, rule in sorted(wanted.items()):
            if key in old_rules:
                continue
            seq = 10
            while seq in occupied:
                seq += 10
            if seq > 4294967294:
                fail("prefix-list seq の空きがありません。")
            occupied.add(seq)
            command = f"{base} seq {seq} permit {rule['prefix']}"
            for field in ("ge", "le"):
                if field in rule:
                    command += f" {field} {rule[field]}"
            forward.append(command)
            rollback.insert(0, f"no {base} seq {seq}")
    return forward, rollback


def _project_export(g, name, af, settings):
    map_name = settings["export_map"]
    seqs = g["maps"].get(map_name, {})
    if not seqs:
        raise ValueError("export map の本体がありません。")
    last = seqs[max(seqs)]
    if last != dict(action="permit", commands=[]):
        raise ValueError("自 VRF 経路を維持する末尾 permit がありません。")
    rows = []
    seen = set()
    for seq, item in sorted(seqs.items()):
        if seq == max(seqs):
            continue
        commands = item["commands"]
        plist = [
            c.split()[-1]
            for c in commands
            if re.fullmatch(
                r"match "
                + ("ip" if af == "ipv4" else "ipv6")
                + r" address prefix-list \S+",
                c,
            )
        ]
        rt_lines = [
            c
            for c in commands
            if re.fullmatch(r"set extcommunity rt [0-9.: ]+ additive", c)
        ]
        if (
            item["action"] != "permit"
            or len(commands) != 2
            or len(plist) != 1
            or len(rt_lines) != 1
        ):
            raise ValueError("export map の条件・RT 付与が対応範囲外です。")
        targets = rt_lines[0].split()[3:-1]
        rules = g["prefixes"].get((af, plist[0]), {})
        if not rules or any(r["action"] != "permit" for r in rules.values()):
            raise ValueError("export prefix-list を解析できません。")
        peers = {}
        for rt in targets:
            names = [
                peer
                for peer, v in g["vrfs"].items()
                if peer != name and rt in v["afs"].get(af, {}).get("import_rts", [])
            ]
            if not names:
                raise ValueError(
                    "export RT の取込先 VRF が未確認です。専用 RT の両端を確認してください。"
                )
            for peer in names:
                peers.setdefault(peer, []).append(rt)
        for peer, rts in sorted(peers.items()):
            if peer in seen:
                raise ValueError(
                    "複数 seq の export 条件は固定生成 graph で確認してください。自動取込は保留します。"
                )
            seen.add(peer)
            rows.append(
                dict(
                    vrf=dict(name=name, auxiliary_routes=False),
                    peer_vrf=dict(name=peer),
                    address_family=af,
                    prefixes=[
                        dict(r["rule"], expectation="allowed")
                        for _, r in sorted(rules.items())
                    ],
                    policy=dict(
                        type="export",
                        export_route_map=map_name,
                        export_prefix_list=plist[0],
                        export_rts=sorted(set(rts)),
                    ),
                )
            )
    return rows


def _assert_maps_owned(g, map_names, managed):
    scopes = {
        (
            r["vrf"]["name"],
            r["address_family"],
            r["policy"]["type"],
            r["policy"][r["policy"]["type"] + "_route_map"],
        )
        for r in managed
    }
    for name in map_names:
        for vrf, value in g["vrfs"].items():
            for af, settings in value["afs"].items():
                for direction in ("import", "export"):
                    if (
                        settings.get(direction + "_map") == name
                        and (vrf, af, direction, name) not in scopes
                    ):
                        fail(
                            "共有 map に管理外 VRF／AF の参照があります。",
                            "DESIRED_CONFLICT",
                        )
        for line in g["text"].splitlines():
            tokens = line.split()
            if name not in tokens:
                continue
            if len(tokens) >= 3 and (
                tokens[:2] == ["route-map", name]
                or tokens[:2] in [["import", "map"], ["export", "map"]]
            ):
                continue
            fail("共有 map に管理外の参照があります。", "DESIRED_CONFLICT")


def matches_observed_relation(managed, observed):
    """Exact bidirectional Config comparison, excluding health-only expectations."""
    from .desired_observation import differences

    return not differences(managed, observed) and not differences(observed, managed)


def remove_relations(before_rows, after_rows, text):
    """Delete owned import policy edges; keep every remaining shared object."""
    g = graph(text)
    observed, notes = project(text)
    actual = {identity("route_leaks", r): r for r in observed}
    old = {identity("route_leaks", r): r for r in before_rows}
    new = {identity("route_leaks", r): r for r in after_rows}
    deleted = {k: r for k, r in old.items() if k not in new}
    if not deleted:
        return [], []
    maps = {r["policy"][r["policy"]["type"] + "_route_map"] for r in deleted.values()}
    _assert_maps_owned(g, maps, before_rows)
    for key, row in deleted.items():
        if key not in actual or not matches_observed_relation(row, actual[key]):
            fail("削除対象の固定 Config と管理状態が一致しません。", "DESIRED_CONFLICT")
        if row["policy"]["type"] != "import":
            fail(
                "export 関係の削除には再分割した graph の受入が必要です。",
                "DESIRED_UNSUPPORTED",
            )
    # The entire affected graph must be owned before a reference is removed.
    for row in observed:
        direction = row["policy"]["type"]
        if (
            row["policy"][direction + "_route_map"] in maps
            and identity("route_leaks", row) not in old
        ):
            fail(
                "同じ map の全関係を管理開始してから削除してください。",
                "DESIRED_CONFLICT",
            )
    forward = []
    rollback = []

    def command(fwd, back):
        forward.extend(fwd)
        rollback[0:0] = back

    removed_objects = set()
    for name in sorted(maps):
        old_rows = [
            r for r in before_rows if r["policy"].get("import_route_map") == name
        ]
        remaining = [
            r for r in after_rows if r["policy"].get("import_route_map") == name
        ]
        removed = [
            r for r in deleted.values() if r["policy"].get("import_route_map") == name
        ]
        for row in removed:
            vrf = row["vrf"]["name"]
            af = row["address_family"]
            settings = g["vrfs"][vrf]["afs"][af]
            kept = {
                rt
                for r in remaining
                if r["vrf"]["name"] == vrf and r["address_family"] == af
                for rt in r["source_rts"]
            }
            for rt in set(row["source_rts"]) - kept:
                if rt in settings["export_rts"]:
                    fail(
                        "自 VRF の基本 RT と重なる import は自動削除できません。",
                        "DESIRED_CONFLICT",
                    )
                for evpn in (False, True):
                    leaf = f"route-target import {rt}" + (" evpn" if evpn else "")
                    if rt in settings["import_evpn" if evpn else "import_rts"]:
                        scope = [f"vrf context {vrf}", f"  address-family {af} unicast"]
                        command(
                            [*scope, "    no " + leaf, "  exit", "exit"],
                            [*scope, "    " + leaf, "  exit", "exit"],
                        )
        if not remaining:
            for vrf, af in sorted(
                {(r["vrf"]["name"], r["address_family"]) for r in old_rows}
            ):
                settings = g["vrfs"][vrf]["afs"][af]
                removed_rts = {
                    rt
                    for r in removed
                    if r["vrf"]["name"] == vrf and r["address_family"] == af
                    for rt in r["source_rts"]
                }
                if (
                    set(settings["import_rts"])
                    - set(settings["export_rts"])
                    - removed_rts
                ):
                    fail(
                        "残る import RT のフィルターを保持する必要があります。map を解除できません。",
                        "DESIRED_CONFLICT",
                    )
                scope = [f"vrf context {vrf}", f"  address-family {af} unicast"]
                command(
                    [*scope, f"    no import map {name}", "  exit", "exit"],
                    [*scope, f"    import map {name}", "  exit", "exit"],
                )
            original = []
            for seq, item in sorted(g["maps"][name].items()):
                original.extend(
                    [
                        f"route-map {name} {item['action']} {seq}",
                        *["  " + c for c in item["commands"]],
                        "exit",
                    ]
                )
            command([f"no route-map {name}"], original)
            removed_objects.add(("map", name))
        else:
            for seq, item in sorted(g["maps"][name].items()):
                lists = [
                    c.split()[-1]
                    for c in item["commands"]
                    if " address prefix-list " in c
                ]
                if lists and not any(
                    r["policy"]["import_prefix_list"] in lists for r in remaining
                ):
                    header = f"route-map {name} {item['action']} {seq}"
                    command(
                        ["no " + header],
                        [header, *["  " + c for c in item["commands"]], "exit"],
                    )
                    removed_objects.add(("seq", name, seq))
    # Delete only list objects whose every map reference was removed above.
    candidates = set()
    for row in deleted.values():
        p = row["policy"]
        af = row["address_family"]
        candidates.add(("prefix", af, p["import_prefix_list"]))
        for field in ("own_rt_list", "source_rt_list"):
            if field in p:
                candidates.add(("rt", p[field]))
    for obj in sorted(candidates):
        name = obj[-1]
        refs = {
            (m, seq)
            for m, seqs in g["maps"].items()
            for seq, item in seqs.items()
            if any(name in c.split() for c in item["commands"])
        }
        if any(
            ("map", m) not in removed_objects and ("seq", m, seq) not in removed_objects
            for m, seq in refs
        ):
            continue
        # Reject unknown non-map uses; do not infer ownership from naming.
        if any(
            name in line.split()
            and not any(
                s in line
                for s in ("extcommunity-list ", "prefix-list ", "match extcommunity ")
            )
            for line in text.splitlines()
        ):
            continue
        if obj[0] == "prefix":
            rules = g["prefixes"].get((obj[1], name), {})
            command(
                [f"no {'ip' if obj[1] == 'ipv4' else 'ipv6'} prefix-list {name}"],
                [v["raw"] for _, v in sorted(rules.items())],
            )
        else:
            entries = g["rt_lists"].get(name, [])
            if entries:
                command(
                    ["no " + entries[0]["raw"].split(" seq ")[0].split(" permit ")[0]],
                    [e["raw"] for e in entries],
                )
    return forward, rollback
