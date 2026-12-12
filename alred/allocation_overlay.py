"""Bind resource reservations to immutable Overlay plans and their lifecycle.

Standalone operations without an allocation ledger are unchanged. Filesystem
operation locks precede short allocation transactions; no device I/O is performed
while holding an allocation transaction.
"""
from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path

from .operation import (
    OperationLock, PRE_APPLY_CLOSABLE_WORKFLOW_STATES, atomic_write_bytes,
    load_operation_metadata, open_operation_workspace, transition_operation,
)
from .overlay_render import resolve_changeset
from .project import Project, load_text
from .resource_allocation import AllocationError, ResourceAllocation, fail, _ranges, _nets, effective_settings
from .schema import canonical_sha256, validate_document

MARKER = "allocation-reference.json"


def _row(service, ident):
    state = service.snapshot()
    return state, service._row(state, ident)


def _address(value):
    try:
        return str(ipaddress.ip_interface(value))
    except (TypeError, ValueError):
        fail("予約または ChangeSet の Gateway 形式を確認してください。")


def validate_intent(row, document, fabric_id):
    """Require all reserved resources and exact device targets, per device."""
    if row["fabric_id"] != fabric_id:
        fail("予約と計画の Fabric が一致しません。", "ALLOCATION_CONFLICT")
    models = resolve_changeset(document, require_bgp_address_families=False)
    if set(models) != set(row["request"]["targets"]):
        fail("予約と計画の対象機器が一致しません。", "ALLOCATION_CONFLICT")
    from .allocation_vlan import segment_vlan
    for host, model in models.items():
        expected = {(segment_vlan(s, host), s["l2vni"]): s for s in row["segments"]}
        actual = model["l2vnis"]
        if len(actual) != len(expected) or {(s["vlan"], s["vni"]) for s in actual} != set(expected):
            fail("予約した VLAN／L2VNI 一式と ChangeSet が一致しません。", "ALLOCATION_CONFLICT")
        for item in actual:
            segment = expected[item["vlan"], item["vni"]]
            svi = item.get("svi", {})
            has_ip = any(segment.get(f"ipv{af}") for af in (4, 6))
            if has_ip and item.get("vrf") != row["vrf_name"]:
                fail("予約と SVI の所属 VRF が一致しません。", "ALLOCATION_CONFLICT")
            if item.get("l3vni") is not None and item["l3vni"] != row.get("l3vni"):
                fail("予約と SVI の参照 L3VNI が一致しません。", "ALLOCATION_CONFLICT")
            for af in (4, 6):
                wanted = [_address(segment[f"ipv{af}"]["gateway"])] if segment.get(f"ipv{af}") else []
                got = [_address(v) for v in svi.get(f"ipv{af}_addresses", [])]
                if got != wanted:
                    fail("予約した Gateway／Prefix と ChangeSet が一致しません。", "ALLOCATION_CONFLICT")
            if bool(svi) != has_ip:
                fail("予約した IP と SVI の有無が一致しません。", "ALLOCATION_CONFLICT")
        l3 = model["l3vnis"]
        if row["new_l3vni"]:
            transit = row.get("transit_vlan")
            mode = "traditional_vlan_svi" if transit is not None else "new_l3vni"
            if len(l3) != 1 or l3[0]["vni"] != row["l3vni"] or l3[0]["vrf"] != row["vrf_name"] or l3[0]["mode"] != mode or l3[0].get("vlan") != transit:
                fail("予約した VRF／L3VNI と ChangeSet が一致しません。", "ALLOCATION_CONFLICT")
        elif l3:
            fail("既存 VRF の予約に新規 L3VNI 設定は追加できません。", "ALLOCATION_CONFLICT")
    return canonical_sha256(document).removeprefix("sha256:")


def _device_ids(project):
    plan = project.inspect().get("plan") or {}
    return plan.get("device_registry", {}).get("bindings", {})


