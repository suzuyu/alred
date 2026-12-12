"""Explicit compensation of one newly created and verifiably rolled-back L2 or L3 resource."""

from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
import ipaddress
import re
from pathlib import Path

from .allocation_observation import observe
from .allocation_overlay import _touches, validate_intent
from .approval import ApprovalError, validate_approval
from .desired_allocation import allocation_document, reservation_id
from .desired_release import locked_observation, require_vacant
from .desired_result import _document, _timestamp, verify
from .desired_state import DesiredError, effective, validate
from .desired_store import DesiredStore, encoded, label
from .desired_work import DesiredWork
from .health.commands import normalize_command
from .health.route_leak_sources import _read_source
from .health.snapshot import SnapshotBuildError
from .operation import OperationError, OperationLock, open_operation_workspace
from .qualification import QualificationError, _running_config_diff_is_clean
from .resource_allocation import AllocationError, _observation, fail
from .schema import (
    DocumentValidationError,
    canonical_sha256,
    source_sha256,
    validate_document,
)


def _startup_diff(snapshot, path, host):
    source = snapshot["hosts"][host]["sources"].get("running_config_diff", {})
    if source.get("parse_status") != "parsed":
        fail(f"{host} の Running／Startup 比較原本が必要です。", "ALLOCATION_COVERAGE")
    commands = {
        "show running-config diff",
        "show running-config diff unified",
        "show running-config diffs",
    }

    def command_scope(command):
        normalized = normalize_command(command)
        return normalized if normalized in commands else None

    output, _ = _read_source(source, path, host, command_scope)
    clean = _running_config_diff_is_clean(output)
    if not clean and (
        snapshot["hosts"][host].get("common", {}).get("running_config_diff", {}).get("different") is not True
        or not re.search(r"(?m)^--- .+\n\+\+\+ .+\n@@ -", output.replace("\r\n", "\n"))
    ):
        fail(f"{host} の Running／Startup の unified diff を確認できません。", "ALLOCATION_COVERAGE")
    return clean, source["sha256"]


def _startup_proof(snapshot, path, host):
    clean, digest = _startup_diff(snapshot, path, host)
    if not clean:
        fail(f"{host} の Running と Startup に差分があります。", "ALLOCATION_CONFLICT")
    return digest


def _execution_approvals(root, work, hosts, *, phases=("apply", "rollback")):
    approvals = {}
    for phase in phases:
        side, filename = (
            ("forward", "execution-plan.json")
            if phase == "apply"
            else ("rollback", "rollback-plan.json")
        )
        plan = _document(root, "plan/" + filename)
        execution = _document(root, f"{phase}/execution.json")
        validate_document(execution, kind="OverlayConfigExecution")
        meta, spec = execution["metadata"], execution["spec"]
        if (
            canonical_sha256(plan) != work["artifacts"]["execution_plan" if phase == "apply" else "rollback_plan"]
            or meta["mode"] != phase
            or meta["change_id"] != root.name
            or set(execution["status"]["devices"]) != set(hosts)
            or any(
                spec[k + "_sha256"] != work["artifacts"][k]
                for k in ("execution_plan", "rollback_plan")
            )
        ):
            fail("送信記録と承認対象が一致しません。", "ALLOCATION_CONFLICT")
        for host, device in execution["status"]["devices"].items():
            planned = plan["devices"][host]
            path = root / planned[side + "_config"]
            if (
                not path.resolve().is_relative_to(root)
                or any(p.is_symlink() for p in (path, *path.parents))
                or Path(device["config_path"]) != path
                or device["status"] != "SUCCESS"
                or source_sha256(path) != planned[side + "_sha256"]
                or device["config_sha256"] != planned[side + "_sha256"]
            ):
                fail(
                    "機器別の送信結果と固定 Config が一致しません。",
                    "ALLOCATION_CONFLICT",
                )
        record = _document(root, "approval/approval-record.json")
        if record.get("approval_id") != spec["approval_id"]:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", spec["approval_id"]):
                fail("承認 ID の形式が不正です。", "ALLOCATION_CONFLICT")
            record = _document(
                root, "approval/approval-record." + spec["approval_id"] + ".json"
            )
        if record.get("approval_id") != spec["approval_id"]:
            fail("送信時の承認を確認できません。", "ALLOCATION_CONFLICT")
        validate_approval(
            record,
            expected_change_id=root.name,
            expected_artifacts=work["artifacts"],
            now=_timestamp(meta["started_at"]),
            operation_root=root,
        )
        approvals[phase] = canonical_sha256(record)
    return approvals


