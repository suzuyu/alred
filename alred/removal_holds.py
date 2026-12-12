"""Resource claims retained for offline devices after a verified removal."""

import ipaddress
from itertools import chain

from .allocation_vlan import reserved_numbers
from .resource_allocation import _members, fail
from .schema import canonical_sha256


def reserved_vnis(row):
    numbers = {segment["l2vni"] for segment in row["segments"]}
    if row.get("new_l3vni") or row.get("desired_extension", {}).get("kind") == "l3vnis":
        numbers.add(row["l3vni"])
    return numbers


def footprint(state, row):
    networks = {s[key]["subnet"] for s in row["segments"] for key in ("ipv4", "ipv6") if s.get(key)}
    # Additional placements can carry a gateway even when no new subnet was allocated.
    for placement in row.get("desired_extension", {}).get("placements", {}).values():
        for af in (4, 6):
            for address in (placement.get("svi") or {}).get(f"ipv{af}_addresses", []):
                networks.add(str(ipaddress.ip_interface(address).network))
    scope = []
    if networks:
        if not row.get("vrf_id") or not row.get("vrf_name"):
            fail("撤去したアドレスの所属 VRF を確認できません。", "ALLOCATION_COVERAGE")
        scope = sorted([f, v["id"], v["name"]] for f, v in _members(
            state, row["fabric_id"], dict(id=row["vrf_id"], name=row["vrf_name"])
        ))
    return dict(vnis=sorted(reserved_vnis(row)), vlans=sorted(reserved_numbers(row)),
                subnets=sorted(networks), address_scope=scope)


def active(state):
    return (hold for hold in state.get("removal_holds", {}).values() if hold["pending_devices"])


def protects_vrf(state, hold, fabric, vrf):
    """Protect every frozen identity and new members joined to a protected VRF."""
    scope = hold["resources"]["address_scope"]
    if not scope:
        return False
    members = _members(state, fabric, vrf)
    return any(fid == fixed and (local["id"] == ident or local["name"] == name)
               for fid, local in members for fixed, ident, name in scope)


def blocks_item(state, hold, fabric, device, item):
    resources = hold["resources"]
    if item.get("vni") in resources["vnis"] or item.get("l3vni") in resources["vnis"]:
        return True
    if item.get("vlan") in resources["vlans"] and (not device or device in hold["pending_devices"]):
        return True
    svi = item.get("svi") or {}
    addresses = [ipaddress.ip_interface(a).network for af in (4, 6) for a in svi.get(f"ipv{af}_addresses", [])]
    protected = [ipaddress.ip_network(prefix) for prefix in resources["subnets"]]
    if not any(net.version == other.version and net.overlaps(other) for net in addresses for other in protected):
        return False
    name = item.get("vrf")
    if not name or not fabric:
        return True
    local = next((v for v in state["settings"].get(fabric, {}).get("vrfs", []) if v["name"] == name),
                 dict(name=name, id=name))
    return protects_vrf(state, hold, fabric, local)


def blocks_changes(state, changes, fabric):
    from .desired_state import effective
    holds = list(active(state))
    if not holds:
        return False
    return any(blocks_item(state, hold, fabric, placement["device_id"], effective(resource, host))
               for change in changes if change["kind"] in {"l2vnis", "l3vnis"} and (resource := change["after"])
               for host, placement in resource["targets"]["devices"].items() for hold in holds)


def check_ledger(state):
    """Reject lost or mutated claims on read, including a one-sided transfer."""
    holds = state.get("removal_holds", {})
    if not isinstance(holds, dict) or ("removal_holds" in state and state["schema_version"] != 6):
        raise ValueError("invalid protection version")
    rows = {r["id"]: r for r in state["reservations"] if "removal_protection" in r}
    if set(holds) != set(rows) or (not holds and state["schema_version"] == 6):
        raise ValueError("incomplete removal protection")
    for ident, hold in holds.items():
        row = rows[ident]
        if (row["state"] != "released" or row["removal_protection"] != canonical_sha256(hold)
                or hold["reservation"] != ident or hold["project"] != state["project_id"]
                or hold["fabric"] != row["fabric_id"] or hold["created_at"] != row["released_at"]
                or hold["work"] != canonical_sha256(row["removal_evidence"])
                or not 0 < hold["revision"] <= state["revision"] or not hold["devices"]
                or set(hold["pending_devices"]) | set(hold["reconciled"]) != set(hold["devices"])
                or set(hold["pending_devices"]) & set(hold["reconciled"])
                or sorted(set(hold["pending_devices"])) != hold["pending_devices"]
                or sorted(reserved_vnis(row)) != hold["resources"]["vnis"]
                or sorted(reserved_numbers(row)) != hold["resources"]["vlans"]):
            raise ValueError("invalid removal protection")