def _require_no_removal_hold(state, document, fabric, project):
    from .removal_holds import active, blocks_item
    holds = list(active(state))
    if not holds:
        return
    models = resolve_changeset(document, require_bgp_address_families=False)
    devices = _device_ids(project)
    if any(blocks_item(state, hold, fabric, devices.get(host), item)
           for host, model in models.items() for item in (*model["l2vnis"], *model["l3vnis"]) for hold in holds):
        fail("停止機器の撤去後保護と重複しています。", "ALLOCATION_CONFLICT")


def _touches(row, document, fabric_id, *, device_ids=None, state=None):
    from .allocation_vlan import claims_for_device
    from .resource_allocation import _members

    address_vrfs = {row["vrf_name"]} if row["fabric_id"] == fabric_id else set()
    if state and row.get("vrf_id") and state.get("address_spaces"):
        address_vrfs.update(
            vrf["name"] for fabric, vrf in _members(state, row["fabric_id"], {"id": row["vrf_id"], "name": row["vrf_name"]})
            if fabric == fabric_id
        )
    models = resolve_changeset(document, require_bgp_address_families=False)
    reserved_vni = {s["l2vni"] for s in row["segments"]}
    if row.get("l3vni") is not None:
        reserved_vni.add(row["l3vni"])
    for host, model in models.items():
        if reserved_vni & {s["vni"] for s in model["l2vnis"] + model["l3vnis"]}:
            return True
        vlans = claims_for_device(row, fabric_id, host, (device_ids or {}).get(host))
        if vlans & {s.get("vlan") for s in model["l2vnis"] + model["l3vnis"]}:
            return True
        for item in model["l2vnis"]:
            if item.get("vrf") not in address_vrfs:
                continue
            for af in (4, 6):
                allocated = [ipaddress.ip_network(s[f"ipv{af}"]["subnet"]) for s in row["segments"] if s.get(f"ipv{af}")]
                for address in item.get("svi", {}).get(f"ipv{af}_addresses", []):
                    if any(ipaddress.ip_interface(address).network.overlaps(net) for net in allocated):
                        return True
    return False



def _intersects_allocatable(low, high, pools, exclusions):
    for start, end in pools:
        cursor, last = max(low, start), min(high, end)
        if cursor > last:
            continue
        for left, right in sorted(exclusions):
            if right < cursor:
                continue
            if left > cursor:
                break
            cursor = right + 1
        if cursor <= last:
            return True
    return False


def touches_managed_pools(state, document, fabric):
    """Unbound values may not enter dedicated allocator-controlled ranges."""
    models = resolve_changeset(document, require_bgp_address_families=False)
    from .vlan_policy import numbers
    policy = state.get('vlan_policies', {}).get(fabric)
    if policy:
        protected = numbers(policy['spec']['fabric']['allowed_ranges']) - numbers(policy['spec']['fabric']['exclusions'])
        if any(item['vlan'] in protected for model in models.values() for item in model['l2vnis']):
            return True
        traditional = numbers(policy['spec'].get('traditional_l3', {}).get('ranges', []))
        if any(item.get('vlan') in traditional for model in models.values() for item in model['l3vnis']):
            return True
    for fid in state["settings"]:
        settings = effective_settings(state, fid)
        for hostname, model in models.items():
            for value in model["l2vnis"] + model["l3vnis"]:
                number = value["vni"]
                for kind in ("l2vni", "l3vni"):
                    if _intersects_allocatable(number, number, _ranges(settings[kind + "_ranges"], 16777215), _ranges(settings[kind + "_exclusions"], 16777215)):
                        return True
            if fabric != fid:
                continue
            for item in model["l2vnis"]:
                for vrf in settings["vrfs"]:
                    if vrf["name"] != item.get("vrf"):
                        continue
                    for af in (4, 6):
                        pools = [(int(n.network_address), int(n.broadcast_address)) for n in _nets(vrf[f"ipv{af}_ranges"], af)]
                        excluded = [(int(n.network_address), int(n.broadcast_address)) for n in _nets(vrf[f"ipv{af}_exclusions"], af)]
                        for address in item.get("svi", {}).get(f"ipv{af}_addresses", []):
                            net = ipaddress.ip_interface(address).network
                            if _intersects_allocatable(int(net.network_address), int(net.broadcast_address), pools, excluded):
                                return True
    return False