@contextmanager
def _restoration(store, work, row):
    path = Path(work["operation"])
    if (
        path.resolve() != path
        or not path.is_relative_to(store.project.root)
        or any(p.is_symlink() for p in (path, *path.parents))
    ):
        fail("元作業の保存範囲を確認してください。", "ALLOCATION_STATE")
    with ExitStack() as stack:
        try:
            workspace = open_operation_workspace(path.parent, path.name)
            if workspace.operation_root != path:
                fail("元作業の参照先が変更されています。", "ALLOCATION_STATE")
            lock = stack.enter_context(OperationLock(workspace, "cancel-restored-creation"))
            plan = _document(path, "plan/execution-plan.json")
            rollback_path = path / "health/rollback/snapshot.json"
            report = verify(
                workspace, plan, rollback_path, lock=lock, recheck_rollback=True
            )
            before_path = Path(plan["artifacts"]["before_snapshot"])
            before, rollback = (
                _document(path, before_path),
                _document(path, rollback_path),
            )
            startup = {}
            for host in sorted(report["sources"]):
                before_clean, old_hash = _startup_diff(before, before_path, host)
                restored_clean, new_hash = _startup_diff(rollback, rollback_path, host)
                if before_clean != restored_clean:
                    fail(f"{host} の工程前後で Running／Startup の差分有無が変化しました。", "ALLOCATION_CONFLICT")
                startup[host] = {"before": old_hash, "rollback": new_hash}
                has_startup = any("startup_config" in s["hosts"][host]["sources"] for s in (before, rollback))
                if not before_clean or has_startup:
                    from .desired_unsaved import clean_pair_proof, staged_proof

                    try:
                        pair = (row, host, before, before_path, rollback, rollback_path)
                        if before_clean:
                            startup[host]["bodies"] = clean_pair_proof(*pair)
                        else:
                            startup[host]["unsaved"] = staged_proof(store, work, *pair)
                    except (DesiredError, AllocationError):
                        raise
                    except (ValueError, KeyError) as exc:
                        raise AllocationError(
                            "ALLOCATION_COVERAGE", f"{host} の Running／Startup または未保存設定の所有原本を照合できません。"
                        ) from exc
            proof = dict(
                report_hash=report["hash"],
                approvals=_execution_approvals(path, work, report["sources"]),
                startup=startup,
                sources={
                    host: rollback["hosts"][host]["sources"]["running_config"][
                        "collected_at"
                    ]
                    for host in report["sources"]
                },
            )
        except (
            OperationError,
            QualificationError,
            ApprovalError,
            SnapshotBuildError,
            DocumentValidationError,
            OSError,
        ):
            fail(
                "元作業の固定成果物・承認・収集原本を照合できません。",
                "ALLOCATION_COVERAGE",
            )
        yield proof


def _references_subnet(leak, subnet):
    from .desired_auxiliary import _source
    from .desired_leaks import prefix_map

    if (_source(leak), leak["address_family"]) != (
        subnet["vrf"],
        subnet["address_family"],
    ):
        return False
    network = ipaddress.ip_network(subnet["prefix"])
    return any(
        network.overlaps(ipaddress.ip_network(prefix)) and network.prefixlen <= longest
        for prefix, _, longest in prefix_map(leak["prefixes"], leak["address_family"])
    )


