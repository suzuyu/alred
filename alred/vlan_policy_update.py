"""Explicit policy/member expansion: preview all claims, then atomic CAS.

Published inventory is the input. Until this reconciliation commits the previous
policy stays stale, so no new reservation can use partially expanded groups.
Shrink/replacement retains old protection and requires a separate removal flow.
"""

from copy import deepcopy

from .resource_allocation import fail, _observation, _text
from .vlan_policy import compile_policy, digest, availability, choose
from .vlan_placement import units


def update(
    service,
    document,
    observed,
    *,
    actor,
    reason,
    roles=None,
    expected_revision=None,
    confirm_hash=None,
):
    reason = _text(reason, "変更理由", 1000)
    _observation(observed)
    fabric = document.get("metadata", {}).get("fabric")
    with service.project.locked(readonly=True) as pdb:
        context = service._context(pdb, fabric)
        proposed = compile_policy(document, **context)
        with service.ledger.read_snapshot() as (db, state):
            old = state.get("vlan_policies", {}).get(fabric)
            if document["metadata"]["revision"] != (old["revision"] if old else 0):
                fail("現在の割当方針 revision を指定してください。", "ALLOCATION_STALE")
            versions, desired, _ = service._desired(db, context)
            state = deepcopy(state)
        if any(
            r["fabric_id"] == fabric and r["state"] != "released" and r.get("traditional_l3")
            and r["traditional_l3"] != proposed["spec"].get("traditional_l3")
            for r in state["reservations"]
        ):
            fail("従来型 L3VNI の有効な割当が参照する利用範囲・権限は変更できません。", "ALLOCATION_CONFLICT")
        if old and any(
            context["devices"].get(h) != ident for h, ident in old["devices"].items()
        ):
            fail(
                "機器削除・交換は旧 ID の保護を維持して確認してください。自動引継ぎしません。",
                "ALLOCATION_CONFLICT",
            )
        if any(
            r["fabric_id"] == fabric
            and r.get("vlan_policy")
            and r["state"] not in {"released", "used"}
            for r in state["reservations"]
        ):
            fail(
                "未完了の予約・計画・作業があります。方針の関連更新前に確認してください。",
                "ALLOCATION_STATE",
            )
        if old is None and (
            any(
                r["fabric_id"] == fabric
                and r.get("vlan_policy")
                and r["state"] != "released"
                for r in state["reservations"]
            )
            or any(
                i["fabric"] == fabric for i in state.get("vlan_intents", {}).values()
            )
        ):
            fail(
                "方針がない状態で新方式の関連データが存在します。管理状態を確認してください。",
                "ALLOCATION_STATE",
            )
        # Legacy allocations keep their original scope, IDs, state and bindings.
        # Validate protection against the published inventory before publishing.
        retained = []
        reverse = {v: k for k, v in context["devices"].items()}
        for row in state["reservations"]:
            if (
                row["fabric_id"] != fabric
                or row["state"] == "released"
                or row.get("vlan_policy")
            ):
                continue
            claims = service._claims({"reservations": [row]}, proposed)
            retained.append(
                dict(
                    id=row["id"],
                    state=row["state"],
                    vlans=sorted({c["vlan"] for c in claims}),
                    devices=sorted({reverse[h] for c in claims for h in c["members"]}),
                    claims=claims,
                )
            )
        proposed["revision"] += 1
        proposed["hash"] = digest({k: v for k, v in proposed.items() if k != "hash"})
        next_state = deepcopy(state)
        next_state.setdefault("vlan_policies", {})[fabric] = proposed
        changes = []
        covered = {}
        for r in state["reservations"]:
            if (
                r["fabric_id"] != fabric
                or r["state"] != "used"
                or not r.get("vlan_policy")
            ):
                continue
            ids = [
                key
                for key, i in state.get("vlan_intents", {}).items()
                if i["fabric"] == fabric
                and any(s["l2vni"] == i["vni"] for s in r["segments"])
            ]
            if ids and all(
                any(
                    i["vni"] == s["l2vni"]
                    for key, i in state["vlan_intents"].items()
                    if key in ids
                )
                for s in r["segments"]
            ):
                covered[r["id"]] = ids
        claim_state = deepcopy(state)
        claim_state["reservations"] = [
            r for r in state["reservations"] if r["id"] not in covered
        ]
        all_claims = service._claims(claim_state, old or proposed)
        obs = {
            context["devices"][h]: set(ns)
            for h, ns in observed["host_vlans"].get(fabric, {}).items()
            if h in context["devices"]
        }
        reverse = {v: k for k, v in context["devices"].items()}
        subjects = [
            ("intent", key, row)
            for key, row in state.get("vlan_intents", {}).items()
            if row["fabric"] == fabric and row.get("claims")
        ]
        subjects += [
            ("reservation", r["id"], r)
            for r in state["reservations"]
            if r["fabric_id"] == fabric
            and r["state"] == "used"
            and r["id"] not in covered
            and r.get("vlan_policy")
        ]
        for kind, key, row in subjects:
            claims = row.get("claims", row.get("vlan_claims", []))
            hosts = (
                list(row["assignments"])
                if kind == "intent"
                else row["request"]["targets"]
            )
            resolved = units(
                proposed,
                hosts,
                observed,
                {
                    k: v
                    for k, v in row["selection"].items()
                    if k not in {"fixed", "vnis"}
                },
            )
            replacement = []
            for segment in sorted({c.get("segment", 0) for c in claims}):
                prior = [c for c in claims if c.get("segment", 0) == segment]
                # Protection also covers undeployed members. Their observed
                # VLANs are not owned by this resource and must stay occupied.
                deployed = {context["devices"][h] for h in hosts}
                owned = {
                    (h, c["vlan"]) for c in prior for h in c["members"] if h in deployed
                }
                local = {h: set(ns) for h, ns in obs.items()}
                for h, n in owned:
                    if h in local:
                        local[h].discard(n)
                others = [c for c in all_claims if c not in prior]
                wanted = [
                    c
                    for c in desired
                    if not (kind == "intent" and c.get("resource") == key)
                ]
                # Used reservations' concrete desired values are their own occupancy.
                if kind == "reservation":
                    wanted = [
                        c
                        for c in wanted
                        if not all((h, c["vlan"]) in owned for h in c["members"])
                    ]
                stats = availability(
                    proposed,
                    resolved,
                    observed=local,
                    claims=others,
                    desired=wanted,
                    roles=roles,
                    complete=True,
                )
                fixed = {}
                for stat in stats:
                    unit = stat["unit"]
                    before = next((c for c in prior if c["id"] == unit["id"]), None)
                    if before is None or not set(before["members"]) <= set(
                        unit["members"]
                    ):
                        fail(
                            "統一単位の変更・縮小は明示的な移行が必要です。旧保護を保持します。",
                            "ALLOCATION_CONFLICT",
                        )
                    fixed.update({h: before["vlan"] for h in unit["targets"]})
                picked = choose(stats, fixed=fixed)
                if {c["id"] for c in prior} != {c["id"] for c in picked}:
                    fail("既存割当単位を削除できません。", "ALLOCATION_CONFLICT")
                replacement.extend(
                    dict(
                        c,
                        fabric=fabric,
                        **({"segment": segment} if kind == "reservation" else {}),
                    )
                    for c in picked
                )
            changes.append(
                dict(
                    kind=kind,
                    id=key,
                    before=claims,
                    after=replacement,
                    added_devices=sorted(
                        {reverse[h] for c in replacement for h in c["members"]}
                        - {reverse[h] for c in claims for h in c["members"]}
                    ),
                )
            )
            if kind == "intent":
                target = next_state["vlan_intents"][key]
                target.update(claims=replacement, policy_hash=proposed["hash"])
            else:
                target = next(r for r in next_state["reservations"] if r["id"] == key)
                target.update(vlan_claims=replacement, vlan_policy=deepcopy(proposed))
        for r in next_state["reservations"]:
            if r["id"] in covered:
                r["vlan_policy"] = deepcopy(proposed)
                r["vlan_resolved_claims"] = [
                    c
                    for key in covered[r["id"]]
                    for c in next_state["vlan_intents"][key]["claims"]
                ]
                # Keep ownership of the original delta; full protection belongs
                # to the continuing resource policy, not a historical request.
        result = dict(
            revision=state["revision"],
            policy=proposed,
            changes=changes,
            retained_reservations=retained,
            initial=old is None,
            desired_revision=versions,
            source_hash=observed["source_hash"],
        )
        result["confirmation_hash"] = digest(result)
        if confirm_hash is None:
            return result
        if (
            confirm_hash != result["confirmation_hash"]
            or expected_revision != state["revision"]
        ):
            fail(
                "方針変更の影響が変わりました。再確認してください。", "ALLOCATION_STALE"
            )
        with service.ledger._db(write=True) as (db, current):
            service.ledger._expect(current, expected_revision)
            if service._desired_versions(db, fabric) != versions:
                fail("希望状態が変更されました。", "ALLOCATION_STALE")
            current.update(
                {k: next_state[k] for k in ("vlan_policies", "reservations")}
            )
            if "vlan_intents" in next_state:
                current["vlan_intents"] = next_state["vlan_intents"]
            current["schema_version"] = max(current.get("schema_version", 1), 4)
            service.commit(db, current, actor, "vlan-policy.update", reason, fabric)
            return dict(result, revision=current["revision"], saved=True)