def validate_payload(payload):
    """Recheck worker-fixed inputs before using a still-unbound reservation."""
    binding = payload.get("allocation")
    if not binding:
        return
    service = ResourceAllocation(payload["project_root"])
    state, row = _row(service, binding["id"])
    from .allocation_vlan import validate_reserved_scope
    from .allocation_observation import observe
    validate_reserved_scope(state, row, observe(service.project.root) if row.get("vlan_pool") or row.get("vlan_policy") or row.get("traditional_l3") else None)
    transfer = binding.get("transfer")
    if not (row["state"] == "reserved" and not transfer or transfer and row["state"] == "bound" and row["operation_ref"] == transfer["operation_ref"] and row["plan_hash"] == transfer["plan_hash"]):
        fail("予約は解除済み、または別の計画で使用中です。再確認してください。", "ALLOCATION_STATE")
    _require_no_removal_hold(state, load_text(payload["desired"]), row["fabric_id"], service.project)
    if row["actor"] != binding["owner"] or validate_intent(row, load_text(payload["desired"]), row["fabric_id"]) != binding["plan_hash"]:
        fail("固定した予約と計画の内容が一致しません。", "ALLOCATION_CONFLICT")
    return service, state, row


def bind_preview(inventory, jobs, token, project, body, payload):
    """HTTP adapter validation. Preview does not reserve or bind anything."""
    from .webui.config import WebUIError
    from .webui.iam import roles_for
    from .webui.role_policy import permits

    ident = getattr(body, "allocation_id", None)
    unreserved = getattr(body, "allocation_candidate", None)
    if getattr(body, "replan_job", None) and (not ident or unreserved or getattr(body, "preparation_job", None)):
        fail("再計画には元の未使用予約を指定してください。", "ALLOCATION_STATE")
    if ident and unreserved:
        fail("予約と未予約候補は同時に指定できません。")
    if not ident and not (Path(payload["project_root"]) / ".alred/resource-allocation.sqlite3").exists():
        return
    try:
        with jobs.store.transaction() as db:
            actor = jobs.access(db, token)
            bindings = inventory.bindings(db, project)
            fabric = next((key for (kind, key), value in bindings.items() if kind == "fabric" and value == body.scope_id), None)
            if not fabric:
                fail("予約の利用には単一 Fabric を選択してください。", "ALLOCATION_FORBIDDEN")
            scopes, grants = jobs.iam._graph(db, actor["user_id"])
            roles = roles_for(scopes, grants, body.scope_id)
            can_plan = permits(db, project, roles, "plan")
            if (ident or unreserved) and (not set(roles) & {"owner", "administrator", "editor"} or not can_plan):
                fail("予約の利用には対象範囲の編集者以上が必要です。", "ALLOCATION_FORBIDDEN")
        service = ResourceAllocation(payload["project_root"])
        state = service.snapshot()
        document = load_text(payload["desired"])
        _require_no_removal_hold(state, document, fabric, service.project)
        if unreserved:
            from .vlan_allocation import VlanAllocations
            from .allocation_observation import observe
            if not can_plan:
                fail("計画作成権限が必要です。", "ALLOCATION_FORBIDDEN")
            if unreserved.get("fabric_id") != fabric or unreserved.get("extension_candidate"):
                fail("新規 L2 候補と選択 Fabric を確認してください。")
            checked = VlanAllocations(payload["project_root"]).preview(unreserved.get("request", {}),
                observe(payload["project_root"]), selection=unreserved.get("selection", {}), roles=roles)["candidate"]
            if checked != unreserved:
                fail("割当候補の根拠が変わりました。候補を再確認してください。", "ALLOCATION_STALE")
            validate_intent(checked, document, fabric)
            payload["allocation_candidate"] = checked
            payload["managed_fabric_id"] = fabric
            return
        if not ident:
            devices = _device_ids(service.project)
            if touches_managed_pools(state, document, fabric) or any(r["state"] != "released" and _touches(r, document, fabric, device_ids=devices, state=state) for r in state["reservations"]):
                fail("管理中の割当と重複します。該当する予約を選択して計画を作成してください。", "ALLOCATION_CONFLICT")
            return
        row = service._row(state, ident)
        from .allocation_vlan import authorize
        authorize(effective_settings(state, fabric), row, roles)
        user = "web:" + actor["user_id"]
        if not actor["system_admin"] and row["actor"] != user:
            fail("予約を利用できるのは予約者本人または管理者です。", "ALLOCATION_FORBIDDEN")
        transfer = None
        if row["state"] == "bound" and payload.get("preparation_job"):
            from .webui.overlay_operations import OverlayOperations
            from .webui.overlay_advance import validated
            with jobs.store.transaction() as db:
                _, _, (_, source, _, previous) = validated(OverlayOperations(inventory, jobs), db, actor, payload["preparation_job"])
            if (source.get("allocation") or {}).get("id") != ident:
                fail("事前承認の予約が一致しません。", "ALLOCATION_STATE")
            transfer = dict(operation_ref=str(previous.operation_root.resolve()), plan_hash=source["allocation"]["plan_hash"])
        elif row["state"] != "reserved":
            fail("未使用の予約を選択してください。計画使用中・解除済みの予約は利用できません。", "ALLOCATION_STATE")
        plan_hash = validate_intent(row, document, fabric)
        payload["allocation"] = dict(id=ident, owner=row["actor"], actor=user, plan_hash=plan_hash)
        if getattr(body, "replan_job", None):
            from .webui.overlay_operations import OverlayOperations
            from .webui.overlay_withdrawal import replan
            seed, previous = replan(OverlayOperations(inventory, jobs), token, body.replan_job)
            if (seed["project"] != project or seed["scope"] != body.scope_id
                    or seed["allocation_id"] != ident or seed["change_set"]["spec"] != document["spec"]
                    or payload.get("preparation_job")):
                fail("再計画元の対象・入力・予約と一致しません。", "ALLOCATION_CONFLICT")
            payload["allocation"]["replan_previous_ref"] = previous
            payload["replan_job"] = body.replan_job

        if transfer:
            payload["allocation"]["transfer"] = transfer
        payload["managed_fabric_id"] = fabric
    except AllocationError as exc:
        raise WebUIError(exc.code, str(exc), 403 if exc.code == "ALLOCATION_FORBIDDEN" else 409) from exc


