"""Owned L2 placement policies; desired YAML keeps only concrete device values.

Association and expansion are explicit, version-fenced operations. A Config
import never infers a group policy from equal VLAN numbers.
"""

from copy import deepcopy
from datetime import datetime, timezone

from .desired_state import effective
from .desired_store import DesiredStore
from .resource_allocation import fail, _observation, _text
from .vlan_policy import resolve_units, availability, choose, digest


def units(policy, hosts, observed, selection):
    if not isinstance(selection, dict) or set(selection) - {
        "mode",
        "group_policies",
        "shared_rule",
        "pool",
    }:
        fail("VLAN 割当単位の選択項目を確認してください。")
    bindings = policy["devices"]
    if not set(hosts) <= bindings.keys():
        fail(
            "公開台帳の機器 ID が変わりました。旧保護を保持して確認してください。",
            "ALLOCATION_STALE",
        )
    pairs = observed.get("vpc_groups", {}).get(policy["fabric"], {})
    if any(not set(v) <= bindings.keys() for v in pairs.values()):
        fail("vPC ペアの公開機器 ID を確認してください。", "ALLOCATION_COVERAGE")
    return resolve_units(
        policy,
        targets=[bindings[h] for h in hosts],
        pairs={k: [bindings[h] for h in v] for k, v in pairs.items()},
        **selection,
    )


def resource(service, context, db, ident):
    store = DesiredStore(service.project, context["fabric"])
    current = store._current(db if store._version(db) else None, context)
    row = next((r for r in current["spec"]["l2vnis"] if r["id"] == ident), None)
    if row is None:
        fail("採用済み L2 セグメントを選択してください。", "ALLOCATION_STATE")
    if any(
        context["devices"].get(h) != v["device_id"]
        for h, v in row["targets"]["devices"].items()
    ):
        fail(
            "機器 ID の変更があります。旧保護を残して機器交換を確認してください。",
            "ALLOCATION_STALE",
        )
    return current, row


def owned_observation(root, fabric, row, *, kind="l2vnis", vacant_hosts=()):
    from .desired_observation import observe, differences

    evidence = observe(root, fabric, include_vrf_names=True) if vacant_hosts else observe(root, fabric)
    for host in row["targets"]["devices"]:
        data = evidence["hosts"].get(host, {})
        actual = next(
            (
                r
                for r in data.get("resources", {}).get(kind, [])
                if r["vni"] == row["vni"]
            ),
            None,
        )
        if (
            data.get("status") != "OBSERVED"
            or actual is None
            or any(
                i.get("kind") == kind and i.get("key") == (row["vni"] if kind == "l2vnis" else row["vrf"])
                for i in data.get("issues", [])
            )
            or differences(effective(row, host), actual)
        ):
            fail(
                "既存配置の希望状態と Config が一致しません。構成照合後に割当方針を関連付けてください。",
                "ALLOCATION_CONFLICT",
            )
    for host in vacant_hosts:
        data = evidence["hosts"].get(host, {})
        if (data.get("status") != "OBSERVED" or row["vni"] in data["occupied_vnis"]
                or row["vrf"] in data["occupied_vrfs"]):
            fail("追加配置先の VRF／VNI が未確認または使用中です。", "ALLOCATION_CONFLICT")
    return evidence["source_hash"]