def _require_no_references(store, db, resource, row, members, kind="l2vnis"):
    from .desired_auxiliary import project_registries, registry
    from .allocation_vlan import claims_for_host, segment_vlan

    is_vrf = kind == "l3vnis"
    target_ids = {record["device_id"] for record in resource["targets"]["devices"].values() if record.get("device_id")}
    transit_ids = set(row.get("transit_devices", {}).values())
    segment = row["segments"][0] if not is_vrf else {}
    subnets = [
        dict(
            vrf=row["vrf_name"],
            address_family=f"ipv{af}",
            prefix=segment[f"ipv{af}"]["subnet"],
        )
        for af in (4, 6)
        if segment.get(f"ipv{af}")
    ]
    claim = (
        dict(row, vlan_claims=row["vlan_resolved_claims"])
        if "vlan_resolved_claims" in row
        else row
    )
    for body, digest in db.execute(
        "SELECT r.body,r.hash FROM desired_revisions r JOIN "
        "(SELECT fabric,max(revision) AS revision FROM desired_revisions GROUP BY fabric) latest "
        "ON r.fabric=latest.fabric AND r.revision=latest.revision"
    ):
        state = store._decode(body, digest)
        fabric = state["metadata"]["fabric"]
        local_vrfs = {
            vrf["name"] for member_fabric, vrf in members if member_fabric == fabric
        }
        for collection in ("l2vnis", "l3vnis"):
            for placement in state["spec"][collection]:
                if (fabric, collection, placement["id"]) == (
                    store.fabric,
                    kind,
                    resource["id"],
                ):
                    continue
                if placement["vni"] == resource["vni"]:
                    fail("別の希望配置に同じ VNI があります。", "ALLOCATION_CONFLICT")
                for host, target in placement["targets"]["devices"].items():
                    device_id = target.get("device_id")
                    value = effective(placement, host)
                    if is_vrf and (value.get("l3vni") == resource["vni"]
                                   or ((fabric == store.fabric or device_id in target_ids) and value.get("vrf") == row["vrf_name"])):
                        fail("別の希望配置が VRF または L3VNI を参照しています。", "ALLOCATION_CONFLICT")
                    if device_id in transit_ids and value.get("vlan") == row["transit_vlan"]:
                        fail("別の希望配置が同じ機器の transit VLAN を使用しています。", "ALLOCATION_CONFLICT")
                    if fabric == store.fabric and value.get("vlan") in claims_for_host(
                        claim, host
                    ):
                        fail(
                            f"{host} の別の希望配置が予約 VLAN を使用しています。",
                            "ALLOCATION_CONFLICT",
                        )
                    if value.get("vrf") in local_vrfs and any(
                        ipaddress.ip_interface(address).network.overlaps(
                            ipaddress.ip_network(net["prefix"])
                        )
                        for net in subnets
                        for address in value.get("svi", {}).get(
                            net["address_family"] + "_addresses", []
                        )
                    ):
                        fail(
                            "別の希望配置が同じアドレス空間のサブネットを使用しています。",
                            "ALLOCATION_CONFLICT",
                        )
        if is_vrf and any(
            row["vrf_name"] in (value["vrf"]["name"], value["peer_vrf"]["name"])
            for leak in state["spec"]["route_leaks"]
            for host, target in leak["targets"]["devices"].items()
            if fabric == store.fabric or target.get("device_id") in target_ids
            for value in (effective(leak, host),)
        ):
            fail("VRF を参照するルートリークがあります。", "ALLOCATION_CONFLICT")
        if any(
            _references_subnet(effective(leak, host), dict(subnet, vrf=vrf))
            for leak in state["spec"]["route_leaks"]
            for host in leak["targets"]["devices"]
            for subnet in subnets
            for vrf in local_vrfs
        ):
            fail(
                "予約したサブネットを参照するルートリークがあります。",
                "ALLOCATION_CONFLICT",
            )
    registries = project_registries(store, db) if is_vrf else [registry(store, db)]
    for owned in registries:
        for receipt in owned["routes"].values():
            route = receipt["route"]
            local = owned["fabric"] == store.fabric
            if is_vrf and (
                ((local or route["device_id"] in target_ids) and route["vrf"] == row["vrf_name"])
                or ((local or route["device_id"] in transit_ids) and route["interface"].lower() == f"vlan{row.get('transit_vlan')}")
            ):
                fail("登録済みの補助経路が VRF または transit VLAN を参照しています。", "ALLOCATION_CONFLICT")
            if not is_vrf and route["hostname"] in resource["targets"]["devices"] and (
                route["interface"].lower()
                == f"vlan{segment_vlan(segment, route['hostname'])}"
                or any(
                    route["vrf"] == net["vrf"]
                    and route["address_family"] == net["address_family"]
                    and ipaddress.ip_network(route["prefix"]).overlaps(
                        ipaddress.ip_network(net["prefix"])
                    )
                    for net in subnets
                )
            ):
                fail(
                    "登録済みの補助経路が VLAN またはサブネットを参照しています。",
                    "ALLOCATION_CONFLICT",
                )


def _overlapping_reservation(row, other, devices, address_members):
    from .allocation_vlan import claims_for_host

    if other["fabric_id"] == row["fabric_id"]:
        # An unapplied group member still owns its reserved VLAN. A policy
        # revision may also have extended the original reservation's scope.
        left, right = [
            {**r, "vlan_claims": r["vlan_resolved_claims"]}
            if "vlan_resolved_claims" in r
            else r
            for r in (row, other)
        ]
        if any(claims_for_host(left, h) & claims_for_host(right, h) for h in devices):
            return True
    if (other["fabric_id"], other["vrf_id"]) not in address_members:
        return False
    if row.get("new_l3vni"):
        return True  # An active reservation in the same VRF is a consumer.
    for af in ("ipv4", "ipv6"):
        own = row["segments"][0].get(af)
        if own:
            prefix = ipaddress.ip_network(own["subnet"])
            if any(
                s.get(af) and prefix.overlaps(ipaddress.ip_network(s[af]["subnet"]))
                for s in other["segments"]
            ):
                return True
    return False


