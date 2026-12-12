"""Review-only route-leak rendering through the existing desired renderer."""

from collections import defaultdict
from hashlib import sha256

from .desired_leaks import expanded_pattern, prefix_map
from .desired_state import fail
from .route_leak_config import graph, matches_observed_relation
from .route_leak_export import regions


def new_relations(rows, text, *, hostname=None):
    """Build only absent policy objects; never replace a pre-existing binding."""
    g = graph(text)
    groups = defaultdict(list)
    for row in rows:
        direction = row["policy"]["type"]
        source = row["peer_vrf"] if direction == "import" else row["vrf"]
        if source.get("auxiliary_routes"):
            fail(
                "補助 static の生成・転送確認は通信端点の受入後に対応します。",
                "DESIRED_UNSUPPORTED",
            )
        af = row["address_family"]
        for side, endpoint in (
            ("自 VRF", row["vrf"]["name"]),
            ("対向 VRF", row["peer_vrf"]["name"]),
        ):
            vrf = g["vrfs"].get(endpoint)
            if vrf is None or af not in vrf["afs"]:
                section = f"vrf context {endpoint}" if vrf is None else f"address-family {af} unicast"
                location = f"{hostname} の固定 Config" if hostname else "固定 Config"
                fail(
                    f"{location} で{side} {endpoint}（{af}）の「{section}」を確認できません。",
                    "DESIRED_INCOMPLETE",
                )
        groups[(row["vrf"]["name"], row["address_family"], direction)].append(row)
    objects = {}
    bindings = []
    from .desired_leak_edit import overlaps

    warnings = [
        dict(code="PREFIX_CONTAINMENT_REVIEW", message=w)
        for w in overlaps([r for r in rows if r["policy"]["type"] == "import"])
    ]

    def add(key, commands):
        if key in objects and objects[key] != commands:
            fail(
                "同じ名前の共有 policy に異なる条件が指定されています。",
                "DESIRED_CONFLICT",
            )
        objects[key] = commands

    def prefix(name, af, rules):
        values = prefix_map(rules, af)
        lines = []
        for n, (_, r) in enumerate(sorted(values.items()), 1):
            if r.get("expectation", "allowed") not in {"allowed", "required"}:
                fail("prefix の期待値を確認してください。")
            line = f"{'ip' if af == 'ipv4' else 'ipv6'} prefix-list {name} seq {n * 10} permit {r['prefix']}"
            for f in ("ge", "le"):
                if f in r:
                    line += f" {f} {r[f]}"
            lines.append(line)
        if not lines:
            fail("許可する prefix がありません。")
        add(("prefix", af, name), lines)

    def rtlist(name, policy, targets, vni):
        lines = []
        for index, rt in enumerate(sorted(set(targets)), 1):
            if rt == "auto":
                fail("auto RT を解決できません。", "DESIRED_INCOMPLETE")
            if policy["rt_list_type"] == "standard":
                value = "rt " + rt
            else:
                template = policy.get(
                    "expanded_rt_pattern_template", "(^|[^0-9]){{ RT }}([^0-9]|$)"
                )
                pattern = expanded_pattern(template, rt=rt, vni=vni)
                value = '"' + pattern + '"'
                if template not in {
                    "(^|[^0-9]){{ RT }}([^0-9]|$)",
                    "(^|[^0-9]){{ ASN }}:{{ VNI }}([^0-9]|$)",
                }:
                    warnings.append(
                        dict(
                            code="EXPANDED_RT_PATTERN_REVIEW",
                            rt=rt,
                            expression=pattern,
                            message="利用者指定の式です。部分一致・起源欠落を実機で確認してください。",
                        )
                    )
            lines.append(
                f"ip extcommunity-list {policy['rt_list_type']} {name} seq {index * 10} permit {value}"
            )
        add(("rt", name), lines)

    for (vrf, af, direction), members in sorted(groups.items()):
        members = sorted(members, key=lambda r: r["peer_vrf"]["name"])
        names = {r["policy"][direction + "_route_map"] for r in members}
        if len(names) != 1:
            fail("同じ VRF／AF／方向の route-map 名を統一してください。")
        name = names.pop()
        current = g["vrfs"][vrf]["afs"][af]
        if current.get(direction + "_map"):
            fail(
                "既存の import／export map は明示取込してから編集してください。",
                "DESIRED_CONFLICT",
            )
        sections = []
        if direction == "import":
            retained_rts = set(current["export_rts"]) | {
                rt for r in members for rt in r["source_rts"]
            }
            if "auto" in retained_rts or set(current["import_rts"]) - retained_rts:
                fail(
                    "既存の通常 import RT に管理対象外の関係があります。新しい import map で制限せず、先に取込範囲を確認してください。",
                    "DESIRED_CONFLICT",
                )
            self_policies = {
                (
                    r["policy"]["preserve_self"],
                    r["policy"]["own_rt_list"],
                    r["policy"]["rt_list_type"],
                    r["policy"].get("expanded_rt_pattern_template"),
                )
                for r in members
            }
            if len(self_policies) != 1:
                fail(
                    "共有 import map の自 VRF 保持条件が一致しません。",
                    "DESIRED_CONFLICT",
                )
            p = members[0]["policy"]
            if p["preserve_self"]:
                own = current["export_rts"]
                if not own:
                    fail("自 VRF export RT が未確認です。", "DESIRED_INCOMPLETE")
                rtlist(p["own_rt_list"], p, own, g["vrfs"][vrf]["vni"])
                sections.append((10, [f"  match extcommunity {p['own_rt_list']}"]))
            unique = {}
            for row in sorted(members, key=lambda r: r["peer_vrf"]["name"]):
                p = row["policy"]
                plist = p["import_prefix_list"]
                prefix(plist, af, row["prefixes"])
                commands = [
                    f"  match {'ip' if af == 'ipv4' else 'ipv6'} address prefix-list {plist}"
                ]
                if p["match_mode"] == "rt_and_prefix":
                    rtlist(
                        p["source_rt_list"],
                        p,
                        row["source_rts"],
                        g["vrfs"][row["peer_vrf"]["name"]]["vni"],
                    )
                    commands.insert(0, f"  match extcommunity {p['source_rt_list']}")
                unique[tuple(commands)] = commands
                for rt in row["source_rts"]:
                    for evpn in (False, True):
                        key = "import_evpn" if evpn else "import_rts"
                        if rt not in current[key]:
                            bindings.append(
                                (
                                    vrf,
                                    af,
                                    f"route-target import {rt}"
                                    + (" evpn" if evpn else ""),
                                )
                            )
            for index, commands in enumerate(sorted(unique.values()), 2):
                sections.append((index * 10, commands))
            map_lines = []
            for seq, commands in sections:
                map_lines.extend([f"route-map {name} permit {seq}", *commands, "exit"])
            map_lines.extend([f"route-map {name} deny 65535", "exit"])
        else:
            for row in members:
                wanted = set(row["policy"]["export_rts"])
                peer = row["peer_vrf"]["name"]
                imported = set(g["vrfs"][peer]["afs"][af]["import_rts"])
                if not wanted <= imported:
                    fail(
                        "受信側の通常 import RT が不足しています。送受信両側の設定を確認してください。",
                        "DESIRED_INCOMPLETE",
                    )
                unexpected = [
                    name
                    for name, item in g["vrfs"].items()
                    if name not in {vrf, peer}
                    and wanted & set(item["afs"].get(af, {}).get("import_rts", []))
                ]
                if unexpected:
                    fail(
                        "export RT を取り込む第三 VRF があります。共有 RT の影響範囲を確認してください。",
                        "DESIRED_CONFLICT",
                    )
            map_lines = []
            # Keep explicit names for single destinations. For overlapping
            # regions the compiler owns collision-checked derived list names.
            compiled = regions(members, af)
            for index, region in enumerate(compiled, 1):
                digest = sha256(
                    repr((region["rule"], region["rts"])).encode()
                ).hexdigest()[:12]
                base = members[0]["policy"]["export_prefix_list"]
                plist = base if len(compiled) == 1 else base[:220] + "_" + digest
                prefix(plist, af, [region["rule"]])
                map_lines.extend(
                    [
                        f"route-map {name} permit {index * 10}",
                        f"  match {'ip' if af == 'ipv4' else 'ipv6'} address prefix-list {plist}",
                        f"  set extcommunity rt {' '.join(region['rts'])} additive",
                        "exit",
                    ]
                )
            map_lines.extend([f"route-map {name} permit 65535", "exit"])
        add(("map", name), map_lines)
        bindings.append((vrf, af, f"{direction} map {name}"))
    for key in objects:
        if (
            key[0] == "map"
            and key[1] in g["maps"]
            or key[0] == "rt"
            and key[1] in g["rt_lists"]
            or key[0] == "prefix"
            and (key[1], key[2]) in g["prefixes"]
        ):
            fail(
                "同名の既存 map／list は自動で上書きしません。名称と所有範囲を確認してください。",
                "DESIRED_CONFLICT",
            )
        # Recognized as well as unsupported references block name reuse.
        if any(key[-1] in line.split() for line in text.splitlines()):
            fail(
                "生成名に既存設定の参照があります。別名を指定してください。",
                "DESIRED_CONFLICT",
            )
    forward = []
    rollback = []
    for key, commands in sorted(
        objects.items(), key=lambda x: ({"rt": 0, "prefix": 1, "map": 2}[x[0][0]], x[0])
    ):
        forward.extend(commands)
        if key[0] == "map":
            remove = f"no route-map {key[1]}"
        elif key[0] == "rt":
            remove = "no " + commands[0].split(" seq ")[0]
        else:
            remove = f"no {'ip' if key[1] == 'ipv4' else 'ipv6'} prefix-list {key[2]}"
        rollback.insert(0, remove)
    for vrf, af, command in sorted(set(bindings)):
        forward.extend(
            [
                f"vrf context {vrf}",
                f"  address-family {af} unicast",
                "    " + command,
                "  exit",
                "exit",
            ]
        )
        rollback[0:0] = [
            f"vrf context {vrf}",
            f"  address-family {af} unicast",
            "    no " + command,
            "  exit",
            "exit",
        ]
    return forward, rollback, warnings


