"""Review-only grouping of import filters and explicitly confirmed prefix intent."""

from copy import deepcopy
from hashlib import sha256
from ipaddress import ip_interface, ip_network

from .desired_leaks import prefix_map, update_prefixes
from .desired_state import fail, identity, effective


def _field(row, suffix):
    return row["policy"].get(row["policy"]["type"] + suffix)


def context(state, observed, ident):
    all_rows = state["spec"]["route_leaks"]
    selected = next((r for r in all_rows if r["id"] == ident), None)
    if selected is None:
        fail("対象の管理関係を再取得してください。", "DESIRED_STALE")
    if selected["policy"]["type"] != "import":
        fail("対向別の整理は import 関係を対象とします。", "DESIRED_UNSUPPORTED")
    af = selected["address_family"]
    hosts = set(selected["targets"]["devices"])
    members = [
        r
        for r in all_rows
        if r["address_family"] == af
        and _field(r, "_prefix_list") == _field(selected, "_prefix_list")
        and hosts & set(r["targets"]["devices"])
    ]
    if any(
        r["policy"]["type"] != "import"
        or set(r["targets"]["devices"]) != hosts
        or r["vrf"] != selected["vrf"]
        or _field(r, "_route_map") != _field(selected, "_route_map")
        for r in members
    ):
        fail(
            "共有先の機器範囲・自 VRF・方向・map が異なります。共有全体の個別レビューが必要です。",
            "DESIRED_UNSUPPORTED",
        )
    keys = {identity("route_leaks", r) for r in members}
    evidence = []
    for host in sorted(hosts):
        h = observed["hosts"].get(host, {})
        if h.get("status") != "OBSERVED" or not h.get("route_leaks_complete", False):
            fail(f"{host}: 参照関係の観測が不完全です。", "DESIRED_INCOMPLETE")
        for r in h["resources"]["route_leaks"]:
            if (
                r["address_family"] == af
                and _field(r, "_prefix_list") == _field(selected, "_prefix_list")
                and identity("route_leaks", r) not in keys
            ):
                fail(
                    f"{host}: 同じ list に未管理の関係があります。先に共有先を取り込んでください。",
                    "DESIRED_CONFLICT",
                )
        actual = {identity("route_leaks", r): r for r in h["resources"]["route_leaks"]}
        for member in members:
            wanted = effective(member, host)
            saved = actual.get(identity("route_leaks", member))
            policy = lambda r: {k: v for k, v in r.items() if k != "prefixes"}
            if (
                saved is None
                or policy(wanted) != policy(saved)
                or prefix_map(wanted["prefixes"], af).keys()
                != prefix_map(saved["prefixes"], af).keys()
            ):
                fail(
                    f"{host}: 管理状態と保存済み Config が異なります。対応を再確認してください。",
                    "DESIRED_CONFLICT",
                )
        for r in h["resources"]["l2vnis"]:
            for addr in r.get("svi", {}).get(af + "_addresses", []):
                evidence.append(
                    dict(
                        hostname=host,
                        vrf=r.get("vrf"),
                        subnet=str(ip_interface(addr).network),
                        collected_at=(h.get("source") or {}).get("collected_at"),
                    )
                )
    rules = prefix_map(selected["prefixes"], af)
    if any(prefix_map(r["prefixes"], af).keys() != rules.keys() for r in members):
        fail(
            "共有 list の管理条件が一致していません。管理状態を確認してください。",
            "DESIRED_CONFLICT",
        )
    confirmed = all("intent_prefixes" in r for r in members)
    assignments = {
        r["id"]: deepcopy(r["intent_prefixes"]) if confirmed else [] for r in members
    }
    suggestions = []
    for key, rule in rules.items():
        matches = [
            e for e in evidence if ip_network(e["subnet"]).subnet_of(ip_network(key[0]))
        ]
        owners = [
            r["id"]
            for r in members
            if any(e["vrf"] == r["peer_vrf"]["name"] for e in matches)
        ]
        suggestions.append(
            dict(rule=rule, suggested_relations=owners, evidence=matches)
        )
        if not confirmed and len(owners) == 1:
            assignments[owners[0]].append(deepcopy(rule))
    return dict(
        revision=state["metadata"]["revision"],
        source_hash=observed["source_hash"],
        relation_id=ident,
        af=af,
        prefix_list=_field(selected, "_prefix_list"),
        shared=len(members) > 1,
        confirmed=confirmed,
        assignments=assignments,
        rules=list(rules.values()),
        suggestions=suggestions,
        relations=[
            dict(
                id=r["id"],
                vrf=r["vrf"]["name"],
                peer_vrf=r["peer_vrf"]["name"],
                targets=sorted(r["targets"]["devices"]),
            )
            for r in members
        ],
    )


