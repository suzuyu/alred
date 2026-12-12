"""VLAN allocation policy compiler and pure scope/availability resolver.

The caller supplies published group/device identities and normalized evidence.
This module performs no I/O, reservation, candidate mutation or device access.
"""

from copy import deepcopy
from hashlib import sha256
import json

from .resource_allocation import fail, _ranges
from .schema import validate_document, DocumentValidationError


def digest(value):
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def numbers(ranges):
    return {n for a, b in _ranges(ranges, 4094) for n in range(a, b + 1)}


def _subset(child, parent, label):
    if not child <= parent:
        fail(f"{label} を親範囲内にしてください。")


def require_overlay_pools(spec):
    """Do not allow another purpose to use the Overlay allocator or IAM path.

    Missing purpose is the original L2-only contract. Never mutate a pinned
    policy to supply defaults: its hash is evidence for existing reservations.
    """
    for name, pool in spec["pools"].items():
        if pool.get("purpose", "overlay_l2") != "overlay_l2":
            fail(
                f"VLAN プール {name}: 用途は Overlay L2VNI 用（overlay_l2）のみ対応しています。"
                "非 VNI 用の番号は範囲外または除外範囲で保護してください。"
            )


def compile_policy(
    document,
    *,
    project,
    fabric,
    devices,
    groups,
    inventory_revision,
    group_sources=None,
):
    """Pin trusted hostname->UUID and (source file, group)->host membership.

    No path in group_ref is opened here. The inventory adapter resolves fixed
    published/saved sources; arbitrary filesystem paths are not supported.
    """
    try:
        validate_document(document, kind="VlanAllocationPolicy")
    except DocumentValidationError as exc:
        purpose_issue = next(
            (
                issue
                for issue in exc.issues
                if issue.path.startswith("/spec/pools/")
                and issue.path.endswith("/purpose")
            ),
            None,
        )
        if purpose_issue:
            fail(
                f"{purpose_issue.path}: 用途は Overlay L2VNI 用（overlay_l2）のみ対応しています。"
                "非 VNI 用の番号は範囲外または除外範囲で保護してください。"
            )
        fail(str(exc))
    meta = document["metadata"]
    if meta["project"] != project or meta["fabric"] != fabric:
        fail("割当方針の Project／Fabric が一致しません。")
    if (
        not devices
        or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or not v
            for k, v in devices.items()
        )
        or len(set(devices.values())) != len(devices)
    ):
        fail("公開機器 ID の対応が一意ではありません。", "ALLOCATION_COVERAGE")
    s = deepcopy(document["spec"])
    f = s["fabric"]
    f.setdefault("exclusions", [])
    allowed = numbers(f["allowed_ranges"])
    _subset(numbers(f["default_ranges"]), allowed, "Fabric 既定範囲")
    _subset(numbers(f["exclusions"]), allowed, "Fabric 除外範囲")
    s.setdefault("group_policies", {})
    s.setdefault("shared_rules", {})
    s["defaults"].setdefault("allow_mode_override", True)
    require_overlay_pools(s)
    pools = s["pools"]
    if s["defaults"]["pool"] not in pools:
        fail("既定の VLAN プールがありません。")
    for pool in pools.values():
        pool.setdefault("exclusions", [])
        _subset(numbers(pool["ranges"]), allowed, "プール範囲")
        _subset(numbers(pool["exclusions"]), numbers(pool["ranges"]), "プール除外")
    traditional = s.get("traditional_l3")
    if traditional:
        dedicated = numbers(traditional["ranges"])
        _subset(dedicated, allowed - numbers(f["exclusions"]), "従来型 L3VNI 用 VLAN")
        for pool in pools.values():
            if dedicated & (numbers(pool["ranges"]) - numbers(pool["exclusions"])):
                fail("従来型 L3VNI と L2VNI の利用範囲が重複しています。")
    membership = {}
    seen_refs = set()
    for key, g in s["group_policies"].items():
        ref = (g["group_ref"]["file"], g["group_ref"]["name"])
        if ref in seen_refs:
            fail("同じ公開 group に複数の割当方針を定義できません。")
        seen_refs.add(ref)
        hosts = groups.get(ref)
        if (
            not hosts
            or len(set(hosts)) != len(hosts)
            or not set(hosts) <= devices.keys()
        ):
            fail(
                "割当 group の公開メンバー・Fabric を確認してください。",
                "ALLOCATION_COVERAGE",
            )
        membership[key] = sorted(devices[h] for h in hosts)
        g.setdefault("ranges", deepcopy(f["default_ranges"]))
        g.setdefault("exclusions", [])
        g.setdefault("shared_rules", [])
        g.setdefault("exclusive_ranges", [])
        g.setdefault("allow_mode_override", True)
        _subset(numbers(g["ranges"]), allowed, "グループ範囲")
        _subset(numbers(g["exclusions"]), numbers(g["ranges"]), "グループ除外")
        if (
            g["default_mode"] not in g["mode_pools"]
            or not set(g["mode_pools"].values()) <= pools.keys()
        ):
            fail("グループの既定方式・参照プールを確認してください。")
        if not g["allow_mode_override"] and g["shared_rules"]:
            fail("方式変更を禁止するグループは共通ルールに参加できません。")
        for ex in g["exclusive_ranges"]:
            _subset(numbers(ex["ranges"]), numbers(g["ranges"]), "専用範囲")
        for rule in g["shared_rules"]:
            if (
                rule not in s["shared_rules"]
                or key not in s["shared_rules"][rule]["groups"]
            ):
                fail("共通ルールとグループの参加指定が一致しません。")
    for key, rule in s["shared_rules"].items():
        if rule["pool"] not in pools or not set(rule["groups"]) <= membership.keys():
            fail("共通ルールのグループ・プール参照を確認してください。")
        if any(
            key not in s["group_policies"][g]["shared_rules"]
            or "device_group" not in s["group_policies"][g]["mode_pools"]
            for g in rule["groups"]
        ):
            fail("共通ルールの相互参照とグループ統一プールが必要です。")
    # Reject mutually contradictory exclusive rules even before any allocation.
    protections = {}
    for key, g in s["group_policies"].items():
        for ex in g["exclusive_ranges"]:
            for host in membership[key]:
                for n in numbers(ex["ranges"]):
                    entry = protections.setdefault((host, n), set(ex["allowed_modes"]))
                    entry.intersection_update(ex["allowed_modes"])
                    if not entry:
                        fail("同じ機器・番号の専用保護に共通の許可方式がありません。")
    compiled = dict(
        project=project,
        fabric=fabric,
        revision=meta["revision"],
        spec=s,
        devices=dict(sorted(devices.items())),
        memberships=membership,
        inventory_revision=inventory_revision,
    )
    used_sources = {g["group_ref"]["file"] for g in s["group_policies"].values()}
    pinned_sources = {
        k: v for k, v in (group_sources or {}).items() if k in used_sources
    }
    if pinned_sources:
        compiled["group_sources"] = pinned_sources
    compiled["hash"] = digest(compiled)
    return compiled


