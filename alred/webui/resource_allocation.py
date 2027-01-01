"""IAM-scoped adapter for the Project allocation ledger (no device access)."""
from copy import deepcopy
from contextlib import contextmanager, nullcontext
import secrets

from ..allocation_observation import observe
from ..collection_catalog import CatalogError
from ..resource_allocation import ResourceAllocation, AllocationError, effective_settings
from .config import WebUIError
from .iam import ancestors, roles_for
from .role_policy import permits
from .audit_usage import require_capacity


class Allocations:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    @staticmethod
    def observed(root):
        try:
            return observe(root)
        except CatalogError as exc:
            raise WebUIError("ALLOCATION_COVERAGE",
                "共通 Config 管理を参照できません。機器台帳・保存状態を確認し、Config を収集または再登録してください。", 409) from exc

    def context(self, db, token, project, scope=None):
        actor = self.jobs.access(db, token)
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        bindings = self.inventory.bindings(db, project)
        allowed = {}
        for (kind, fabric), ident in bindings.items():
            if kind != "fabric" or project not in ancestors(scopes, ident):
                continue
            if scope and scope not in ancestors(scopes, ident):
                continue
            roles = roles_for(scopes, grants, ident)
            if roles:
                allowed[fabric] = dict(roles=sorted(roles), scope_id=ident, fabric_name=scopes[ident]["name"],
                    can_reserve=bool(roles & {"owner", "administrator", "editor"}) and permits(db, project, roles, "plan"),
                    can_manage=permits(db, project, roles, "allocation_manage"))
        if not allowed:
            raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な Fabric がありません。", 404)
        _, registered = self.inventory.registered(db, project)
        state = registered.inspect()
        self.inventory.require_identity(db, project, state)
        if state["pending"] or not state["current"]:
            raise WebUIError("ALLOCATION_INVENTORY", "機器台帳を公開してから割当管理を利用してください。", 409)
        return actor, registered, allowed, state

    @staticmethod
    def history_name(db, event):
        value = dict(event)
        name = None
        if event["actor"].startswith("web:"):
            row = db.execute("SELECT username FROM users WHERE id=?", (event["actor"][4:],)).fetchone()
            name = row[0] if row else None
        value["actor_name"] = event.get("actor_name_at_event") or name or event["actor"]
        value["actor_current_name"] = name
        return value

    def _coverage(self, observed, allowed):
        visible, hidden = [], False
        for issue in observed["issues"]:
            if set(issue["fabric_ids"]) & set(allowed):
                visible.append(dict(hostname=issue["hostname"], message=issue["message"]))
            else:
                hidden = True
        if hidden:
            visible.append(dict(message="Project 内の別範囲の照合が未完了です。管理者へ確認してください。"))
        return dict(complete=observed["complete"], issues=visible, source_hash=observed["source_hash"],
                    note="保存済み Config と予約台帳の照合です。外部の未登録利用は保証しません。自動管理専用の範囲を設定してください。",
                    sources=[dict(r, fabric_ids=[f for f in r["fabric_ids"] if f in allowed])
                             for r in observed["sources"] if set(r["fabric_ids"]) & set(allowed)])

    def read(self, token, project, scope=None, *, db=None, context=None):
        with self.store.transaction() if db is None else nullcontext(db) as db:
            actor, registered, allowed, state = context or self.context(db, token, project, scope)
            snapshot = ResourceAllocation(registered.root, actor_name=actor["username"]).snapshot()
            observed = self.observed(registered.root)
            pools = []
            for fabric, perm in allowed.items():
                from ..resource_allocation import pool_settings
                policy = pool_settings(effective_settings(snapshot, fabric))
                if context is not None:
                    policy["observed_vrfs"] = observed["vrf_l3vnis"].get(fabric, {})
                    policy["conflict"] = any(fabric in i["fabric_ids"] and "異なる L3VNI" in i["message"]
                                             for i in observed["issues"])
                for vrf in policy.get("vrfs", []):
                    vrf["l3vni"] = observed["vrf_l3vnis"].get(fabric, {}).get(vrf["name"])
                    if vrf.get("address_space_id"):
                        vrf["address_space_name"] = snapshot["address_spaces"][vrf["address_space_id"]]["name"]
                pools.append(dict(fabric_id=fabric, **perm, **policy, vlan_policy=snapshot.get("vlan_policies", {}).get(fabric)))
            spaces = []
            if any(p["can_manage"] for p in allowed.values()):
                for ident, space in snapshot.get("address_spaces", {}).items():
                    if not all(m["fabric_id"] in allowed and allowed[m["fabric_id"]]["can_manage"] for m in space["members"]):
                        continue
                    summary = deepcopy(space)
                    summary["id"] = ident
                    for member in summary["members"]:
                        fabric = member["fabric_id"]
                        vrf = next(v for v in snapshot["settings"][fabric]["vrfs"] if v["id"] == member["vrf_id"])
                        member.update(vrf_name=vrf["name"], fabric_name=allowed[fabric]["fabric_name"],
                                      l3vni=observed["vrf_l3vnis"].get(fabric, {}).get(vrf["name"]))
                    spaces.append(summary)
            project_manager = self.manages_project(db, project, actor)
            authority = db.execute("SELECT value FROM metadata WHERE key='allocation_protection_authority'").fetchone()
            rows = []
            for original in snapshot["reservations"]:
                fabric = original["request"]["fabric_id"]
                if fabric not in allowed:
                    continue
                row = deepcopy(original)
                hold = snapshot.get("removal_holds", {}).get(row["id"])
                if hold:
                    row["protected_device_count"] = len(hold["pending_devices"])
                    if project_manager and authority and hold["authority"] == authority[0]:
                        names = {d: h for h, d in state["plan"]["device_registry"]["bindings"].items()}
                        row["protected_devices"] = [{"id": d, "name": names.get(d, hold["devices"][d]["host"])}
                                                    for d in hold["pending_devices"]]
                own = row["actor"] == "web:" + actor["user_id"]
                name = db.execute("SELECT username FROM users WHERE id=?", (row["actor"].removeprefix("web:"),)).fetchone() if row["actor"].startswith("web:") else None
                row["actor_name"] = name[0] if name else row["actor"]
                row["can_release"] = row["state"] == "reserved" and (allowed[fabric]["can_manage"] or own and allowed[fabric]["can_reserve"])
                row["can_cancel_plan"] = row["state"] == "bound" and (allowed[fabric]["can_manage"] or own and allowed[fabric]["can_reserve"])
                row["can_release_removed"] = row["state"] == "used" and (allowed[fabric]["can_manage"] or own and allowed[fabric]["can_reserve"])
                if row["can_release_removed"] and allowed[fabric]["can_reserve"] and row.get("operation_ref"):
                    from ..desired_store import DesiredStore
                    from ..desired_work import DesiredWork
                    desired = DesiredStore(registered.root, fabric)
                    work = DesiredWork(desired).get(row["operation_ref"])
                    if work and work["state"] == "rollback_verified":
                        changes = desired.candidate(work["candidate"])["changes"]
                        from ..desired_compensation import single_creation
                        row["can_cancel_restored_l2"] = single_creation(row, changes, "l2vnis")
                        row["can_cancel_restored_l3"] = single_creation(row, changes, "l3vnis")
                rows.append(row)
            subjects = {r["id"]: r["request"]["fabric_id"] for r in snapshot["reservations"]}
            vrf_ids = {(fabric, v["name"]): v["id"] for fabric, policy in snapshot["settings"].items()
                       for v in policy["vrfs"]}
            visible_spaces = {s["id"] for s in spaces}
            return dict(revision=snapshot["revision"], pools=pools, reservations=rows, address_spaces=spaces,
                source_data="選択した Project 配下の .alred/resource-allocation.sqlite3 と collections/index.sqlite3。Config の採用世代は各項目の record ID を参照してください。",
                project_directory=str(registered.root) if actor["system_admin"] or any(p["can_reserve"] for p in allowed.values()) else None,
                observed_segments=[dict(r, vrf_id=vrf_ids.get((r["fabric_id"], r["vrf"]), r["vrf_id"]))
                                   for r in observed["segments"] if r["fabric_id"] in allowed],
                coverage=self._coverage(observed, allowed), can_manage=any(p["can_manage"] for p in allowed.values()),
                history=[self.history_name(db, r) for r in snapshot.get("history", [])
                         if (r["action"].startswith("address-space.") and r["subject"] in visible_spaces)
                         or (not r["action"].startswith("address-space.") and
                             (r["subject"] in allowed or subjects.get(r["subject"]) in allowed))])

    def _request(self, db, token, project, body):
        actor, registered, allowed, state = self.context(db, token, project, body.scope_id)
        request = body.request.model_dump()
        fabric = request["fabric_id"]
        if fabric not in allowed or not allowed[fabric]["can_reserve"]:
            raise WebUIError("WEBUI_IAM_FORBIDDEN", "対象 Fabric の編集者以上と計画作成の許可が必要です。", 403)
        hosts = {r["hostname"] for r in state["plan"]["rows"] if fabric in r.get("fabric_ids", [])}
        if not set(request["targets"]) <= hosts:
            raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "対象機器を選択した Fabric の台帳から選んでください。", 404)
        observed = self.observed(registered.root)
        return actor, ResourceAllocation(registered.root, actor_name=actor["username"]), request, observed, allowed

    def candidates(self, token, project, body):
        with self.store.transaction() as db:
            actor, service, request, observed, allowed = self._request(db, token, project, body)
            result = service.preview(request, observed, roles=allowed[request["fabric_id"]]["roles"])
            return dict(result, coverage=self._coverage(observed, allowed))

    def reserve(self, token, project, body):
        with self.store.transaction() as db:
            actor, service, request, observed, allowed = self._request(db, token, project, body)
            require_capacity(self.store)
            # The shared ledger commits its own audit record in the reservation
            # transaction. Web audit is a transport/actor mirror, not its only copy.
            self.store.audit(db, actor["user_id"], "allocation.reserve", "requested", project)
            return service.reserve(request, observed, expected_revision=body.expected_revision,
                                   candidate_hash=body.candidate_hash, roles=allowed[request["fabric_id"]]["roles"], actor="web:" + actor["user_id"], reason=body.reason)

    def manages_project(self, db, project, actor):
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        return permits(db, project, roles_for(scopes, grants, project), "allocation_manage")

    def removal_coverage(self, token, project, ident, scope_id, revision):
        from ..desired_release import review_removed
        from .inspection_maintenance import history
        from .reference_access import authorized

        with authorized(self.jobs, token) as auth:
            with self.store.transaction() as db:
                auth.check(db)
                actor, registered, allowed, inventory = self.context(db, token, project, scope_id)
                windows = history(db, project)
                project_manager = self.manages_project(db, project, actor)
            auth.project_state(registered, inventory)
            allocation = ResourceAllocation(registered.root)
            with allocation.read_snapshot() as (_, state):
                row = next((r for r in state["reservations"] if r["id"] == ident), None)
                if not row or row["fabric_id"] not in allowed:
                    raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な予約がありません。", 404)
                permission = allowed[row["fabric_id"]]
                if not permission["can_manage"] and not (
                    permission["can_reserve"] and row["actor"] == "web:" + actor["user_id"]
                ):
                    raise WebUIError("WEBUI_IAM_FORBIDDEN", "撤去確認後の解放を確認する権限が必要です。", 403)
            result = review_removed(allocation, ident, revision, actor="web:" + actor["user_id"],
                                    is_admin=permission["can_manage"], windows=windows)
            with self.store.transaction() as db:
                auth.check(db)
                if history(db, project) != windows:
                    raise WebUIError("ALLOCATION_STALE", "停止登録が更新されました。再確認してください。", 409)
            visible = {r["hostname"] for r in inventory["rows"] if set(r.get("fabric_ids", [])) & allowed.keys()}
            return dict(revision=result["revision"], reservation=ident, can_transfer=project_manager and result["can_transfer"],
                        **({"transfer_blocker": result["transfer_blocker"]} if project_manager and result.get("transfer_blocker") else {}),
                        confirmation_hash=result["confirmation_hash"], coverage={
                key: dict(total=len(result[key]), hosts=sorted(visible.intersection(result[key])))
                for key in ("fresh", "require_hold", "unverified")
            })

    def protection(self, token, project, ident, body, *, restoring):
        from ..desired_release import transfer_removed
        from ..removal_holds import reconcile
        from .reference_access import authorized
        from .inspection_maintenance import history

        with authorized(self.jobs, token) as auth:
            with self.store.transaction() as db:
                auth.check(db)
                actor, registered, allowed, inventory = self.context(db, token, project, body.scope_id)
                if not self.manages_project(db, project, actor):
                    raise WebUIError("WEBUI_IAM_FORBIDDEN", "Project 全体の割当管理権限が必要です。", 403)
                windows = history(db, project)
                db.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES ('allocation_protection_authority',?)",
                           (secrets.token_hex(16),))
                authority = db.execute("SELECT value FROM metadata WHERE key='allocation_protection_authority'").fetchone()[0]
            auth.project_state(registered, inventory)
            allocation = ResourceAllocation(registered.root, actor_name=actor["username"])
            with allocation.read_snapshot() as (_, state):
                if not any(r["id"] == ident and r["fabric_id"] in allowed for r in state["reservations"]):
                    raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な予約がありません。", 404)

            @contextmanager
            def guard():
                with self.store.transaction("allocation.protection.authorization", timeout=0) as db:
                    auth.check(db)
                    current = db.execute("SELECT value FROM metadata WHERE key='allocation_protection_authority'").fetchone()
                    if not current or current[0] != authority or history(db, project) != windows:
                        raise WebUIError("ALLOCATION_STALE", "停止登録が更新されました。再確認してください。", 409)
                    yield

            require_capacity(self.store)
            args = dict(actor="web:" + actor["user_id"], reason=body.reason, is_admin=True, windows=windows,
                        authority=authority, guard=guard, request_id=body.request_id)
            if restoring:
                return reconcile(allocation, ident, body.expected_revision, body.devices, **args)
            return transfer_removed(allocation, ident, body.expected_revision,
                                    confirmation_hash=body.confirmation_hash, **args)

    def release_removed(self, token, project, ident, body):
        from .reference_access import authorized
        from .desired_state import DesiredAPI
        from ..desired_release import release_removed

        if sum((body.confirm_plan_cancel, body.confirm_verified_removal, body.cancel_restored_l2, body.cancel_restored_l3)) != 1:
            raise WebUIError("ALLOCATION_INVALID", "実施する取消・解放操作を一つ選択してください。", 422)
        with authorized(self.jobs, token) as auth:
            with self.store.transaction() as db:
                auth.check(db)
                actor, registered, allowed, state = self.context(db, token, project, body.scope_id)
            auth.project_state(registered, state)
            allocation = ResourceAllocation(registered.root, actor_name=actor["username"])
            row = next((r for r in allocation.snapshot()["reservations"] if r["id"] == ident), None)
            if not row or row["fabric_id"] not in allowed:
                raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な予約がありません。", 404)
            permission = allowed[row["fabric_id"]]
            if not permission["can_manage"] and not permission["can_reserve"]:
                raise WebUIError("WEBUI_IAM_FORBIDDEN", "現在の予約操作権限が必要です。", 403)
            guard = DesiredAPI(self.inventory, self.jobs)
            action = release_removed
            if body.cancel_restored_l2 or body.cancel_restored_l3:
                from ..desired_compensation import cancel_restored_l2, cancel_restored_l3
                guard.context(auth, token, project, row["fabric_id"], body.scope_id, write=True)
                action = cancel_restored_l3 if body.cancel_restored_l3 else cancel_restored_l2
            require_capacity(self.store)
            return action(allocation, ident, body.expected_revision,
                actor="web:" + actor["user_id"], reason=body.reason, is_admin=permission["can_manage"],
                guard=lambda: guard.guard(auth))

    def release(self, token, project, ident, body):
        if body.confirm_verified_removal or body.cancel_restored_l2 or body.cancel_restored_l3:
            return self.release_removed(token, project, ident, body)
        with self.store.transaction() as db:
            actor, registered, allowed, _ = self.context(db, token, project, body.scope_id)
            service = ResourceAllocation(registered.root, actor_name=actor["username"])
            row = next((r for r in service.snapshot()["reservations"] if r["id"] == ident), None)
            if not row or row["request"]["fabric_id"] not in allowed:
                raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な予約がありません。", 404)
            if not allowed[row["request"]["fabric_id"]]["can_manage"] and not allowed[row["request"]["fabric_id"]]["can_reserve"]:
                raise WebUIError("WEBUI_IAM_FORBIDDEN", "予約した本人の現在の編集権限が必要です。", 403)
            require_capacity(self.store)
            self.store.audit(db, actor["user_id"], "allocation.release", "requested", ident)
            revision = body.expected_revision
            if row.get("submission_ref"):
                from ..vlan_allocation import VlanAllocations
                api = VlanAllocations(registered.root)
                snapshot = api.ledger.snapshot()
                entry = snapshot.get("allocation_submissions", {}).get(row["submission_ref"])
                if not entry:
                    raise WebUIError("ALLOCATION_STATE", "申請と予約の関連を確認してください。", 409)
                if entry["state"] == "submitted" and not body.confirm_plan_cancel:
                    raise WebUIError("ALLOCATION_STATE", "未投入の計画取消を確認してから申請を取り消してください。", 409)
                cancel = api.cancel_confirmed if entry["state"] == "submitted" else api.cancel_pending
                value = cancel(entry["id"], self.observed(registered.root), expected_revision=revision,
                    actor="web:" + actor["user_id"], reason=body.reason,
                    is_admin=allowed[row["fabric_id"]]["can_manage"])
                snapshot = api.ledger.snapshot()
                return dict(value, reservation=api.ledger._row(snapshot, ident))
            if row["state"] == "bound" and body.confirm_plan_cancel:
                from ..allocation_overlay import cancel_plan
                from ..operation import OperationError
                try:
                    cancelled = cancel_plan(registered.root, ident, revision,
                        actor="web:" + actor["user_id"], is_admin=allowed[row["request"]["fabric_id"]]["can_manage"], reason=body.reason)
                except OperationError as exc:
                    raise WebUIError(getattr(exc, "code", "ALLOCATION_STATE"),
                        "関連計画が実行中、または状態を確認できません。実行状態を確認してから予約解除を再確認してください。", 409) from exc
                # Cancellation commits first. A concurrent mutation or failure
                # can leave a safe reserved row, never a released live plan.
                revision = cancelled["revision"]
            return service.release(ident, expected_revision=revision,
                actor="web:" + actor["user_id"], is_admin=allowed[row["request"]["fabric_id"]]["can_manage"], reason=body.reason)

    def settings(self, token, project, body, ip, *, vrf_only=False):
        def operation(db, actor):
            _, registered, allowed, inventory_state = self.context(db, token, project, body.scope_id)
            if body.fabric_id not in allowed:
                raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な Fabric がありません。", 404)
            if not allowed[body.fabric_id]["can_manage"]:
                raise WebUIError("WEBUI_IAM_FORBIDDEN", "対象 Fabric の割当プール設定権限が必要です。", 403)
            observed = self.observed(registered.root)
            service = ResourceAllocation(registered.root, actor_name=actor["username"])
            save = service.save_vrf if vrf_only else service.save_settings
            result = save(body.fabric_id, body.settings,
                expected_revision=body.expected_revision, actor="web:" + actor["user_id"], reason=body.reason,
                observed=observed if observed["complete"] else None)
            return result, dict(project=project, fabric=body.fabric_id, revision=result["revision"])
        return self.store._admin_mutation(token, body.current_password.get_secret_value(), body.reason,
                                         ip, "allocation.settings", operation, authorize=lambda db, token, action: self.store._session(db, token))

    def address_space(self, token, project, body, ip):
        def operation(db, actor):
            _, registered, allowed, _ = self.context(db, token, project, body.scope_id)
            members = body.settings.get("members")
            if not isinstance(members, list) or not members or any(
                not isinstance(m, dict) or not isinstance(m.get("fabric_id"), str) for m in members
            ):
                raise AllocationError("ALLOCATION_INVALID", "参加 Fabric と VRF を指定してください。")
            previous = ResourceAllocation(registered.root, actor_name=actor["username"]).snapshot().get("address_spaces", {}).get(body.space_id)
            # Even a proposed membership reduction must authorize the old full
            # scope; core currently prohibits such reductions in all cases.
            checked = members + (previous["members"] if previous else [])
            if any(m["fabric_id"] not in allowed or not allowed[m["fabric_id"]]["can_manage"] for m in checked):
                raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "Project 範囲を選び、参加する全 Fabric の参照権限を確認してください。", 404)
            result = ResourceAllocation(registered.root, actor_name=actor["username"]).save_address_space(
                body.space_id, body.settings, body.expected_revision,
                actor="web:" + actor["user_id"], reason=body.reason,
                observed=self.observed(registered.root))
            return result, dict(project=project, space_id=body.space_id, revision=result["revision"])
        return self.store._admin_mutation(token, body.current_password.get_secret_value(), body.reason,
                                         ip, "allocation.address-space", operation, authorize=lambda db, token, action: self.store._session(db, token))


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    from fastapi import Request
    from .allocation_models import (
        AllocationCandidateBody, AllocationReserveBody, AllocationSettingsBody,
        AllocationReleaseBody, AllocationStateReply, AllocationCandidateReply, AllocationMutationReply,
        AllocationAddressSpaceBody, ProtectionReconcile, ProtectionTransfer,
    )
    service = Allocations(inventory, jobs)
    from .ipam import register_ipam
    register_ipam(app, service, token, session, peer, management_reply)

    @app.exception_handler(AllocationError)
    async def allocation_error(request, exc):
        # Use the established request-id/error envelope.
        status = 403 if exc.code == "ALLOCATION_FORBIDDEN" else 422 if exc.code == "ALLOCATION_INVALID" else 409
        handler = app.exception_handlers[WebUIError]
        return await handler(request, WebUIError(exc.code, str(exc), status))

    @app.get("/api/v1/projects/{project_id}/allocations", response_model=AllocationStateReply)
    def state(project_id: str, request: Request, scope_id: str | None = None):
        return service.read(token(request), project_id, scope_id)

    @app.get("/api/v1/projects/{project_id}/allocations/{reservation_id}/removal-coverage")
    def removal_coverage(project_id: str, reservation_id: str, scope_id: str, expected_revision: int, request: Request):
        return service.removal_coverage(token(request), project_id, reservation_id, scope_id, expected_revision)

    @app.post("/api/v1/projects/{project_id}/allocations/candidates", response_model=AllocationCandidateReply)
    def candidates(project_id: str, body: AllocationCandidateBody, request: Request):
        session(request)
        return service.candidates(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/allocations/reserve", response_model=AllocationMutationReply)
    def reserve(project_id: str, body: AllocationReserveBody, request: Request):
        session(request)
        return service.reserve(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/allocations/{reservation_id}/release", response_model=AllocationMutationReply)
    def release(project_id: str, reservation_id: str, body: AllocationReleaseBody, request: Request):
        session(request)
        return service.release(token(request), project_id, reservation_id, body)

    @app.post("/api/v1/projects/{project_id}/allocations/{reservation_id}/protect-removal", response_model=AllocationMutationReply)
    def protect_removal(project_id: str, reservation_id: str, body: ProtectionTransfer, request: Request):
        session(request)
        return service.protection(token(request), project_id, reservation_id, body, restoring=False)

    @app.post("/api/v1/projects/{project_id}/allocations/{reservation_id}/reconcile-protection", response_model=AllocationMutationReply)
    def reconcile_protection(project_id: str, reservation_id: str, body: ProtectionReconcile, request: Request):
        session(request)
        return service.protection(token(request), project_id, reservation_id, body, restoring=True)

    @app.post("/api/v1/projects/{project_id}/allocations/settings")
    def settings(project_id: str, body: AllocationSettingsBody, request: Request):
        session(request)
        return management_reply(service.settings(token(request), project_id, body, peer(request)))

    @app.post("/api/v1/projects/{project_id}/allocations/vrf-settings")
    def vrf_settings(project_id: str, body: AllocationSettingsBody, request: Request):
        session(request)
        return management_reply(service.settings(token(request), project_id, body, peer(request), vrf_only=True))

    @app.post("/api/v1/projects/{project_id}/allocations/address-spaces")
    def address_space(project_id: str, body: AllocationAddressSpaceBody, request: Request):
        session(request)
        return management_reply(service.address_space(token(request), project_id, body, peer(request)))