def ensure_no_conflicts(db, state, *, proposed=()):
    """Check new reservations and policy edits against the claims in the same transaction."""
    from .allocation_vlan import claims_for_device
    from .desired_state import effective
    from .desired_store import DesiredStore

    for hold in chain(active(state), proposed):
        resources = hold["resources"]
        for row in state["reservations"]:
            if row["state"] == "released":
                continue
            owned_vnis = reserved_vnis(row)
            if row.get("l3vni") in resources["vnis"] and row["l3vni"] not in owned_vnis:
                fail("この L3VNI を参照する割当が残っています。先に対象セグメントの割当を確認してください。", "ALLOCATION_CONFLICT")
            if set(resources["vnis"]) & owned_vnis:
                fail("停止機器の撤去後保護と VNI が重複しています。", "ALLOCATION_CONFLICT")
            for ident in hold["pending_devices"]:
                stopped = hold["devices"][ident]
                for fabric in stopped["fabrics"]:
                    if set(resources["vlans"]) & claims_for_device(row, fabric, stopped["host"], ident):
                        fail("停止機器の撤去後保護と VLAN が重複しています。", "ALLOCATION_CONFLICT")
            if resources["subnets"] and protects_vrf(
                state, hold, row["fabric_id"], dict(id=row["vrf_id"], name=row["vrf_name"])
            ):
                other = footprint(state, row)
                if any(ipaddress.ip_network(a).overlaps(ipaddress.ip_network(b))
                       for a in other["subnets"] for b in resources["subnets"]):
                    fail("停止機器の撤去後保護とアドレス範囲が重複しています。", "ALLOCATION_CONFLICT")
        for intent in state.get("vlan_intents", {}).values():
            if (intent["claims"] or intent["assignments"]) and intent["vni"] in resources["vnis"]:
                fail("停止機器の撤去後保護と希望配置の割当が重複しています。", "ALLOCATION_CONFLICT")
            for claim in intent["claims"]:
                if claim["vlan"] in resources["vlans"] and any(
                    device in claim["members"] or claim["mode"] == "fabric" and intent["fabric"] in hold["devices"][device]["fabrics"]
                    for device in hold["pending_devices"]
                ):
                    fail("停止機器の撤去後保護と希望配置の VLAN 範囲が重複しています。", "ALLOCATION_CONFLICT")
        for fabric, doc in DesiredStore.current_fabrics(db, state["project_id"], hold["fabric"]):
            if any(blocks_item(state, hold, fabric, placement["device_id"], effective(row, host))
                   for kind in ("l2vnis", "l3vnis") for row in doc["spec"][kind]
                   for host, placement in row["targets"]["devices"].items()):
                fail("停止機器の撤去後保護と採用済みの希望配置が重複しています。", "ALLOCATION_CONFLICT")


def protection_scope(state, row, context, sources):
    records = {e["device_id"]: dict(e, fabrics=context["host_fabrics"][e["host"]]) for e in sources}
    if not records or any(not entry["fabrics"] for entry in records.values()):
        fail("停止機器の公開範囲を確認できません。", "ALLOCATION_COVERAGE")
    return dict(fabric=row["fabric_id"], resources=footprint(state, row), devices=records, pending_devices=sorted(records))


def install(state, row, evidence, context, sources, actor, reason, request_id, authority, windows, confirmation_hash):
    """Caller holds exclusive Project and allocation locks and verified every removal."""
    scope = protection_scope(state, row, context, sources)
    fixed = {w["id"]: canonical_sha256(w) for w in windows}
    for source in scope["devices"].values():
        source["registration_hash"] = fixed[source["outage_id"]]
    hold = dict(authority=authority, confirmation_hash=confirmation_hash, project=state["project_id"], reservation=row["id"], **scope,
                revision=state["revision"] + 1, inventory=context["inventory"], created_at=row["released_at"],
                work=canonical_sha256(evidence), reconciled={},
                actor=actor, reason=reason, request_id=request_id)
    state["schema_version"] = 6
    state.setdefault("removal_holds", {})[row["id"]] = hold
    row["removal_protection"] = canonical_sha256(hold)