def edit_relations(before, after, text):
    """Review a complete import-map replacement without deleting old objects."""
    from .desired_state import identity
    from .route_leak_config import project, prefix_delta, _assert_maps_owned
    from .transform import split_config_sections

    key = lambda r: identity("route_leaks", r)
    old = {key(r): r for r in before}
    new = {key(r): r for r in after}
    if old.keys() != new.keys():
        fail(
            "map 再構成と関係の増減は別の候補で確認してください。",
            "DESIRED_UNSUPPORTED",
        )
    changed = {k for k in old if old[k]["policy"] != new[k]["policy"]}
    if not changed:
        fwd, back = prefix_delta(before, after, text)
        return fwd, back, []
    g = graph(text)
    observed, notes = project(text)
    actual = {key(r): r for r in observed}
    groups = {(old[k]["vrf"]["name"], old[k]["address_family"]) for k in changed}
    handled, forward, rollback, warnings = set(), [], [], []
    for vrf, af in sorted(groups):
        keys = {
            k
            for k, r in old.items()
            if (r["vrf"]["name"], r["address_family"], r["policy"]["type"])
            == (vrf, af, "import")
        }
        if not keys or not keys <= changed:
            fail(
                "同じ VRF／AF の全 import 関係をまとめて再構成してください。",
                "DESIRED_CONFLICT",
            )
        if any(n["key"] == f"{vrf}/{af}" for n in notes):
            fail("既存 map の解析が不完全です。", "DESIRED_INCOMPLETE")
        observed_keys = {
            key(r)
            for r in observed
            if (r["vrf"]["name"], r["address_family"], r["policy"]["type"])
            == (vrf, af, "import")
        }
        if keys != observed_keys or any(
            not matches_observed_relation(old[k], actual[k]) for k in keys
        ):
            fail(
                "固定 Config と管理状態の全 import 関係を一致させてください。",
                "DESIRED_CONFLICT",
            )
        old_names = {old[k]["policy"]["import_route_map"] for k in keys}
        new_names = {new[k]["policy"].get("import_route_map") for k in keys}
        if len(old_names) != 1 or len(new_names) != 1 or old_names & new_names:
            fail(
                "再構成では共有 map の新しい名前を指定してください。",
                "DESIRED_CONFLICT",
            )
        _assert_maps_owned(g, old_names, before)
        variable = {
            "import_route_map",
            "import_prefix_list",
            "own_rt_list",
            "source_rt_list",
            "match_mode",
        }
        for k in keys:
            clean = lambda r: {
                f: v for f, v in r.items() if f not in {"prefixes", "policy"}
            }
            policy = lambda r: {
                f: v for f, v in r["policy"].items() if f not in variable
            }
            if (
                clean(old[k]) != clean(new[k])
                or policy(old[k]) != policy(new[k])
                or new[k]["policy"].get("match_mode") != "rt_and_prefix"
            ):
                fail(
                    "対向別分離では RT・自 VRF 保持・方向を変えず、RT と prefix の両条件を指定してください。",
                    "DESIRED_UNSUPPORTED",
                )
        from .desired_leak_edit import overlaps

        warnings.extend(
            dict(code="PREFIX_CONTAINMENT_REVIEW", message=w)
            for w in overlaps([new[k] for k in keys])
        )
        old_name, new_name = next(iter(old_names)), next(iter(new_names))
        # Remove only the binding from the compiler's view. Existing objects and
        # every other reference remain visible to its name-collision checks.
        virtual, removed = [], 0
        for section in split_config_sections(text):
            current_af = None
            for i, line in enumerate(section):
                stripped = line.strip()
                if stripped.startswith("address-family "):
                    current_af = stripped.split()[1]
                if (
                    section[0].strip() == f"vrf context {vrf}"
                    and current_af == af
                    and stripped == f"import map {old_name}"
                ):
                    removed += 1
                    continue
                virtual.append(line)
        if removed != 1:
            fail("既存 map の適用箇所を一意に確認できません。", "DESIRED_CONFLICT")
        fwd, back, extra = new_relations(
            [new[k] for k in sorted(keys)], "\n".join(virtual)
        )

        # A policy split preserves existing RT imports, including their EVPN
        # distinction. The new-policy compiler also supports adding RT bindings;
        # those additions are outside the scope of this replacement.
        def keep_rt_bindings(lines):
            result, i = [], 0
            while i < len(lines):
                if (
                    lines[i].startswith("vrf context ")
                    and i + 4 < len(lines)
                    and lines[i + 2]
                    .strip()
                    .removeprefix("no ")
                    .startswith("route-target ")
                ):
                    i += 5
                else:
                    result.append(lines[i])
                    i += 1
            return result

        fwd, back = keep_rt_bindings(fwd), keep_rt_bindings(back)
        # Install the replacement binding only after its complete policy exists.
        # Restore the old binding before deleting any newly owned object.
        fwd.insert(
            fwd.index(f"    import map {new_name}"), f"    no import map {old_name}"
        )
        back.insert(
            back.index(f"    no import map {new_name}") + 1,
            f"    import map {old_name}",
        )
        forward.extend(fwd)
        rollback[0:0] = back
        warnings.extend(extra)
        handled.update(keys)
    fwd, back = prefix_delta(
        before, [old[key(r)] if key(r) in handled else r for r in after], text
    )
    return fwd + forward, rollback + back, warnings


