"""Reserve additional placements of an owned resource without allocating a VNI.

The existing reservation shape is retained for pool collision checks. The fixed
resource and placement projection is authoritative for desired intent validation.
"""

from copy import deepcopy
from datetime import datetime, timezone
import uuid

from .desired_state import effective, fail
from .resource_allocation import AllocationError, _observation, effective_settings
from .schema import canonical_sha256
from . import allocation_vlan


def intent(candidate):
    if len(candidate["changes"]) != 1:
        fail("追加配置の予約は資源ごとに作成してください。", "DESIRED_UNSUPPORTED")
    change = candidate["changes"][0]
    old, new = change["before"], change["after"]
    if not old or not new or change["kind"] not in {"l2vnis", "l3vnis"}:
        fail("管理済み L2／L3 の追加配置を選択してください。", "DESIRED_UNSUPPORTED")
    existing = set(old["targets"]["devices"])
    added = set(new["targets"]["devices"]) - existing
    if not added or not existing <= set(new["targets"]["devices"]):
        fail("既存配置を残した配置追加だけを予約できます。", "DESIRED_UNSUPPORTED")
    if any(effective(old, h) != effective(new, h) for h in existing):
        fail(
            "既存配置の編集と配置追加は別の候補にしてください。", "DESIRED_UNSUPPORTED"
        )
    placements = {h: effective(new, h) for h in sorted(added)}

    # Preserve the same service, including Gateway and VRF. Device-local VLAN
    # translation and descriptions can differ, but are checked against pools.
    def service(row):
        svi = row.get("svi", {})
        return (
            row.get("vni"),
            row.get("vrf"),
            row.get("l3vni"),
            row.get("mode"),
            tuple(svi.get("ipv4_addresses", [])),
            tuple(svi.get("ipv6_addresses", [])),
        )

    if any(
        service(p) not in {service(effective(old, h)) for h in existing}
        for p in placements.values()
    ):
        fail(
            "追加配置の VNI・VRF・アドレスが既存資源と一致しません。",
            "DESIRED_CONFLICT",
        )
    return dict(
        resource=old["id"],
        kind=change["kind"],
        placements=placements,
        base_revision=candidate["document"]["metadata"]["revision"],
    )


def validate(row, candidate, fabric):
    if row["fabric_id"] != fabric or row.get("desired_extension") != intent(candidate):
        fail("追加配置の予約と候補が一致しません。", "DESIRED_CONFLICT")


def require_complete_pairs(targets, pairs):
    selected = set(targets)
    for key, members in pairs.items():
        pair = set(members)
        if selected & pair and (key.endswith(":unresolved") or len(pair) != 2 or not pair <= selected):
            fail("追加配置には確認済み vPC ペアの両機が必要です。", "DESIRED_INCOMPLETE")