def bind_worker(payload, workspace):
    if not payload.get("allocation"):
        return
    service, state, row = validate_payload(payload)
    binding = payload["allocation"]
    with OperationLock(workspace, "allocation-bind"):
        marker = dict(schema_version=1, project_root=str(service.project.root), project_id=service.project_id,
                      reservation_id=row["id"], operation_ref=str(workspace.operation_root.resolve()),
                      operations_root=str(workspace.operations_root.resolve()), change_id=workspace.change_id,
                      plan_hash=binding["plan_hash"], actor=binding["actor"], status="bound")
        # Marker first: a crash cannot expose a bound operation without its guard.
        atomic_write_bytes(workspace.operation_root, workspace.operation_root / MARKER, json.dumps(marker).encode())
        if binding.get("transfer"):
            service.transfer_plan(row["id"], binding["transfer"]["operation_ref"], binding["transfer"]["plan_hash"], marker["operation_ref"], marker["plan_hash"], state["revision"], actor=binding["actor"])
        else:
            service.bind(row["id"], marker["operation_ref"], marker["plan_hash"], state["revision"], actor=binding["actor"], replan_previous_ref=binding.get("replan_previous_ref"))



def mark_preparation(payload, workspace):
    """Preparation-only output never grants a right to consume a reservation."""
    if not payload.get("allocation"):
        return
    service, _, row = validate_payload(payload)
    binding = payload["allocation"]
    marker = dict(schema_version=1, project_root=str(service.project.root), project_id=service.project_id,
                  reservation_id=row["id"], operation_ref=str(workspace.operation_root.resolve()),
                  operations_root=str(workspace.operations_root.resolve()), change_id=workspace.change_id,
                  plan_hash=binding["plan_hash"], actor=binding["actor"], status="preparation")
    with OperationLock(workspace, "allocation-preparation-reference"):
        atomic_write_bytes(workspace.operation_root, workspace.operation_root / MARKER, json.dumps(marker).encode())