def _group_range(policy, key, mode):
    s = policy["spec"]
    g = s["group_policies"][key]
    pool_id = g["mode_pools"].get(mode)
    if not pool_id:
        fail(
            "選択したグループでこの割当方式は許可されていません。",
            "ALLOCATION_FORBIDDEN",
        )
    p = s["pools"][pool_id]
    return (
        (numbers(g["ranges"]) & numbers(p["ranges"]))
        - numbers(g["exclusions"])
        - numbers(p["exclusions"])
    )


def resolve_units(
    policy,
    *,
    targets,
    pairs,
    mode=None,
    group_policies=None,
    shared_rule=None,
    pool=None,
):
    """Resolve stable UUID-based units. pairs is trusted {pair_id: [device UUID]}.

    targets are device UUIDs, not client-supplied scope members. Group claims
    include every pinned member, even when only one pair will be deployed.
    """
    if mode is not None and (
        not isinstance(mode, str)
        or mode not in {"vpc_pair", "device_group", "shared_groups", "fabric"}
    ):
        fail("VLAN 割当方式を確認してください。")
    if any(v is not None and not isinstance(v, str) for v in (shared_rule, pool)):
        fail("共通ルール・プールは名前で指定してください。")
    s = policy["spec"]
    require_overlay_pools(s)
    known = set(policy["devices"].values())
    if (
        not isinstance(targets, (list, tuple))
        or not targets
        or any(not isinstance(h, str) for h in targets)
        or len(set(targets)) != len(targets)
        or not set(targets) <= known
    ):
        fail("対象機器 ID・重複・Fabric を確認してください。")
    selected_targets = set(targets)
    member = {k: set(v) for k, v in policy["memberships"].items()}
    if group_policies is not None and (
        not isinstance(group_policies, list)
        or any(not isinstance(g, str) for g in group_policies)
    ):
        fail("割当グループは名前の配列で指定してください。")
    group_policies = list(group_policies or [])
    if (
        len(set(group_policies)) != len(group_policies)
        or not set(group_policies) <= member.keys()
    ):
        fail("割当グループの指定を確認してください。")
    if shared_rule:
        if group_policies or pool or mode not in (None, "shared_groups"):
            fail("共通ルールと個別グループ・プール・方式を混在させないでください。")
        rule = s["shared_rules"].get(shared_rule)
        if not rule:
            fail("指定した共通ルールがありません。")
        group_policies = list(rule["groups"])
        mode = "shared_groups"
    elif mode == "shared_groups":
        fail("共通ルールを指定してください。")
    registered = [g for g in member if member[g] & selected_targets]
    if not group_policies and mode != "fabric" and registered:
        covering = [g for g in registered if selected_targets <= member[g]]
        if len(covering) != 1:
            fail("複数の割当グループがあります。用途を選択してください。")
        group_policies = covering
    if group_policies and pool:
        fail("グループのプールは管理方針から解決します。")
    if mode is None:
        defaults = {s["group_policies"][g]["default_mode"] for g in group_policies}
        if len(defaults) > 1:
            fail("グループの既定方式が異なります。方式を選択してください。")
        mode = next(iter(defaults)) if defaults else s["defaults"]["mode"]
    if mode not in {"vpc_pair", "device_group", "shared_groups", "fabric"}:
        fail("VLAN 割当方式を確認してください。")
    if mode == "fabric":
        if group_policies or shared_rule:
            fail("Fabric 全体方式とグループ指定は併用できません。")
        group_policies = sorted(member)
    for g in group_policies:
        setting = s["group_policies"][g]
        if not setting["allow_mode_override"] and mode != setting["default_mode"]:
            fail("このグループでは割当方式を変更できません。", "ALLOCATION_FORBIDDEN")
    if (
        not group_policies
        and not s["defaults"]["allow_mode_override"]
        and mode != s["defaults"]["mode"]
    ):
        fail("既定の割当方式から変更できません。", "ALLOCATION_FORBIDDEN")
    if mode == "device_group" and not group_policies:
        fail("統一するグループを選択してください。")
    if (
        mode != "fabric"
        and group_policies
        and not selected_targets <= set().union(*(member[g] for g in group_policies))
    ):
        fail("選択グループに対象機器が含まれていません。", "ALLOCATION_COVERAGE")
    if (
        mode != "shared_groups"
        and any(
            member[a] & member[b]
            for i, a in enumerate(group_policies)
            for b in group_policies[i + 1 :]
        )
        and mode != "fabric"
    ):
        fail("重複グループの独立割当はできません。共通ルールを指定してください。")
    if mode == "device_group" and any(
        not (member[g] & selected_targets) for g in group_policies
    ):
        fail("設定対象を含まない独立グループは選択できません。")
    # Every observed vPC pair touching the protected group must be complete.
    protected = (
        known
        if mode == "fabric"
        else (
            set().union(*(member[g] for g in group_policies))
            if group_policies
            else selected_targets
        )
    )
    pair_members = {}
    seen = set()
    for key, values in pairs.items():
        values = set(values)
        if not values & protected:
            continue
        if (
            len(values) != 2
            or key.endswith(":unresolved")
            or not values <= known
            or seen & values
        ):
            fail("vPC ペアの識別・機器 ID を確認してください。", "ALLOCATION_COVERAGE")
        seen.update(values)
        if not values <= protected or (
            values & selected_targets and not values <= selected_targets
        ):
            fail(
                "vPC ペアの両機を範囲・設定対象に含めてください。",
                "ALLOCATION_COVERAGE",
            )
        if any(values & member[g] and not values <= member[g] for g in group_policies):
            fail(
                "割当グループに vPC ペアの両機を含めてください。", "ALLOCATION_COVERAGE"
            )
        pair_members[key] = values
    units = []
    if mode == "vpc_pair":
        if not selected_targets <= seen:
            fail("確認済み vPC ペアが不足しています。", "ALLOCATION_COVERAGE")
        for key, values in pair_members.items():
            if not values & selected_targets:
                continue
            gs = [g for g in group_policies if values <= member[g]]
            if group_policies and len(gs) != 1:
                fail("各ペアを一つの割当グループへ対応付けてください。")
            units.append(("pair:" + digest(sorted(values)), values, gs))
    elif mode == "device_group":
        units = [("group:" + g, member[g], [g]) for g in group_policies]
    elif mode == "shared_groups":
        units = [("shared:" + shared_rule, protected, group_policies)]
    else:
        units = [("fabric:" + policy["fabric"], known, group_policies)]
    base = numbers(s["fabric"]["allowed_ranges"]) - numbers(s["fabric"]["exclusions"])
    resolved = []
    for key, members, gs in units:
        candidates = set(base)
        if gs:
            for g in gs:
                candidates &= _group_range(
                    policy, g, "device_group" if mode == "shared_groups" else mode
                )
        else:
            p = s["pools"].get(pool or s["defaults"]["pool"])
            if p is None:
                fail("指定した VLAN プールがありません。")
            candidates &= numbers(s["fabric"]["default_ranges"]) & numbers(p["ranges"])
            candidates -= numbers(p["exclusions"])
        if mode == "shared_groups":
            p = s["pools"][s["shared_rules"][shared_rule]["pool"]]
            candidates &= numbers(p["ranges"])
            candidates -= numbers(p["exclusions"])
        for g, settings in s["group_policies"].items():
            if not members & member[g]:
                continue
            for ex in settings["exclusive_ranges"]:
                if mode not in ex["allowed_modes"]:
                    candidates -= numbers(ex["ranges"])
        pool_ids = {
            s["group_policies"][g]["mode_pools"][
                "device_group" if mode == "shared_groups" else mode
            ]
            for g in gs
        }
        if not gs:
            pool_ids.add(pool or s["defaults"]["pool"])
        if mode == "shared_groups":
            pool_ids.add(s["shared_rules"][shared_rule]["pool"])
        resolved.append(
            dict(
                id=key,
                mode=mode,
                members=sorted(members),
                targets=sorted(members & selected_targets),
                groups=sorted(gs),
                pools=sorted(pool_ids),
                numbers=sorted(candidates),
            )
        )
    return sorted(resolved, key=lambda x: x["id"])