def overlaps(rows):
    """Reject exact-prefix origin collisions; report containment separately."""
    warnings = []
    for i, left in enumerate(rows):
        for right in rows[i + 1 :]:
            if left["peer_vrf"]["name"] == right["peer_vrf"]["name"]:
                continue
            if (left["vrf"]["name"], left["address_family"]) != (
                right["vrf"]["name"],
                right["address_family"],
            ):
                continue
            # Effective per-device rows have no targets: the caller already scopes them.
            if (
                "targets" in left
                and "targets" in right
                and not set(left["targets"]["devices"])
                & set(right["targets"]["devices"])
            ):
                continue
            for a, alo, ahi in prefix_map(
                left.get("intent_prefixes", left["prefixes"]), left["address_family"]
            ):
                for b, blo, bhi in prefix_map(
                    right.get("intent_prefixes", right["prefixes"]),
                    right["address_family"],
                ):
                    na, nb = ip_network(a), ip_network(b)
                    if not na.overlaps(nb):
                        continue
                    if na == nb and max(alo, blo) <= min(ahi, bhi):
                        fail(
                            f"異なる起源 {left['peer_vrf']['name']}／{right['peer_vrf']['name']} が同じ取込先 {left['vrf']['name']} へ {a} を許可します。",
                            "DESIRED_CONFLICT",
                        )
                    warnings.append(
                        f"{a} と {b} は包含関係です。より具体的な経路の転送先を確認してください。"
                    )
    return sorted(set(warnings))


def prepare(
    state,
    observed,
    *,
    relation_id,
    revision,
    source_hash,
    assignments,
    prefixes_add=(),
    prefixes_remove=(),
    mode="shared",
    confirmed=False,
    accept_overlap=False,
    remove_relation=False,
):
    ctx = context(state, observed, relation_id)
    if revision != ctx["revision"] or source_hash != ctx["source_hash"]:
        fail(
            "管理状態・観測 Config が変更されました。対応関係を再確認してください。",
            "DESIRED_STALE",
        )
    if not confirmed:
        fail("対向別の対応と共有先への影響を確認してください。")
    if mode not in {"shared", "separate"} or set(assignments) != set(
        ctx["assignments"]
    ):
        fail("方式と全共有関係の対応を指定してください。")
    af = ctx["af"]
    members = [
        deepcopy(r) for r in state["spec"]["route_leaks"] if r["id"] in assignments
    ]
    original = prefix_map(ctx["rules"], af)
    seen = set()
    for r in members:
        assigned = prefix_map(assignments[r["id"]], af)
        if (
            not assigned
            or not assigned.keys() <= original.keys()
            or seen & assigned.keys()
        ):
            fail(
                "既存条件を全共有関係へ重複なく割り当ててください。未確定の条件は削除せず確認してください。"
            )
        seen.update(assigned)
        r["intent_prefixes"] = [deepcopy(original[k]) for k in assigned]
    if seen != original.keys():
        fail("未割当の条件があります。所属を確認してください。")
    selected = next(r for r in members if r["id"] == relation_id)
    affected = {r["id"] for r in members}
    if remove_relation:
        if (
            prefixes_add
            or prefix_map(prefixes_remove, af).keys()
            != prefix_map(selected["intent_prefixes"], af).keys()
        ):
            fail("関係の削除は追加なしで全 prefix の削除を確認してください。")
        members = [r for r in members if r["id"] != relation_id]
        mode = "shared"  # Removing an edge must not also replace its policy graph.
    else:
        selected["intent_prefixes"] = update_prefixes(
            selected["intent_prefixes"],
            dict(
                prefixes_add=list(prefixes_add), prefixes_remove=list(prefixes_remove)
            ),
            af,
        )
    checked = members + [
        r
        for r in state["spec"]["route_leaks"]
        if r["id"] not in affected
        and r["policy"]["type"] == "import"
        and ("intent_prefixes" in r or r["policy"].get("match_mode") == "rt_and_prefix")
    ]
    warnings = overlaps(checked)
    if warnings and not accept_overlap:
        fail(
            " / ".join(warnings) + " 包含範囲の影響確認を選択してください。",
            "DESIRED_CONFLICT",
        )
    union = {}
    for r in members:
        union.update(prefix_map(r["intent_prefixes"], af))
    spec = [dict(action="remove", id=relation_id)] if remove_relation else []
    for r in members:
        item = dict(
            action="update",
            id=r["id"],
            intent_prefixes=deepcopy(r["intent_prefixes"]),
            prefixes=deepcopy(list(union.values()))
            if mode == "shared"
            else deepcopy(r["intent_prefixes"]),
        )
        if mode == "separate":
            # New names are deterministic and checked against actual Config by the compiler.
            group = sha256(
                f"{r['vrf']['name']}:{af}:{ctx['prefix_list']}:{revision}".encode()
            ).hexdigest()[:10]
            peer = sha256(r["peer_vrf"]["name"].encode()).hexdigest()[:10]
            root = f"{'IPv4' if af == 'ipv4' else 'IPv6'}_LEAK_{group}"
            item["policy"] = dict(
                import_route_map=root,
                own_rt_list=root + "_OWN",
                source_rt_list=root + "_" + peer + "_RT",
                import_prefix_list=root + "_" + peer + "_PREFIX",
                match_mode="rt_and_prefix",
            )
        spec.append(item)
    patch = dict(
        api_version="alred/v1",
        kind="OverlayDesiredStatePatch",
        metadata=dict(
            project=state["metadata"]["project"],
            fabric=state["metadata"]["fabric"],
            base_revision=revision,
        ),
        spec=dict(route_leaks=spec),
    )
    return dict(patch=patch, warnings=warnings, mode=mode, affected=ctx["relations"])