def reject_qualification(workspace, record):
    """Allocation qualification needs a separate lifecycle integration."""
    if _marker(workspace):
        fail("割当付き計画の qualification 投入は未対応です。APPLY_VERIFIED の before 計画で実行してください。", "ALLOCATION_STATE")
    root = _project_for_operation(workspace)
    if root:
        state = ResourceAllocation(root).snapshot()
        if not state["settings"] and not state["reservations"] and not state.get('vlan_policies'):
            return
        plan = json.loads(Path(record["artifacts"]["execution_plan"]["path"]).read_bytes())
        document = _plan_document(plan)
        relative = workspace.operation_root.resolve().relative_to(root).parts
        fabric = relative[1] if len(relative) > 1 and relative[0] == "fabrics" else None
        _require_no_removal_hold(state, document, fabric, Project(root))
        devices = _device_ids(Project(root))
        if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled" or touches_managed_pools(state, document, fabric) or any(
            r.get("operation_ref") == str(workspace.operation_root.resolve()) or r["state"] != "released" and _touches(r, document, fabric, device_ids=devices, state=state)
            for r in state["reservations"]
        ):
            fail("管理中の割当と関連する計画を qualification で投入できません。", "ALLOCATION_STATE")

def _marker(workspace):
    path = workspace.operation_root / MARKER
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or path.stat().st_size > 65536:
        fail("割当計画の参照ファイルを確認してください。", "ALLOCATION_STORAGE")
    try:
        value = json.loads(path.read_bytes())
        fields = {"project_root", "project_id", "reservation_id", "operation_ref", "operations_root", "change_id", "plan_hash", "actor", "status"}
        if (not isinstance(value, dict) or value.get("schema_version") != 1
                or any(not isinstance(value.get(k), str) or not value[k] for k in fields)
                or value["status"] not in {"bound", "preparation", "cancelled"}
                or not re.fullmatch(r"[0-9a-f]{64}", value["plan_hash"])
                or value["operation_ref"] != str(workspace.operation_root.resolve())
                or value["change_id"] != workspace.change_id):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        fail("割当計画の参照と Operation が一致しません。", "ALLOCATION_CONFLICT")
    return value


def _project_for_operation(workspace, *, require_ledger=True):
    for parent in workspace.operation_root.parents:
        if ((parent / "project.yaml").is_file() and (parent / ".alred/project.sqlite3").is_file()
                and (not require_ledger or (parent / ".alred/resource-allocation.sqlite3").exists())):
            return parent
    return None


def _plan_document(plan):
    path = plan.get("artifacts", {}).get("change_set")
    if not isinstance(path, str) or not Path(path).is_file():
        fail("割当台帳との重複確認に必要な ChangeSet がありません。元の入力から再計画してください。", "ALLOCATION_CONFLICT")
    return load_text(Path(path).read_text())