def availability(
    policy,
    units,
    *,
    observed,
    claims=(),
    desired=(),
    roles=None,
    complete=True,
    forbidden=None,
):
    """Compute statistics/choices from the same sets, without treating gaps free.

    observed: {device UUID: iterable of used VLANs}; missing hosts fail closed.
    claims/desired: {fabric, members, vlan, mode}; includes all active owners.
    roles is a trusted effective-role set over the ENTIRE protected scope.
    forbidden holds supported platform-specific exclusions by device UUID.
    """
    require_overlay_pools(policy["spec"])
    roles = set(roles) if roles is not None else None  # None: trusted standalone CLI
    forbidden = forbidden or {}
    pools = policy["spec"]["pools"].values()
    blocked_roles = set()
    if roles is not None:
        for pool in pools:
            if not roles & set(pool["roles"]):
                blocked_roles |= numbers(pool["ranges"]) - numbers(pool["exclusions"])
    rows = []
    for unit in units:
        if roles is not None and any(
            not roles & set(policy["spec"]["pools"][p]["roles"]) for p in unit["pools"]
        ):
            fail("選択した VLAN プールの利用権限がありません。", "ALLOCATION_FORBIDDEN")
        members = set(unit["members"])
        eligible = set(unit["numbers"])
        eligible -= set().union(*(set(forbidden.get(h, [])) for h in members))
        denied = eligible & blocked_roles
        eligible -= denied
        observed_used = (
            set().union(*(set(observed.get(h, [])) for h in members)) & eligible
        )
        held = {
            c["vlan"]
            for c in (*claims, *desired)
            if c["fabric"] == policy["fabric"]
            and (
                c.get("mode") == "fabric"
                or unit["mode"] == "fabric"
                or members & set(c["members"])
            )
        } & eligible
        complete_here = complete and members <= observed.keys()
        unknown = set() if complete_here else eligible - observed_used - held
        free = eligible - observed_used - held - unknown
        total = len(eligible)
        rows.append(
            dict(
                unit=deepcopy(unit),
                eligible=total,
                used=len(observed_used),
                held_only=len(held - observed_used),
                occupied=len(observed_used | held),
                unknown=len(unknown),
                free=len(free) if complete_here else None,
                usage_percent=100 * len(observed_used) / total
                if total and complete_here
                else None,
                occupancy_percent=100 * len(observed_used | held) / total
                if total and complete_here
                else None,
                complete=complete_here,
                free_numbers=sorted(free),
                denied_numbers=sorted(denied),
                used_numbers=sorted(observed_used),
                held_numbers=sorted(held),
                reason=None
                if complete_here
                else "観測不足のため空き数を算出できません。",
            )
        )
    return rows