def resolve_owned(
    service,
    state,
    policy,
    row,
    observed,
    selection,
    desired,
    *,
    roles=None,
    targets=None,
    previous=None,
):
    """Exclude only proven ownership, never all observations of a reused VNI."""
    _observation(observed)
    bindings = policy["devices"]
    old = {bindings[h]: effective(row, h)["vlan"] for h in row["targets"]["devices"]}
    all_hosts = sorted(set(row["targets"]["devices"]) | set(targets or []))
    resolved = units(policy, all_hosts, observed, selection)
    actual = {
        bindings[h]: set(v)
        for h, v in observed["host_vlans"].get(policy["fabric"], {}).items()
        if h in bindings
    }
    for device, number in old.items():
        if device not in actual:
            fail("既存配置の観測が不足しています。", "ALLOCATION_COVERAGE")
        actual[device].discard(number)
    retained = [
        c
        for c in desired
        if not (c.get("resource") == row["id"] and c["fabric"] == policy["fabric"])
    ]
    filtered = deepcopy(state)
    filtered.setdefault("vlan_intents", {}).pop(row["id"], None)
    for reservation in filtered["reservations"]:
        if (
            reservation["state"] == "released"
            or reservation["fabric_id"] != policy["fabric"]
        ):
            continue
        same_resource = (
            reservation.get("desired_extension", {}).get("resource") == row["id"]
        )
        same_vni = any(s["l2vni"] == row["vni"] for s in reservation["segments"])
        if same_resource or same_vni:
            if reservation["state"] != "used" or not set(
                reservation["request"]["targets"]
            ) <= set(row["targets"]["devices"]):
                fail("同じ資源に未完了の予約・作業があります。", "ALLOCATION_STATE")
            # A reservation may contain several resources; do not drop its siblings.
            reservation["vlan_claims"] = [
                c
                for c in reservation.get("vlan_claims", [])
                if reservation["segments"][c.get("segment", 0)]["l2vni"] != row["vni"]
            ]
            if "vlan_policy" not in reservation:
                fail(
                    "旧予約の保護範囲は自動移行できません。旧予約を確認してください。",
                    "ALLOCATION_STATE",
                )
    rows = availability(
        policy,
        resolved,
        observed=actual,
        claims=service._claims(filtered, policy),
        desired=retained,
        roles=roles,
        complete=True,
    )
    saved = {c["id"]: c for c in (previous or {}).get("claims", [])}
    fixed = {}
    for stat in rows:
        unit = stat["unit"]
        values = {old[h] for h in unit["targets"] if h in old}
        if unit["id"] in saved:
            values.add(saved[unit["id"]]["vlan"])
        if len(values) > 1:
            fail(
                "統一単位内の既存 VLAN が異なります。ペア単位か明示移行を選択してください。",
                "ALLOCATION_CONFLICT",
            )
        number = (
            next(iter(values)) if values else next(iter(stat["free_numbers"]), None)
        )
        if number is None:
            fail("追加配置先に空き VLAN がありません。", "ALLOCATION_EXHAUSTED")
        fixed.update({h: number for h in unit["targets"]})
    picked = choose(rows, fixed=fixed)
    claims = [dict(c, fabric=policy["fabric"]) for c in picked]
    reverse = {v: k for k, v in bindings.items()}
    assignments = {reverse[h]: c["vlan"] for c in claims for h in c["targets"]}
    return claims, assignments, rows