class ApplyGuard:
    def __init__(self, workspace, plan, lock):
        self.workspace, self.lock, self.plan = workspace, lock, plan
        self.marker, self.started = _marker(workspace), False
        self.project_guard = None
        root = self.marker["project_root"] if self.marker else _project_for_operation(workspace)
        self.service = ResourceAllocation(root) if root else None
        self.document = _plan_document(plan) if self.marker else None
        lock.assert_held()
        if self.marker:
            self._validate()
        elif self.service:
            state = self.service.snapshot()
            if not state["settings"] and not state["reservations"] and not state.get('vlan_policies'):
                return
            from .lab_po149 import RESIDUAL_WORKS
            owned = set()
            if workspace.change_id in RESIDUAL_WORKS and "residual_fixture" in plan.get("artifacts", {}).get("approval_artifacts", {}):
                from .lab_fixture_plan import allocation_document
                from .lab_residual_allocation import verified
                self.document = allocation_document(workspace, plan)
                owned = verified(workspace, plan)
            else:
                self.document = _plan_document(plan)
            if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled":
                fail("取消済みの Operation は投入できません。", "ALLOCATION_STATE")
            relative = workspace.operation_root.resolve().relative_to(self.service.project.root).parts
            fabric = relative[1] if len(relative) > 1 and relative[0] == "fabrics" else None
            _require_no_removal_hold(state, self.document, fabric, self.service.project)
            if not owned and touches_managed_pools(state, self.document, fabric):
                fail("自動割当用プール内の設定は予約を固定してから投入してください。", "ALLOCATION_CONFLICT")
            # An absent marker must not turn a copied/deleted bound plan into a
            # standalone plan that can use resources after they were released.
            devices = _device_ids(self.service.project)
            for row in state["reservations"]:
                if row["id"] in owned:
                    continue
                if row.get("operation_ref") == str(workspace.operation_root.resolve()):
                    fail("予約計画の参照が欠損しています。投入を停止しました。", "ALLOCATION_STATE")
                if row["state"] != "released" and _touches(row, self.document, fabric, device_ids=devices, state=state):
                    fail("計画が管理中の割当と重複しています。予約を固定して再計画してください。", "ALLOCATION_CONFLICT")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            if self.marker and self.started:
                self.finish(success=False)
        finally:
            self.close()

    def close(self):
        if self.project_guard is not None:
            guard, self.project_guard = self.project_guard, None
            guard.__exit__(None, None, None)

    def _validate(self):
        marker = _marker(self.workspace)
        if marker != self.marker or marker["status"] != "bound":
            fail("割当計画は取消済みまたは参照が変更されています。", "ALLOCATION_STATE")
        state, row = _row(self.service, marker["reservation_id"])
        if self.service.project_id != marker["project_id"] or row["state"] != "bound" or row["operation_ref"] != marker["operation_ref"] or row["plan_hash"] != marker["plan_hash"]:
            fail("割当台帳と計画の状態が一致しません。投入を停止しました。", "ALLOCATION_STATE")
        from .allocation_vlan import validate_reserved_scope
        from .allocation_observation import observe
        validate_reserved_scope(state, row, observe(self.service.project.root) if row.get("vlan_pool") or row.get("vlan_policy") or row.get("traditional_l3") else None)
        if row.get("vlan_policy"):
            from .vlan_allocation import VlanAllocations
            policy_service = VlanAllocations(self.service.project.root)
            with policy_service.project.locked(readonly=True) as db:
                policy_service._policy(state, policy_service._context(db, row["fabric_id"]))
        _require_no_removal_hold(state, self.document, row["fabric_id"], self.service.project)
        if validate_intent(row, self.document, row["fabric_id"]) != marker["plan_hash"]:
            fail("予約後に変更内容が変わっています。再計画してください。", "ALLOCATION_CONFLICT")
        if load_operation_metadata(self.workspace.operation_root)["spec"]["lifecycle"] == "cancelled":
            fail("取消済みの割当計画は投入できません。", "ALLOCATION_STATE")
        return state, row

    def start(self):
        self.lock.assert_held()
        if self.started:
            return
        if not self.marker:
            # Keep pool policy stable from the last check through the last send.
            # A Project without a ledger must also block creation of new pools.
            root = _project_for_operation(self.workspace, require_ledger=False)
            if root:
                self.project_guard = Project(root).locked(readonly=True)
                try:
                    self.project_guard.__enter__()
                except BaseException:
                    self.project_guard = None
                    raise
            try:
                ApplyGuard(self.workspace, self.plan, self.lock)
                self.started = True
            except BaseException:
                self.close()
                raise
            return
        state, row = self._validate()
        self.service.transition(row["id"], "inflight", state["revision"], actor=self.marker["actor"],
                                operation_ref=self.marker["operation_ref"], plan_hash=self.marker["plan_hash"], reason="承認済み計画の機器送信開始")
        self.started = True

    def finish(self, *, success):
        if not self.marker:
            self.close()
            self.started = False
            return
        if not self.started:
            return
        self.lock.assert_held()
        state, row = _row(self.service, self.marker["reservation_id"])
        self.service.transition(row["id"], "used" if success else "unknown", state["revision"], actor=self.marker["actor"],
                                operation_ref=self.marker["operation_ref"], plan_hash=self.marker["plan_hash"], reason="機器送信完了" if success else "機器送信結果が不完全。解放せず照合待ち")
        self.started = False