def choose(rows, *, fixed=None):
    """Pick independently per unit, or verify exact per-device manual values."""
    if fixed is not None and not isinstance(fixed, dict):
        fail("固定 VLAN は機器 ID と番号の対応で指定してください。")
    targets = {h for row in rows for h in row["unit"]["targets"]}
    if fixed is not None and set(fixed) != targets:
        fail("手入力 VLAN は設定対象すべての実効値を指定してください。")
    if fixed is not None and any(
        type(n) is not int or not 1 <= n <= 4094 for n in fixed.values()
    ):
        fail("固定 VLAN は 1～4094 の整数で指定してください。")
    result = []
    for row in rows:
        unit = row["unit"]
        if not row["complete"]:
            fail("確保範囲の Config 観測が不足しています。", "ALLOCATION_COVERAGE")
        values = {fixed[h] for h in unit["targets"]} if fixed else set()
        if len(values) > 1 or any(type(n) is not int for n in values):
            fail("同じ統一単位の VLAN が一致しません。", "ALLOCATION_CONFLICT")
        number = next(iter(values)) if values else next(iter(row["free_numbers"]), None)
        if number is None:
            fail("選択範囲に空き VLAN がありません。", "ALLOCATION_EXHAUSTED")
        if number not in row["free_numbers"]:
            fail(
                "指定 VLAN は使用中・予約済み、または許可範囲外です。",
                "ALLOCATION_CONFLICT",
            )
        result.append(
            dict(
                id=unit["id"],
                mode=unit["mode"],
                members=unit["members"],
                targets=unit["targets"],
                vlan=number,
            )
        )
    return result