def associate(
    service,
    fabric,
    ident,
    observed,
    *,
    selection,
    actor,
    reason,
    expected_revision=None,
    confirm_hash=None,
    roles=None,
):
    """Preview first; commit precisely the reviewed claim/identity set."""
    reason = _text(reason, "理由", 1000)
    with service.project.locked(readonly=True) as pdb:
        context = service._context(pdb, fabric)
        with service.ledger.read_snapshot() as (db, state):
            policy = service._policy(state, context)
            current, row = resource(service, context, db, ident)
            versions, desired, _ = service._desired(db, context)
            state = deepcopy(state)
        source_hash = owned_observation(service.project.root, fabric, row)
        previous = state.get("vlan_intents", {}).get(ident)
        if previous and previous["selection"] != selection:
            fail(
                "関連付け済みの割当方式は変更計画で移行してください。",
                "ALLOCATION_STATE",
            )
        claims, assignments, statistics = resolve_owned(
            service,
            state,
            policy,
            row,
            observed,
            selection,
            desired,
            roles=roles,
            previous=previous,
        )
        value = dict(
            resource=ident,
            fabric=fabric,
            vni=row["vni"],
            selection=deepcopy(selection),
            policy_hash=policy["hash"],
            claims=claims,
            assignments=assignments,
            desired_revision=versions,
            source_hash=source_hash,
            observation_hash=observed["source_hash"],
        )
        preview = dict(revision=state["revision"], intent=value, statistics=statistics)
        preview["confirmation_hash"] = digest(preview)
        if confirm_hash is None:
            return preview
        if (
            confirm_hash != preview["confirmation_hash"]
            or expected_revision != state["revision"]
        ):
            fail(
                "方針関連付けの根拠が変わりました。再確認してください。",
                "ALLOCATION_STALE",
            )
        with service.ledger._db(write=True) as (db, latest):
            service.ledger._expect(latest, expected_revision)
            if service._desired_versions(db, fabric) != versions:
                fail("希望状態が変わりました。再確認してください。", "ALLOCATION_STALE")
            latest.setdefault("vlan_intents", {})[ident] = dict(
                value,
                actor=actor,
                reason=reason,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            latest["schema_version"] = max(4, latest["schema_version"])
            service.commit(db, latest, actor, "vlan-policy.associate", reason, fabric)
            return dict(preview, revision=latest["revision"], saved=True)


def extension_preview(service, fabric, candidate_id, observed, *, roles=None):
    from .desired_extension import intent, require_complete_pairs

    store = DesiredStore(service.project, fabric)
    candidate = store.candidate(candidate_id)
    extension = intent(candidate)
    if extension["kind"] != "l2vnis":
        fail("この方針は L2 セグメント専用です。")
    with service.project.locked(readonly=True) as pdb:
        context = service._context(pdb, fabric)
        with service.ledger.read_snapshot() as (db, state):
            policy = service._policy(state, context)
            current, row = resource(service, context, db, extension["resource"])
            if current["metadata"]["revision"] != extension["base_revision"]:
                fail("希望 revision が変わりました。", "ALLOCATION_STALE")
            from .removal_holds import blocks_changes
            if blocks_changes(state, candidate["changes"], fabric):
                fail("停止機器の撤去後保護と重複しています。", "ALLOCATION_CONFLICT")
            association = state.get("vlan_intents", {}).get(row["id"])
            if not association or association["policy_hash"] != policy["hash"]:
                fail(
                    "既存 L2 セグメントに割当方針を関連付けてください。",
                    "ALLOCATION_STATE",
                )
            versions, desired, _ = service._desired(db, context)
            state = deepcopy(state)
        owned_observation(service.project.root, fabric, row)
        added = sorted(extension["placements"])
        require_complete_pairs(added, observed.get("vpc_groups", {}).get(fabric, {}))
        from .desired_observation import observe

        evidence = observe(service.project.root, fabric)
        for host in added:
            data = evidence["hosts"].get(host, {})
            if data.get("status") != "OBSERVED":
                fail("追加配置先の Config を確認できません。", "ALLOCATION_COVERAGE")
            if any(
                r["vni"] == row["vni"]
                for r in data.get("resources", {}).get("l2vnis", [])
            ):
                fail(
                    "追加配置先に同じ VNI が存在します。構成を照合してください。",
                    "ALLOCATION_CONFLICT",
                )
        claims, assignments, statistics = resolve_owned(
            service,
            state,
            policy,
            row,
            observed,
            association["selection"],
            desired,
            roles=roles,
            targets=added,
            previous=association,
        )
        actual = {h: p["vlan"] for h, p in extension["placements"].items()}
        if actual != {h: assignments[h] for h in added}:
            fail(
                "追加先の VLAN が継続方針と一致しません。既存番号を保持した候補を確認してください。",
                "ALLOCATION_CONFLICT",
            )
        # Only newly protected device/number pairs belong to this submission.
        protected = {
            (h, c["vlan"]) for c in association["claims"] for h in c["members"]
        }
        delta = [
            dict(
                c,
                members=[h for h in c["members"] if (h, c["vlan"]) not in protected],
                segment=0,
            )
            for c in claims
        ]
        delta = [c for c in delta if c["members"]]
        exemplar = extension["placements"][added[0]]
        segment = dict(l2vni=row["vni"], vlan_assignments=actual)
        import ipaddress

        for af in (4, 6):
            addresses = exemplar.get("svi", {}).get(f"ipv{af}_addresses", [])
            segment[f"ipv{af}"] = (
                dict(
                    gateway=addresses[0],
                    subnet=str(ipaddress.ip_interface(addresses[0]).network),
                )
                if addresses
                else None
            )
        value = dict(
            revision=state["revision"],
            fabric_id=fabric,
            vrf_id=exemplar.get("vrf", ""),
            vrf_name=exemplar.get("vrf", ""),
            new_l3vni=False,
            l3vni=exemplar.get("l3vni"),
            request=dict(fabric_id=fabric, targets=added, count=1, new_l3vni=False),
            segments=[segment],
            vlan_policy=policy,
            vlan_claims=delta,
            vlan_resolved_claims=claims,
            vlan_targets=sorted(assignments),
            vlan_scope=dict(type="device_group", members=added),
            source_hash=observed["source_hash"],
            desired_revision=versions,
            selection=association["selection"],
            desired_extension=extension,
            extension_candidate=candidate_id,
            extension_candidate_hash=candidate["candidate_hash"],
        )
        value["candidate_hash"] = digest(value)
        return dict(
            candidate=value, statistics=[statistics], reservation_state="unreserved"
        )
