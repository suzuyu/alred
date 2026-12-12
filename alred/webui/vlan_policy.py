"""Authorized VLAN policy/placement adapters, with no browser evidence input."""

from pydantic import BaseModel, ConfigDict, Field
from fastapi import Request
from typing import Literal

from ..vlan_allocation import VlanAllocations
from ..vlan_placement import associate, extension_preview
from ..vlan_policy_update import update
from ..project import load_text
from ..resource_allocation import fail
from .resource_allocation import Allocations
from .reference_access import authorized
from .allocation_models import AllocationSettingsBody, AllocationCandidateBody
from .config import WebUIError
from .desired_state import DesiredAPI
from .reference_access import CURRENT


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    fabric_id: str = Field(min_length=1, max_length=128)
    targets: list[str] = Field(default_factory=list, max_length=1000)
    selection: dict = Field(default_factory=dict)
    reason: str = Field(default="確認", min_length=1, max_length=500)
    expected_revision: int | None = Field(default=None, ge=0)
    confirmation_hash: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Preview(AllocationCandidateBody):
    selection: dict = Field(default_factory=dict)


class RequestDocument(Selection):
    yaml_text: str = Field(min_length=1, max_length=2000000)


class Early(Selection):
    candidate: dict
    request_id: str = Field(min_length=1, max_length=128)


class EditDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    fabric_id: str = Field(min_length=1, max_length=128)
    kind: Literal["vlan-policy", "allocation-pools", "vrf-pool"]
    yaml_text: str = Field(min_length=1, max_length=2000000)


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    adapter = Allocations(inventory, jobs)

    def context(t, project, scope, fabric, write=False):
        with adapter.store.transaction() as db:
            actor, registered, allowed, state = adapter.context(db, t, project, scope)
            if fabric not in allowed:
                raise WebUIError(
                    "WEBUI_SCOPE_NOT_FOUND", "参照可能な Fabric がありません。", 404
                )
            perm = allowed[fabric]
            if write and not perm["can_reserve"]:
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN",
                    "対象 Fabric の計画・予約権限が必要です。",
                    403,
                )
        return (
            actor,
            VlanAllocations(
                registered,
                guard=lambda: DesiredAPI(inventory, jobs).guard(CURRENT.get()),
            ),
            perm,
            state,
        )

    @app.post("/api/v1/projects/{project}/allocations/edit-document")
    def edit_document(project: str, body: EditDocument, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id
            )
            if not perm["can_manage"]:
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "割当設定の管理権限が必要です。", 403
                )
            document = load_text(body.yaml_text)
            if body.kind == "vlan-policy":
                from ..vlan_policy import compile_policy

                with api.project.locked(readonly=True) as db:
                    compile_policy(document, **api._context(db, body.fabric_id))
            else:
                from ..resource_allocation import _normalize_settings

                document = _normalize_settings(
                    {"vrfs": [document]} if body.kind == "vrf-pool" else document
                )
                if body.kind == "vrf-pool":
                    document = document["vrfs"][0]
            return dict(document=document)

    @app.get("/api/v1/projects/{project}/allocations/vlan-policy/{fabric}")
    def read(project: str, fabric: str, request: Request, scope_id: str):
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(token(request), project, scope_id, fabric)
            state = api.ledger.snapshot()
            with api.project.locked(readonly=True) as db:
                published = api._context(db, fabric)
            policy = state.get("vlan_policies", {}).get(fabric)
            document = dict(
                api_version="alred/v1",
                kind="VlanAllocationPolicy",
                metadata=dict(
                    project=api.ledger.project_id,
                    fabric=fabric,
                    revision=policy["revision"] if policy else 0,
                ),
                spec=policy["spec"]
                if policy
                else dict(
                    fabric=dict(
                        allowed_ranges=["100-3999"], default_ranges=["100-199"]
                    ),
                    defaults=dict(mode="vpc_pair", pool="service"),
                    pools=dict(
                        service=dict(
                            purpose="overlay_l2",
                            ranges=["100-199"],
                            roles=["owner", "administrator", "editor"],
                        )
                    ),
                ),
            )
            return dict(
                revision=state["revision"],
                document=document,
                policy=policy,
                configured=bool(policy),
                requires_impact=bool(policy) or any(
                    r["fabric_id"] == fabric and r["state"] != "released"
                    for r in state["reservations"]
                ),
                groups=[
                    dict(file=file, name=name)
                    for (file, name), hosts in published["groups"].items()
                    if hosts and set(hosts) <= published["devices"].keys()
                ],
                can_manage=perm["can_manage"],
                intents=[
                    v
                    for v in state.get("vlan_intents", {}).values()
                    if v["fabric"] == fabric
                ],
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-policy")
    def save(project: str, body: AllocationSettingsBody, request: Request):
        session(request)

        from .store import token_hash
        from .audit_usage import require_capacity
        from .device_access import carry

        t = token(request)
        require_capacity(adapter.store)
        with authorized(jobs, t) as auth:
            actor, api, perm, _ = context(t, project, body.scope_id, body.fabric_id)
            if not perm["can_manage"]:
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "割当プール設定権限が必要です。", 403
                )
            with adapter.store.hashing(), adapter.store.transaction() as db:
                auth.check(db)
                verified = adapter.store.authenticate(
                    db,
                    actor["username"],
                    body.current_password.get_secret_value(),
                    peer(request),
                )
            if not verified:
                raise WebUIError(
                    "WEBUI_LOGIN_FAILED", "本人確認パスワードを確認してください。", 401
                )
            doc = (
                load_text(body.settings["yaml"])
                if isinstance(body.settings.get("yaml"), str)
                else body.settings.get("document")
            )
            if (
                not isinstance(doc, dict)
                or not isinstance(doc.get("metadata"), dict)
                or doc["metadata"].get("fabric") != body.fabric_id
            ):
                fail("選択 Fabric の割当方針を指定してください。")
            observation = adapter.observed(api.project.root)
            confirmation = body.settings.get("confirmation_hash")
            if confirmation:
                result = update(
                    api,
                    doc,
                    observation,
                    actor="web:" + actor["user_id"],
                    reason=body.reason,
                    roles=perm["roles"],
                    expected_revision=body.expected_revision,
                    confirm_hash=confirmation,
                )
            else:
                result = api.save_policy(
                    doc,
                    body.expected_revision,
                    actor="web:" + actor["user_id"],
                    reason=body.reason,
                    observed=observation if observation["complete"] else None,
                )
            with adapter.store.transaction() as db:
                auth.check(db)
                adapter.store.audit(
                    db,
                    actor["user_id"],
                    "allocation.vlan-policy",
                    "success",
                    body.fabric_id,
                )
                db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(t),))
                new_token = adapter.store.new_session(db, verified)
                carry(db, actor, new_token)
            auth.token = new_token
            return management_reply((new_token, result))

    @app.post("/api/v1/projects/{project}/allocations/vlan-policy-impact")
    def impact(project: str, body: AllocationSettingsBody, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            actor, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id
            )
            if not perm["can_manage"]:
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "割当プール設定権限が必要です。", 403
                )
            doc = (
                load_text(body.settings["yaml"])
                if isinstance(body.settings.get("yaml"), str)
                else body.settings.get("document")
            )
            if (
                not isinstance(doc, dict)
                or not isinstance(doc.get("metadata"), dict)
                or doc["metadata"].get("fabric") != body.fabric_id
            ):
                fail("選択 Fabric の割当方針を指定してください。")
            return update(
                api,
                doc,
                adapter.observed(api.project.root),
                actor="web:" + actor["user_id"],
                reason=body.reason,
                roles=perm["roles"],
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-candidates")
    def preview(project: str, body: Preview, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(
                token(request), project, body.scope_id, body.request.fabric_id, True
            )
            return api.preview(
                body.request.model_dump(),
                adapter.observed(api.project.root),
                selection=body.selection,
                roles=perm["roles"],
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-statistics")
    def statistics(project: str, body: Selection, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id
            )
            return api.statistics(
                body.fabric_id,
                body.targets,
                adapter.observed(api.project.root),
                selection=body.selection,
                roles=perm["roles"],
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-early")
    def early(project: str, body: Early, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            actor, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id, True
            )
            if body.candidate.get("fabric_id") != body.fabric_id:
                fail("候補の Fabric が一致しません。")
            entry = api.reserve_early(
                body.candidate,
                adapter.observed(api.project.root),
                request_id=body.request_id,
                actor="web:" + actor["user_id"],
                reason=body.reason,
                roles=perm["roles"],
            )
            return entry

    @app.post("/api/v1/projects/{project}/allocations/vlan-associate/{ident}")
    def association(project: str, ident: str, body: Selection, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            actor, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id, True
            )
            return associate(
                api,
                body.fabric_id,
                ident,
                adapter.observed(api.project.root),
                selection=body.selection,
                actor="web:" + actor["user_id"],
                reason=body.reason,
                roles=perm["roles"],
                expected_revision=body.expected_revision,
                confirm_hash=body.confirmation_hash,
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-extension/{ident}")
    def extension(project: str, ident: str, body: Selection, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id, True
            )
            return extension_preview(
                api,
                body.fabric_id,
                ident,
                adapter.observed(api.project.root),
                roles=perm["roles"],
            )

    @app.post("/api/v1/projects/{project}/allocations/vlan-request-preview")
    def request_preview(project: str, body: RequestDocument, request: Request):
        session(request)
        with authorized(jobs, token(request)):
            _, api, perm, _ = context(
                token(request), project, body.scope_id, body.fabric_id, True
            )
            document = load_text(body.yaml_text)
            if (
                not isinstance(document, dict)
                or not isinstance(document.get("metadata"), dict)
                or document["metadata"].get("fabric") != body.fabric_id
            ):
                fail("選択 Fabric の要求を指定してください。")
            from ..vlan_request import preview

            return preview(
                api, document, adapter.observed(api.project.root), roles=perm["roles"]
            )