def edit_and_remove_relations(before, retained, text):
    """Validate removals first; include disappearing consumers in shared checks."""
    from copy import deepcopy
    from .desired_state import identity
    from .route_leak_config import remove_relations

    key = lambda r: identity("route_leaks", r)
    remaining = {key(r): r for r in retained}
    deleted = [r for r in before if key(r) not in remaining]
    remove_forward, remove_back = remove_relations(before, retained, text)
    if not deleted:
        return edit_relations(before, retained, text)
    if any(
        r["policy"] != remaining[key(r)]["policy"]
        for r in before
        if key(r) in remaining
    ):
        fail(
            "関係削除と map の分離は別の候補で確認してください。", "DESIRED_UNSUPPORTED"
        )
    # A disappearing reference participates in the shared-list validation with
    # the final shared condition. It is not reinserted into desired state.
    reviewed = list(retained)
    for old in deleted:
        row = deepcopy(old)
        direction = old["policy"]["type"]
        peers = [
            r
            for r in retained
            if r["address_family"] == old["address_family"]
            and r["policy"].get(r["policy"]["type"] + "_prefix_list")
            == old["policy"].get(direction + "_prefix_list")
        ]
        if peers:
            row["prefixes"] = deepcopy(peers[0]["prefixes"])
        reviewed.append(row)
    forward, back, notes = edit_relations(before, reviewed, text)
    return forward + remove_forward, remove_back + back, notes