def reserve(store, ident, *, actor, reason, roles, vlan_pool_id=None, guard=None):
    from contextlib import nullcontext
    from .allocation_observation import observe
    from .desired_store import label
    from .desired_work import DesiredWork

    actor, reason = label(actor, "実施者", 200), label(reason, "理由")
    candidate = store.candidate(ident)
    if vlan_pool_id:
        fail("旧 VLAN プール指定は廃止しました。VLAN 割当方針で追加配置を確認してください。", "DESIRED_UNSUPPORTED")
    if candidate["changes"][0]["kind"] == "l2vnis":
        from .vlan_allocation import VlanAllocations
        from .vlan_placement import extension_preview
        api = VlanAllocations(store.project)
        request_id = "desired-" + ident

        def existing(db, state, context):
            previous = state.get("allocation_submissions", {}).get(request_id)
            if previous is None:
                return None, None
            row = api.ledger._row(state, previous["reservation_id"])
            if (
                previous["actor"] != actor
                or row["actor"] != actor
                or previous["plan_ref"] != "early:" + request_id
                or row.get("desired_extension") != intent(candidate)
                or row.get("extension_candidate_hash", candidate["candidate_hash"]) != candidate["candidate_hash"]
            ):
                fail("同じ候補の予約を実施者・入力と照合できません。", "DESIRED_CONFLICT")
            if (
                previous["state"] not in {"pending", "early_reserved"}
                or row["state"] != "reserved"
                or row.get("operation_ref") is not None
                or (previous["state"] == "pending" and row.get("submission_ref") != request_id)
            ):
                fail("予約は解放済み、または別の作業へ引継ぎ済みです。状態を確認してください。", "DESIRED_CONFLICT")
            DesiredWork(store)._fresh(db, context, candidate)
            allocation_vlan.authorize(effective_settings(state, store.fabric), row, roles)
            return previous, row

        def recover():
            with store.project.locked(readonly=True) as project_db:
                context = store._context(project_db)
                with api.ledger.read_snapshot() as (db, state):
                    previous, row = existing(db, state, context)
                    if previous is None:
                        return None
                    if previous["state"] == "early_reserved":
                        with guard() if guard else nullcontext():
                            return deepcopy(row)
                # A prior attempt committed the claim but did not finish.
                # Check ownership and lifecycle again in the write transaction.
                with api.ledger._db(write=True) as (db, state):
                    previous, row = existing(db, state, context)
                    if previous is None:
                        fail("先行予約の受付記録を確認できません。", "DESIRED_CONFLICT")
                    with guard() if guard else nullcontext():
                        return api._finish_early(db, state, request_id, actor, row["reason"])["reservation"]

        previous = recover()
        if previous is not None:
            return previous
        try:
            fixed = extension_preview(api, store.fabric, ident, observe(store.project.root), roles=roles)["candidate"]
            with guard() if guard else nullcontext():
                return api.reserve_early(fixed, observe(store.project.root), request_id=request_id,
                    actor=actor, reason=reason, roles=roles)["reservation"]
        except AllocationError as exc:
            # A concurrent request can commit after our first read but before
            # either allocation preview. Resolve only the matching journal.
            if exc.code in {"ALLOCATION_STATE", "ALLOCATION_STALE"}:
                previous = recover()
                if previous is not None:
                    return previous
            raise
    extension = intent(candidate)
    old = candidate["changes"][0]["before"]
    vlans = {p["vlan"] for p in extension["placements"].values() if p.get("vlan") is not None}
    if vlans:
        from .vlan_allocation import VlanAllocations
        from .vlan_placement import owned_observation
        api = VlanAllocations(store.project)
        owned_observation(store.project.root, store.fabric, old, kind="l3vnis", vacant_hosts=extension["placements"])
        if not vlans <= {effective(old, h).get("vlan") for h in old["targets"]["devices"]}:
            fail("従来型 L3VNI の既存配置にない VLAN です。", "DESIRED_CONFLICT")
    observed = observe(store.project.root)
    obs = _observation(observed)
    targets = sorted(extension["placements"])
    req = dict(fabric_id=store.fabric, targets=targets, vlan_pool_id=vlan_pool_id)
    if not set(targets) <= obs["source_hosts"].get(store.fabric, set()):
        fail("追加配置先すべての Config 観測が必要です。", "DESIRED_INCOMPLETE")
    require_complete_pairs(targets, obs["vpc_groups"].get(store.fabric, {}))
    with store.project.locked(readonly=True) as project_db:
        context = store._context(project_db)
        with store.allocation._db(write=True) as (db, state):
            from .removal_holds import blocks_changes
            if blocks_changes(state, candidate["changes"], store.fabric):
                fail("停止機器の撤去後保護と重複しています。", "DESIRED_CONFLICT")
            store._migrate(db)
            DesiredWork(store)._fresh(db, context, candidate)
            store._other_owners(db, candidate["changes"])
            policy = effective_settings(state, store.fabric)
            if not policy:
                fail(
                    "対象 Fabric の割当プールを設定してください。", "DESIRED_INCOMPLETE"
                )
            # Native L3VNI deployments have no VLAN to allocate or authorize.
            if not set(roles) & {"owner", "administrator", "editor"}:
                raise AllocationError("ALLOCATION_FORBIDDEN", "追加配置を予約する権限がありません。")
            scope = dict(type="fabric", members=[])
            rule = None
            if vlans:
                vlan_context = api._context(project_db, store.fabric)
                current = api._policy(state, vlan_context)
                rule = current["spec"].get("traditional_l3")
                if not rule:
                    fail("Fabric の VLAN 割当方針で従来型 L3VNI 用の範囲と利用ロールを設定してください。", "DESIRED_INCOMPLETE")
                if not set(roles) & set(rule["roles"]):
                    raise AllocationError("ALLOCATION_FORBIDDEN", "従来型 L3VNI 用 VLAN の利用権限がありません。")
                owned_vlans = {h: effective(old, h).get("vlan") for h in old["targets"]["devices"]}
                allocation_vlan.validate_traditional_occupancy(current, owned_vlans, vlans, obs)
                _, claims, _ = api._desired(db, vlan_context)
                if any(c["fabric"] == store.fabric and c["resource"] != old["id"] and c["vlan"] in vlans for c in claims):
                    fail("別の管理資源が VLAN を使用しています。", "DESIRED_CONFLICT")
                foreign = [r for r in state["reservations"] if r.get("desired_extension", {}).get("resource") != old["id"]]
                if any(c["vlan"] in vlans for c in api._claims(dict(state, reservations=foreign), current)):
                    fail("他の割当が VLAN を確保しています。", "DESIRED_CONFLICT")
            exemplar = next(iter(extension["placements"].values()))
            vrf = exemplar.get("vrf", "")
            vrf_id = next(
                (r["id"] for r in policy.get("vrfs", []) if r["name"] == vrf), vrf
            )
            row = dict(
                request=dict(req, vrf_id=vrf_id, count=0, new_l3vni=False),
                fabric_id=store.fabric,
                vrf_id=vrf_id,
                vrf_name=vrf,
                new_l3vni=False,
                l3vni=exemplar["vni"],
                segments=[],
                vlan_pool=None,
                vlan_scope=scope,
                desired_extension=extension,
                source_hash=obs["source_hash"],
            )
            if rule:
                row["traditional_l3"] = deepcopy(rule)
                row["existing_l3_vlans"] = owned_vlans
            allocation_vlan.authorize(policy, row, roles)
            for previous in state["reservations"]:
                if previous["state"] == "released":
                    continue
                if (
                    previous.get("desired_extension") == extension
                    and previous["actor"] == actor
                    and previous["state"] == "reserved"
                ):
                    return deepcopy(previous)
                same_vni = (
                    any(s["l2vni"] == exemplar["vni"] for s in previous["segments"])
                    or previous.get("l3vni") == exemplar["vni"]
                )
                if same_vni:
                    same_resource = (
                        previous.get("desired_extension", {}).get("resource")
                        == extension["resource"]
                    )
                    owned_source = previous["state"] == "used" and set(
                        previous["request"]["targets"]
                    ) <= set(old["targets"]["devices"])
                    if previous["fabric_id"] != store.fabric or not (
                        same_resource or owned_source
                    ):
                        fail(
                            "同じ VNI に別の資源・未確定の予約があります。",
                            "DESIRED_CONFLICT",
                        )
                if previous["fabric_id"] != store.fabric:
                    continue
                overlap = set(previous["request"]["targets"]) & set(targets)
                if overlap and same_vni:
                    fail(
                        "追加配置先に同じ資源の有効な予約があります。",
                        "DESIRED_CONFLICT",
                    )
                if allocation_vlan.intersects(
                    scope, previous.get("vlan_scope", {"type": "fabric"})
                ):
                    if (
                        allocation_vlan.reserved_numbers(row)
                        & allocation_vlan.reserved_numbers(previous)
                        and not same_vni
                    ):
                        fail(
                            "同じ VLAN 範囲に別資源の予約があります。",
                            "DESIRED_CONFLICT",
                        )
            row.update(
                id=uuid.uuid4().hex,
                actor=actor,
                reason=reason,
                state="reserved",
                created_at=datetime.now(timezone.utc).isoformat(),
                operation_ref=None,
                plan_hash=None,
                candidate_hash=canonical_sha256(extension).removeprefix("sha256:"),
            )
            with guard() if guard else nullcontext():
                state["reservations"].append(row)
                store.allocation._commit(
                    db, state, actor, "reservation.extend", reason, row["id"]
                )
            return row