def _require_sole_creation(store, db, state, context, row, work, kind):
    candidate = store._candidate(db, work["candidate"])
    current = store._current(db, context)
    revision = current["metadata"]["revision"]
    if (
        context["inventory"] != candidate["inventory"]
        or context["devices"] != candidate["devices"]
        or revision != work["revision"]
        or current["spec"] != candidate["document"]["spec"]
    ):
        fail("採用後に希望 revision または機器台帳が変わりました。", "ALLOCATION_STALE")
    if (
        row.get("plan_hash")
        != work["artifacts"]["execution_plan"].removeprefix("sha256:")
        or row.get("operation_ref") != work["operation"]
        or reservation_id(state, candidate) != row["id"]
        or candidate["candidate_hash"] != work["candidate_hash"]
        or row["actor"] != candidate["actor"]
    ):
        fail("予約の所有と元の計画・候補が一致しません。", "ALLOCATION_CONFLICT")
    changes = candidate["changes"]
    if not single_creation(row, changes, kind):
        fail("単独で新規作成した資源とその予約を指定してください。", "ALLOCATION_STATE")
    resource = changes[0]["after"]
    document = allocation_document(candidate)
    validate_intent(row, document, store.fabric)
    journal = DesiredWork(store)
    journal.require_publishable(db, operation=work["operation"])
    if db.execute(
        "SELECT 1 FROM desired_applied WHERE resource=?", (resource["id"],)
    ).fetchone():
        fail("適用済みの配置が残っています。", "ALLOCATION_CONFLICT")
    from .resource_allocation import _members

    members = _members(
        state, store.fabric, {"id": row["vrf_id"], "name": row["vrf_name"]}
    )
    if kind == "l3vnis" and len(members) != 1:
        fail("共有アドレス空間に属する VRF の取消はできません。", "ALLOCATION_CONFLICT")
    address_members = {(fabric, vrf["id"]) for fabric, vrf in members}
    for other in state["reservations"]:
        if (
            other["id"] != row["id"]
            and other["state"] != "released"
            and (
                (kind == "l3vnis" and other["fabric_id"] == store.fabric and other["vrf_name"] == row["vrf_name"])
                or _touches(other, document, store.fabric, device_ids=context["devices"])
                or _overlapping_reservation(
                    row, other, context["devices"], address_members
                )
            )
        ):
            fail("別の割当予約が参照しています。", "ALLOCATION_CONFLICT")
    store._other_owners(db, changes)
    _require_no_references(store, db, resource, row, members, kind)
    for body, digest in db.execute(
        "SELECT body,hash FROM desired_work WHERE fabric=?", (store.fabric,)
    ):
        other = store._decode(body, digest)
        if other["state"] == "prepared" and other["operation"] != work["operation"]:
            prepared = store._candidate(db, other["candidate"])
            if prepared["document"]["metadata"]["revision"] != revision:
                continue
            if kind == "l3vnis" or any(
                (item or {}).get("id") == resource["id"]
                for c in prepared["changes"]
                for item in (c["before"], c["after"])
            ):
                fail("同じ資源を使う別の計画があります。", "ALLOCATION_CONFLICT")
    return current, resource


def single_creation(row, changes, kind):
    if (len(changes) != 1 or changes[0]["kind"] != kind or changes[0]["before"] is not None
            or not changes[0]["after"] or row.get("desired_extension")):
        return False
    if kind == "l3vnis":
        return row.get("new_l3vni") is True and row["segments"] == []
    return kind == "l2vnis" and not row.get("new_l3vni") and len(row["segments"]) == 1


def cancel_restored_l2(allocation, ident, revision, *, actor, reason, is_admin=False, guard=None):
    return _cancel_restored(allocation, ident, revision, actor, reason, is_admin, guard, "l2vnis")


def cancel_restored_l3(allocation, ident, revision, *, actor, reason, is_admin=False, guard=None):
    return _cancel_restored(allocation, ident, revision, actor, reason, is_admin, guard, "l3vnis")