def cancel_plan(project_root, reservation_id, expected_revision, *, actor, is_admin=False, reason):
    """Cancel a never-sent plan first, then return its reservation to reserved.

    Keep a durable tombstone even if the ledger update fails. Retrying completes
    the cancellation; an old approval cannot make the plan usable again.
    """
    if not isinstance(reason, str) or not reason.strip():
        fail("計画取消の理由を入力してください。")
    service = ResourceAllocation(project_root)
    state, row = _row(service, reservation_id)
    if not is_admin and row["actor"] != actor:
        fail("予約した編集者本人または管理者が取り消してください。", "ALLOCATION_FORBIDDEN")
    service._expect(state, expected_revision)
    if row["state"] != "bound":
        fail("未投入の計画使用中予約だけを取り消せます。", "ALLOCATION_STATE")
    operation = Path(row["operation_ref"])
    if (not operation.is_absolute() or ".." in operation.parts
            or not operation.resolve().is_relative_to(service.project.root)
            or any(p.is_symlink() for p in [operation, *operation.parents])):
        fail("計画保存先を確認してください。", "ALLOCATION_STORAGE")
    path = operation / MARKER
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
        fail("計画の割当参照が欠損しています。管理者による確認が必要です。", "ALLOCATION_STORAGE")
    try:
        marker = json.loads(path.read_bytes())
        operations_root = Path(marker["operations_root"])
        if (not operations_root.is_absolute() or ".." in operations_root.parts
                or not operations_root.resolve().is_relative_to(service.project.root)
                or marker["project_root"] != str(service.project.root) or marker["project_id"] != service.project_id):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        fail("復元前または別 Project の計画参照です。元環境を操作せず、管理者が復元後の関連を確認してください。", "ALLOCATION_STORAGE")
    workspace = open_operation_workspace(marker["operations_root"], marker["change_id"])
    if workspace.operation_root.resolve() != operation.resolve():
        fail("計画と割当参照が一致しません。", "ALLOCATION_CONFLICT")
    with OperationLock(workspace, "allocation-plan-cancel") as lock:
        marker = _marker(workspace)
        current, row = _row(service, reservation_id)
        service._expect(current, expected_revision)
        if row["state"] != "bound" or marker["reservation_id"] != reservation_id or marker["plan_hash"] != row["plan_hash"]:
            fail("予約または計画が変更されています。再確認してください。", "ALLOCATION_STATE")
        metadata = load_operation_metadata(operation)["spec"]
        closable = metadata["workflow_state"] in PRE_APPLY_CLOSABLE_WORKFLOW_STATES
        if not closable and metadata["workflow_state"] in {"apply_failed", "rollback_required"}:
            evidence = operation / "apply/execution.json"
            if evidence.is_file() and not evidence.is_symlink() and evidence.stat().st_size <= 4 * 1024**2:
                execution = json.loads(evidence.read_bytes())
                validate_document(execution, kind="OverlayConfigExecution")
                closable = (execution["metadata"]["change_id"] == workspace.change_id
                            and execution["metadata"]["mode"] == "apply"
                            and execution["status"]["result"] in {"APPLY_FAILED", "DEVICE_STATE_UNKNOWN"}
                            and bool(execution["status"]["devices"])
                            and all(not d["commands"] for d in execution["status"]["devices"].values()))
        if not closable or metadata["lifecycle"] not in {"created", "running", "waiting_for_user", "cancelled"}:
            fail("機器送信開始後の計画は予約解除できません。", "ALLOCATION_STATE")
        marker.update(status="cancelled", cancellation_reason=reason)
        atomic_write_bytes(operation, path, json.dumps(marker).encode())
        if metadata["lifecycle"] != "cancelled":
            transition_operation(workspace, "cancelled", lock=lock, reason="allocation_plan_cancelled:" + reason)
        return service.transition(reservation_id, "reserved", current["revision"], actor=actor,
                                  operation_ref=row["operation_ref"], plan_hash=row["plan_hash"], reason=reason)