def reconcile(allocation, ident, revision, devices, *, actor, reason, request_id, is_admin, authority, windows, guard):
    """Clear only the selected stable IDs after their registered outage and a new Config."""
    from datetime import datetime, timezone
    from .allocation_observation import observe
    from .desired_release import locked_observation
    from .desired_store import DesiredStore, label
    from .removal_coverage import _instant
    from .resource_allocation import _observation

    if not is_admin or not guard:
        fail("保護解除には管理権限と停止記録の再確認が必要です。", "ALLOCATION_FORBIDDEN")
    actor, reason = label(actor, "実施者", 200), label(reason, "保護解除理由")
    request_id = label(request_id, "要求 ID", 128)
    if not devices or len(set(devices)) != len(devices):
        fail("確認する停止機器 ID を指定してください。")
    ids = sorted(devices)
    with allocation.read_snapshot() as (_, state):
        row = allocation._row(state, ident)
        previous = state.get("removal_holds", {}).get(ident)
        if not previous or previous["authority"] != authority or not set(ids) <= previous["devices"].keys():
            fail("返却時に固定した停止台帳と対象機器を確認してください。", "ALLOCATION_COVERAGE")
        receipts = [r for r in previous["reconciled"].values() if r["request_id"] == request_id]
        if receipts:
            if len(receipts) != len(ids) or any(
                (r["actor"], r["reason"], r["devices"], r["revision"]) != (actor, reason, ids, revision + 1)
                for r in receipts
            ):
                fail("別の保護解除要求が記録されています。", "ALLOCATION_STALE")
            with guard():
                return dict(revision=state["revision"], reservation=row)
    store = DesiredStore(allocation.project, row["fabric_id"])
    observed = observe(store.project.root)
    obs = _observation(observed)
    sources = {s["hostname"]: s for s in observed["sources"]}
    with locked_observation(store, observed, exclusive=True) as context, allocation._db(write=True) as (db, state):
        allocation._expect(state, revision)
        hold = state["removal_holds"][ident]
        row = allocation._row(state, ident)
        if hold["authority"] != authority or not set(ids) <= set(hold["pending_devices"]):
            fail("保護対象が更新されています。再確認してください。", "ALLOCATION_STALE")
        if set(hold["resources"]["vnis"]) & obs["used_vnis"]:
            fail("保護 VNI が保存済み Config に残っています。", "ALLOCATION_CONFLICT")
        for fid, vrfs in obs["used_subnets"].items():
            for name, networks in vrfs.items():
                local = next((v for v in state["settings"].get(fid, {}).get("vrfs", []) if v["name"] == name),
                             dict(name=name, id=name))
                if protects_vrf(state, hold, fid, local) and any(
                    net.overlaps(ipaddress.ip_network(p)) for p in hold["resources"]["subnets"] for net in networks
                ):
                    fail("同じアドレス空間に保護サブネットが残っています。", "ALLOCATION_CONFLICT")
        ensure_no_conflicts(db, state)
        hosts = {d: h for h, d in context["project_devices"].items()}
        now = datetime.now(timezone.utc)
        for device in ids:
            prior = hold["devices"][device]
            host = hosts.get(device)
            registered = [w for w in windows if w["id"] == prior["outage_id"]]
            if host not in sources or len(registered) != 1:
                fail("元の停止登録と同じ機器の復帰を確認できません。", "ALLOCATION_COVERAGE")
            window = registered[0]
            original = {k: v for k, v in window.items() if k not in {"ended_at", "ended_by", "end_reason"}}
            ends = [_instant(window[k]) for k in ("end", "ended_at") if window.get(k)]
            if (canonical_sha256(original) != prior["registration_hash"] or not ends
                    or any(w["id"] != window["id"] and w["device_id"] == device
                           and _instant(window["start"]) <= _instant(w["start"]) <= now for w in windows)):
                fail("登録時と同じ停止期間の終了を確認できません。", "ALLOCATION_COVERAGE")
            source = sources[host]
            if (not max(min(ends), _instant(hold["created_at"])) < _instant(source["collected_at"]) <= now
                    or source["record_id"] == prior["record_id"]):
                fail("停止終了後の新しい Config を収集してください。", "ALLOCATION_COVERAGE")
            if any(set(numbers[host]) & set(hold["resources"]["vlans"])
                   for numbers in obs["host_vlans"].values() if host in numbers):
                fail("復帰機器の Config に保護 VLAN が残っています。", "ALLOCATION_CONFLICT")
            if not any(host in numbers for numbers in obs["host_vlans"].values()):
                fail("復帰機器の VLAN 観測がありません。", "ALLOCATION_COVERAGE")
            hold["reconciled"][device] = dict(actor=actor, reason=reason, request_id=request_id, devices=ids,
                                              revision=revision + 1, at=now.isoformat(), source=source,
                                              end_hash=canonical_sha256(window))
        hold["pending_devices"] = sorted(set(hold["pending_devices"]) - set(ids))
        row["removal_protection"] = canonical_sha256(hold)
        with guard():
            allocation._commit(db, state, actor, "reservation.reconcile_protection", reason, ident)
            db.commit()
        return dict(revision=state["revision"], reservation=row)