def _cancel_restored(allocation, ident, revision, actor, reason, is_admin, guard, kind):
    layer = "l3" if kind == "l3vnis" else "l2"
    record_key = layer + "_cancellation"
    actor, reason = label(actor, "実施者", 200), label(reason, "取消理由")
    snapshot = allocation.snapshot()
    selected = allocation._row(snapshot, ident)
    if selected["actor"] != actor and not is_admin:
        fail("予約した本人または管理者の権限が必要です。", "ALLOCATION_FORBIDDEN")
    request = dict(actor=actor, reason=reason, expected_revision=revision)
    previous = selected.get(record_key)
    if selected["state"] == "released" and previous and previous["request"] == request:
        with guard() if guard else nullcontext():
            return dict(revision=previous["allocation_revision"], reservation=selected)
    allocation._expect(snapshot, revision)
    if selected["state"] != "used" or not selected.get("operation_ref"):
        fail("切り戻しを検証した作業の使用中予約が必要です。", "ALLOCATION_STATE")
    store = DesiredStore(allocation.project, selected["fabric_id"])
    journal = DesiredWork(store)
    work = journal.get(selected["operation_ref"])
    if not work or work["state"] != "rollback_verified":
        fail(
            "元作業で全対象の切り戻し後の構成照合を完了してください。",
            "ALLOCATION_STATE",
        )
    with _restoration(store, work, selected) as proof:
        observed = observe(store.project.root)
        obs = _observation(observed)
        sources = {s["hostname"]: s for s in observed["sources"]}
        if any(
            h not in sources
            or _timestamp(sources[h]["collected_at"]) < _timestamp(stamp)
            for h, stamp in proof["sources"].items()
        ):
            fail(
                "切り戻し後の Config を対象機器すべてで共通管理に登録してください。",
                "ALLOCATION_COVERAGE",
            )
        with locked_observation(store, observed) as context:
            with allocation._db(write=True) as (db, state):
                allocation._expect(state, revision)
                row = allocation._row(state, ident)
                from .desired_unsaved import recheck

                recheck(store, db, state, proof["startup"])
                require_vacant(store, row, obs, context["project_devices"])
                if kind == "l3vnis" and (store.fabric not in obs["used_vrfs"]
                                        or row["vrf_name"] in obs["used_vrfs"][store.fabric]):
                    fail("保存済み Config で対象 VRF の撤去を確認できません。", "ALLOCATION_CONFLICT")
                fixed = journal._expect(
                    db, work["operation"], work["token"], {"rollback_verified"}
                )
                current, resource = _require_sole_creation(
                    store, db, state, context, row, fixed, kind
                )
                if set(proof["sources"]) != set(resource["targets"]["devices"]):
                    fail("切り戻しと配置の対象が一致しません。", "ALLOCATION_COVERAGE")
                current["spec"][kind].remove(resource)
                current["metadata"]["revision"] += 1
                validate(current, export=True)
                desired_revision = current["metadata"]["revision"]
                receipt = dict(
                    request=request,
                    allocation_revision=revision + 1,
                    desired_revision=desired_revision,
                    resource=resource["id"],
                    operation=work["operation"],
                    candidate=work["candidate"],
                    candidate_hash=work["candidate_hash"],
                    artifacts=work["artifacts"],
                    restoration=proof,
                    observation_hash=observed["source_hash"],
                    reservation=ident,
                )
                intent = state.get("vlan_intents", {}).get(resource["id"])
                if kind == "l3vnis" and (intent or "vlan_policy" in row):
                    fail("L3 の予約と L2 配置の所有情報が混在しています。", "ALLOCATION_CONFLICT")
                if intent or "vlan_policy" in row:
                    from .vlan_desired_submission import publish_intents

                    expected = {}
                    publish_intents(
                        expected, store._candidate(db, work["candidate"]), row
                    )
                    owned = expected.get("vlan_intents", {}).get(resource["id"])
                    if (
                        not intent
                        or not owned
                        or any(
                            intent.get(key) != owned[key]
                            for key in (
                                "resource",
                                "fabric",
                                "vni",
                                "assignments",
                                "claims",
                                "source_hash",
                            )
                        )
                    ):
                        fail(
                            "VLAN 割当方針の所有関係が一致しません。",
                            "ALLOCATION_CONFLICT",
                        )
                    intent.update(
                        claims=[], assignments={}, released_after_removal=True
                    )
                with guard() if guard else nullcontext():
                    db.execute(
                        "INSERT INTO desired_revisions VALUES(?,?,?,?,?)",
                        (
                            store.fabric,
                            desired_revision,
                            encoded(current),
                            canonical_sha256(current),
                            f"cancel-restored-{layer}/{ident}",
                        ),
                    )
                    fixed.update(state="creation_cancelled", cancellation=receipt)
                    journal._write(db, fixed, actor, reason)
                    row.update(
                        state="released",
                        released_at=datetime.now(timezone.utc).isoformat(),
                        **{record_key: receipt},
                    )
                    allocation._commit(
                        db,
                        state,
                        actor,
                        f"reservation.cancel_restored_{layer}",
                        reason,
                        ident,
                    )
                return dict(revision=state["revision"], reservation=row)
