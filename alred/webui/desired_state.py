"""Fabric-scoped desired-state APIs; expensive parsing never holds Web writer."""

from contextlib import contextmanager
import csv
import io
import ipaddress
import sqlite3
from time import sleep
from typing import Literal

from fastapi import Request, Query
from pydantic import BaseModel, ConfigDict, Field
import yaml

from ..desired_state import public_document, DesiredError, MAX_INPUT, KINDS, identity
from ..desired_store import DesiredStore
from ..desired_observation import observe, compare
from ..desired_af import compact_row, pattern_page
from .config import WebUIError
from .iam import ancestors, roles_for
from .role_policy import permits
from .reference_access import authorized


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    yaml_text: str = Field(max_length=MAX_INPUT)


class Save(Input):
    allocation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    request_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=1000)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["l2vnis", "l3vnis", "route_leaks"]
    key: str | int | list[str]


class AdoptCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    selection: list[Selection] = Field(min_length=1, max_length=10000)
    source_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    request_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=1000)


class Adopt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    candidate_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1000)
    confirm_management: Literal[True]


class CancelRestoredRoutes(Adopt):
    revision: int = Field(ge=1, strict=True)


class ForwardingReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str
    before_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    candidate_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    forwarding_request: dict


class AuxiliaryManagement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    review_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    route_ids: list[str] = Field(min_length=1, max_length=10000)
    reason: str = Field(min_length=1, max_length=1000)
    confirm_exclusive: Literal[True]


class DiscardCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    candidate_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1000)
    confirmed: Literal[True]


class ReservePlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    reason: str = Field(min_length=1, max_length=1000)
    vlan_pool_id: str | None = Field(default=None, max_length=128)


class LeakPrefix(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefix: str = Field(max_length=64)
    ge: int | None = Field(default=None, ge=0, le=128)
    le: int | None = Field(default=None, ge=0, le=128)
    expectation: Literal["allowed", "required"] | None = None


class LeakEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = None
    revision: int = Field(ge=0)
    source_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    assignments: dict[str, list[LeakPrefix]] = Field(max_length=1000)
    prefixes_add: list[LeakPrefix] = Field(default_factory=list, max_length=1000)
    prefixes_remove: list[LeakPrefix] = Field(default_factory=list, max_length=1000)
    mode: Literal["shared", "separate"] = "shared"
    confirmed: Literal[True]
    accept_overlap: bool = False
    remove_relation: bool = False


class DesiredAPI:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def context(self, auth, token, project, fabric=None, scope=None, write=False):
        with self.store.transaction("desired.authorize") as db:
            actor = auth.check(db)
            scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
            bindings = self.inventory.bindings(db, project)
            allowed = []
            for (kind, fid), ident in bindings.items():
                if (
                    kind != "fabric"
                    or project not in ancestors(scopes, ident)
                    or scope
                    and scope not in ancestors(scopes, ident)
                ):
                    continue
                roles = roles_for(scopes, grants, ident)
                if roles:
                    allowed.append(
                        dict(
                            id=fid,
                            name=scopes[ident]["name"],
                            scope_id=ident,
                            roles=sorted(roles),
                            can_edit=permits(db, project, roles, "plan"),
                            can_configure_pools=permits(
                                db, project, roles, "allocation_manage"
                            ),
                        )
                    )
            selected = next((f for f in allowed if f["id"] == fabric), None)
            if fabric and selected is None or not allowed:
                raise WebUIError(
                    "WEBUI_SCOPE_NOT_FOUND", "参照可能な Fabric がありません。", 404
                )
            if write and not selected["can_edit"]:
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "対象 Fabric の計画作成権限が必要です。", 403
                )
            _, registered = self.inventory.registered(db, project)
            expected = self.inventory.expected_identity(db, project)
        state = registered.inspect()
        if state["project"]["id"] != expected:
            raise WebUIError(
                "WEBUI_CONFLICT", "Project の登録と台帳 ID が一致しません。", 409
            )
        auth.project_state(registered, state)
        return actor, registered, allowed

    @contextmanager
    def guard(self, auth):
        # Some existing adapters acquire the account writer before the shared
        # allocation writer. Never wait for that writer while holding the
        # allocation transaction: abort the entire candidate/adoption instead.
        try:
            with self.store.transaction("desired.commit.authorization", timeout=0) as db:
                auth.check(db)
                yield
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            raise DesiredError("DESIRED_BUSY", "別の管理操作と競合しました。保存内容は変更していません。同じ要求を再実行してください。") from exc

    def read(
        self,
        token,
        project,
        fabric,
        scope,
        *,
        kind="l2vnis",
        offset=0,
        limit=25,
        query="",
        vrf="",
        status="",
        descending=False,
        selection_only=False,
        compact_l3=False,
        resource_key=None,
    ):
        with authorized(self.jobs, token) as auth:
            _, registered, fabrics = self.context(auth, token, project, fabric, scope)
            service = DesiredStore(registered, fabric)
            state = service.export()
            observed = observe(registered.root, fabric)
            applied = service.applied(include_evidence=True)
            rows = compare(state, observed, {
                resource: {host: record["config"] for host, record in hosts.items()}
                for resource, hosts in applied.items()
            })
            def vrf_name(placement):
                value = (placement.get("desired") or placement.get("observed") or {}).get("vrf")
                return value.get("name") if isinstance(value, dict) else value

            vrfs = sorted(
                {
                    vrf_name(p)
                    for r in rows
                    for p in r["placements"]
                    if (p.get("desired") or p.get("observed") or {}).get("vrf")
                }
            )
            filtered = [
                r
                for r in rows
                if (r["kind"] in {"l2vnis", "l3vnis"} if kind == "all" else r["kind"] == kind)
                and (resource_key is None or r["key"] == resource_key)
                and (not status or r["status"] == status)
                and (not query or query.casefold() in str(r).casefold())
                and (
                    not vrf
                    or any(
                        vrf_name(p) == vrf
                        for p in r["placements"]
                    )
                )
            ]
            filtered.sort(
                key=lambda r: (r["kind"], str(r["key"])) if kind == "all" else str(r["key"]) if kind == "route_leaks" else r["key"],
                reverse=descending,
            )
            managed = {(k, identity(k, row)) for k in KINDS for row in state["spec"][k]}
            reasons = {}
            for host, evidence in observed["hosts"].items():
                for issue in evidence["issues"]:
                    reasons.setdefault((issue.get("kind"), issue.get("key")), []).append(
                        f"{host}: {issue['message']}"
                    )
            for row in filtered:
                row["can_adopt"] = bool(
                    row["kind"] in {"l2vnis", "l3vnis", "route_leaks"}
                    and not row["id"]
                    and (row["kind"], row["key"]) not in managed
                    and row["status"] == "EXTERNAL"
                )
                row["adoption_reasons"] = reasons.get((row["kind"], row["key"]), [])
                if not row["can_adopt"] and not row["adoption_reasons"]:
                    row["adoption_reasons"] = ["管理済み資源です。既存資源の配置編集を使用してください。" if (row["kind"], row["key"]) in managed else "観測が未確認、または取込対象外の資源です。"]
            if selection_only:
                selection = [dict(kind=r["kind"], key=r["key"]) for r in filtered if r["can_adopt"]]
                if len(selection) > 10000:
                    raise WebUIError("DESIRED_INVALID", "取込対象を 10,000 資源以内に絞り込んでください。", 422)
                return dict(selection=selection, total=len(filtered), excluded=len(filtered)-len(selection),
                            excluded_items=[dict(kind=r["kind"], key=r["key"], reasons=r["adoption_reasons"]) for r in filtered if not r["can_adopt"]][:100],
                            source_hash=observed["source_hash"], revision=state["metadata"]["revision"])
            page = filtered[offset : offset + limit]
            for row in page:
                for placement in row["placements"]:
                    record = applied.get(row.get("id"), {}).get(placement["hostname"])
                    if record:
                        placement["applied_evidence"] = {
                            "revision": record["revision"],
                            "origin": record["origin"],
                            "source": {key: value for key, value in record.get("source", {}).items()
                                       if key in {"sha256", "attempt", "record_id", "collected_at"}},
                        }
                row["subnets"] = {"ipv4": [], "ipv6": []}
                for placement in row["placements"]:
                    svi = (
                        placement.get("desired") or placement.get("observed") or {}
                    ).get("svi", {})
                    for af in ("ipv4", "ipv6"):
                        for address in svi.get(af + "_addresses", []):
                            network = str(ipaddress.ip_interface(address).network)
                            if network not in row["subnets"][af]:
                                row["subnets"][af].append(network)
                row["display"] = {}
                for field in ("vlan_name", "description"):
                    values = []
                    for placement in sorted(
                        row["placements"], key=lambda p: p["hostname"]
                    ):
                        value = (
                            placement.get("desired") or placement.get("observed") or {}
                        )
                        values.append(
                            (
                                value.get("svi", {})
                                if field == "description"
                                else value
                            ).get(field)
                        )
                    row["display"][field] = dict(
                        value=values[0] if values else None,
                        different=len(set(values)) > 1,
                    )
            return dict(
                fabrics=fabrics,
                vrfs=vrfs,
                revision=state["metadata"]["revision"],
                total=len(filtered),
                items=[compact_row(r) if compact_l3 and r["kind"] == "l3vnis" else r for r in page],
                source_hash=observed["source_hash"],
                inventory=observed["inventory"],
                consistency_warnings=observed.get("consistency_warnings", []),
                issues=[
                    dict(hostname=h, **i)
                    for h, v in observed["hosts"].items()
                    for i in v["issues"]
                ],
                preserved_dependencies=[dict(hostname=h, **i) for h,v in observed["hosts"].items()
                                        for i in v.get("preserved_dependencies", [])],
                devices=[
                    dict(hostname=h, device_id=v["device_id"])
                    for h, v in observed["hosts"].items()
                ],
                can_edit=next(f["can_edit"] for f in fabrics if f["id"] == fabric),
                route_leak_notes=[dict(hostname=h, **i) for h,v in observed["hosts"].items() for i in v.get("route_leak_notes", [])],
                route_leaks_note="保存済み Config の対応する import／export 関係を取り込み、prefix の変更候補と投入／切り戻し Config を確認できます。実経路・転送の正常性は別判定です。",
            )


def register_routes(app, inventory, jobs, token, session):
    service = DesiredAPI(inventory, jobs)

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/adoption-selection")
    def adoption_selection(
        project_id: str, fabric: str, request: Request,
        scope_id: str | None = None,
        kind: Literal["l2vnis", "l3vnis", "all"] = "l2vnis",
        query: str = Query(default="", max_length=200),
        vrf: str = Query(default="", max_length=254),
        status: str = "",
    ):
        return service.read(token(request), project_id, fabric, scope_id,
                            kind=kind, query=query, vrf=vrf, status=status, selection_only=True)

    @app.exception_handler(DesiredError)
    async def desired_error(request, exc):
        return await app.exception_handlers[WebUIError](
            request,
            WebUIError(
                exc.code, str(exc), 422 if exc.code == "DESIRED_INVALID" else 503 if exc.code == "DESIRED_BUSY" else 409
            ),
        )

    @app.get("/api/v1/projects/{project_id}/desired")
    def fabrics(project_id: str, request: Request, scope_id: str | None = None):
        with authorized(jobs, token(request)) as auth:
            _, _, values = service.context(
                auth, token(request), project_id, scope=scope_id
            )
            return dict(fabrics=values)

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}")
    def read(
        project_id: str,
        fabric: str,
        request: Request,
        scope_id: str | None = None,
        kind: Literal["l2vnis", "l3vnis", "route_leaks"] = "l2vnis",
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=25, ge=1, le=100),
        query: str = Query(default="", max_length=200),
        vrf: str = Query(default="", max_length=254),
        status: str = "",
        descending: bool = False,
        compact_l3: bool = False,
        resource_key: str | None = Query(default=None, max_length=254),
    ):
        return service.read(
            token(request),
            project_id,
            fabric,
            scope_id,
            kind=kind,
            offset=offset,
            limit=limit,
            query=query,
            vrf=vrf,
            status=status,
            descending=descending,
            compact_l3=compact_l3,
            resource_key=resource_key,
        )

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/af")
    def af_details(
        project_id: str, fabric: str, request: Request,
        resource_key: str = Query(max_length=254),
        af: Literal["ipv4", "ipv6"] = "ipv4",
        view: Literal["desired", "observed", "compare"] = "compare",
        scope_id: str | None = None,
        query: str = Query(default="", max_length=200),
        status: Literal["", "different", "unknown"] = "",
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=25, ge=1, le=100),
        group_id: str = Query(default="", max_length=64),
        member_query: str = Query(default="", max_length=200),
        member_offset: int = Query(default=0, ge=0),
        source_hash: str = "", revision: int | None = None,
    ):
        result = service.read(token(request), project_id, fabric, scope_id,
                              kind="l3vnis", resource_key=resource_key, limit=1)
        if (source_hash and source_hash != result["source_hash"]) or (revision is not None and revision != result["revision"]):
            raise WebUIError("DESIRED_STALE", "希望状態または観測世代が変わりました。AF 詳細を閉じて一覧を更新してください。", 409)
        if not result["items"]:
            raise WebUIError("DESIRED_NOT_FOUND", "対象 VRF がありません。一覧を更新してください。", 404)
        page = pattern_page(result["items"][0], af, view, query, status, offset, limit, group_id, member_query, member_offset)
        return dict(**page, source_hash=result["source_hash"], revision=result["revision"])

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/export")
    def export(
        project_id: str, fabric: str, request: Request, scope_id: str | None = None
    ):
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(
                auth, token(request), project_id, fabric, scope_id
            )
            state = DesiredStore(registered, fabric).export()
            return dict(
                document=state,
                yaml_text=yaml.safe_dump(public_document(state), allow_unicode=True, sort_keys=False),
            )

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/table.csv")
    def table(
        project_id: str,
        fabric: str,
        request: Request,
        scope_id: str | None = None,
        kind: Literal["l2vnis", "l3vnis", "route_leaks"] = "l2vnis",
        query: str = Query(default="", max_length=200),
        vrf: str = Query(default="", max_length=254),
        status: str = "",
        descending: bool = False,
    ):
        result = service.read(
            token(request),
            project_id,
            fabric,
            scope_id,
            kind=kind,
            limit=10001,
            query=query,
            vrf=vrf,
            status=status,
            descending=descending,
        )
        if result["total"] > 10000:
            raise WebUIError(
                "DESIRED_INVALID", "CSV は 10,000 資源以内に絞り込んでください。", 422
            )
        if sum(len(row["placements"]) for row in result["items"]) > 100000:
            raise WebUIError(
                "DESIRED_INVALID",
                "CSV は機器別配置 100,000 行以内に絞り込んでください。",
                422,
            )
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(
            [
                "kind",
                "key",
                "hostname",
                "status",
                "vrf",
                "vlan",
                "vlan_name",
                "ipv4_gateway",
                "ipv6_gateway",
                "ipv6_link_local",
                "svi_description",
                "collected_at",
            ]
        )
        for row in result["items"]:
            for p in row["placements"]:
                value = p.get("desired") or p.get("observed") or {}
                svi = value.get("svi", {})
                cells = [
                    row["kind"],
                    row["key"],
                    p["hostname"],
                    p["status"],
                    value.get("vrf"),
                    value.get("vlan"),
                    value.get("vlan_name"),
                    ";".join(svi.get("ipv4_addresses", [])),
                    ";".join(svi.get("ipv6_addresses", [])),
                    svi.get("ipv6_link_local"),
                    svi.get("description"),
                    (p.get("source") or {}).get("collected_at"),
                ]
                writer.writerow(
                    [
                        ("'" + str(v))
                        if str(v).startswith(("=", "+", "-", "@", "\t", "\r"))
                        else ""
                        if v is None
                        else str(v)
                        for v in cells
                    ]
                )
        return dict(
            csv_text=output.getvalue(),
            total=result["total"],
            revision=result["revision"],
        )

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/candidates")
    def candidates(
        project_id: str,
        fabric: str,
        request: Request,
        scope_id: str | None = None,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=25, ge=1, le=100),
        include_discarded: bool = False,
    ):
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(
                auth, token(request), project_id, fabric, scope_id
            )
            result = DesiredStore(registered, fabric).candidates(
                offset=offset, limit=limit, include_discarded=include_discarded
            )
            result["items"] = [
                {
                    k: value[k]
                    for k in ("id", "candidate_hash", "created_at", "reason", "changed")
                }
                for value in result["items"]
            ]
            from ..desired_discard import receipt
            store = DesiredStore(registered, fabric)
            with store._read() as db:
                for item in result["items"]:
                    item["discarded"] = receipt(db, fabric, item["id"])
            return result

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}")
    def candidate(
        project_id: str,
        fabric: str,
        ident: str,
        request: Request,
        scope_id: str | None = None,
        include_discarded: bool = False,
    ):
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(
                auth, token(request), project_id, fabric, scope_id
            )
            from ..desired_route_cancellation import cancellable_revision
            store = DesiredStore(registered, fabric)
            result = store.candidate(ident, include_discarded=include_discarded)
            result["cancel_restored_revision"] = cancellable_revision(store, result)
            # Full fixed observation contains only this Fabric's structured
            # fields, but omit it from the candidate response to bound payloads.
            result.pop("observation", None)
            return dict(
                result,
                yaml_text=yaml.safe_dump(
                    public_document(result["document"]), allow_unicode=True, sort_keys=False
                ),
            )

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/cancel-restored-routes")
    def cancel_restored_routes(project_id: str, fabric: str, ident: str, body: CancelRestoredRoutes, request: Request):
        from ..desired_route_cancellation import cancel
        session(request)
        with authorized(jobs, token(request)) as auth:
            actor, registered, _ = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            result = cancel(DesiredStore(registered, fabric), ident, candidate_hash=body.candidate_hash,
                            revision=body.revision, actor="web:" + actor["user_id"], reason=body.reason,
                            guard=lambda: service.guard(auth))
            return dict(revision=result["revision"], resources=result["resources"])

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/discard-review")
    def discard_review(project_id: str, fabric: str, ident: str, request: Request,
                       scope_id: str | None = None):
        from ..desired_discard import preview
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(auth, token(request), project_id, fabric, scope_id, write=True)
            return preview(DesiredStore(registered, fabric), ident)

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/discard")
    def discard_candidate(project_id: str, fabric: str, ident: str, body: DiscardCandidate, request: Request):
        from ..desired_discard import discard
        session(request)
        with authorized(jobs, token(request)) as auth:
            actor, registered, _ = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            return discard(DesiredStore(registered, fabric), ident, candidate_hash=body.candidate_hash,
                           actor="web:" + actor["user_id"], reason=body.reason,
                           guard=lambda: service.guard(auth))

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/route-leaks/{ident}/edit-context")
    def leak_edit_context(project_id: str, fabric: str, ident: str, request: Request,
                          scope_id: str | None = None):
        from ..desired_leak_edit import context
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(auth, token(request), project_id, fabric, scope_id, write=True)
            return context(DesiredStore(registered, fabric).export(), observe(registered.root, fabric), ident)

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/route-leaks/{ident}/edit-patch")
    def leak_edit_patch(project_id: str, fabric: str, ident: str, body: LeakEdit, request: Request):
        from ..desired_leak_edit import prepare
        session(request)
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            values = body.model_dump(exclude_none=True, exclude={"scope_id"})
            result = prepare(DesiredStore(registered, fabric).export(), observe(registered.root, fabric),
                             relation_id=ident, **values)
            result["yaml_text"] = yaml.safe_dump(result["patch"], allow_unicode=True, sort_keys=False)
            # Validate the public schema and complete effective candidate before returning it.
            DesiredStore(registered, fabric).preview(result["yaml_text"])
            return result

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/preview")
    def preview(project_id: str, fabric: str, body: Input, request: Request):
        session(request)
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(
                auth, token(request), project_id, fabric, body.scope_id, write=True
            )
            result = DesiredStore(registered, fabric).preview(body.yaml_text)
            return dict(
                result,
                yaml_text=yaml.safe_dump(
                    public_document(result["document"]), allow_unicode=True, sort_keys=False
                ),
            )

    @app.get(
        "/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/config-review"
    )
    def config_review(
        project_id: str,
        fabric: str,
        ident: str,
        request: Request,
        scope_id: str | None = None,
    ):
        from ..desired_plan import review

        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(
                auth, token(request), project_id, fabric, scope_id, write=True
            )
            return review(DesiredStore(registered, fabric), ident)

    @app.get("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/forwarding-requirements")
    def forwarding_requirements(project_id: str, fabric: str, ident: str, request: Request, scope_id: str):
        from ..desired_route_request import requirements
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(auth, token(request), project_id, fabric, scope_id, write=True)
            candidate = DesiredStore(registered, fabric).candidate(ident)
            from .lab_route_probe import selected
            lab = selected(jobs.lab_route_profile, registered, fabric, candidate)
            return dict(candidate_hash=candidate["candidate_hash"], items=requirements(candidate), communication_required=bool(lab))

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/forwarding-review")
    def forwarding_review(project_id: str, fabric: str, body: ForwardingReview, request: Request):
        session(request)
        from .desired_forwarding import review
        with authorized(jobs, token(request)) as auth:
            _, registered, _ = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            return review(service, token(request), project_id, fabric, body, registered)

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/auxiliary-management")
    def auxiliary_management(project_id: str, fabric: str, ident: str, body: AuxiliaryManagement, request: Request):
        session(request)
        from ..desired_auxiliary import register
        from ..desired_plan import review
        with authorized(jobs, token(request)) as auth:
            actor, registered, _ = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            store = DesiredStore(registered, fabric)
            register(store, ident, review_hash=body.review_hash, route_ids=body.route_ids,
                     reason=body.reason, actor="web:" + actor["user_id"],
                     confirm_exclusive=body.confirm_exclusive, guard=lambda: service.guard(auth))
            return review(store, ident)

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates")
    def save(project_id: str, fabric: str, body: Save, request: Request):
        session(request)
        session_token = token(request)
        with authorized(jobs, session_token) as auth:
            for next_delay in (0.05, 0.15, None):
                actor, registered, _ = service.context(
                    auth, session_token, project_id, fabric, body.scope_id, write=True
                )
                try:
                    result = DesiredStore(registered, fabric).save_candidate(
                        body.yaml_text,
                        request_id=body.request_id,
                        actor="web:" + actor["user_id"],
                        reason=body.reason,
                        guard=lambda: service.guard(auth),
                        allocation_id=body.allocation_id,
                    )
                    break
                except DesiredError as exc:
                    if exc.code != "DESIRED_BUSY" or next_delay is None:
                        raise
                # The candidate transaction and project lock are both released here.
                sleep(next_delay)
            return dict(
                result,
                yaml_text=yaml.safe_dump(
                    public_document(result["document"]), allow_unicode=True, sort_keys=False
                ),
            )

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/reserve-placement")
    def reserve_placement(project_id: str, fabric: str, ident: str, body: ReservePlacement, request: Request):
        from ..desired_extension import reserve

        session(request)
        with authorized(jobs, token(request)) as auth:
            actor, registered, allowed = service.context(auth, token(request), project_id, fabric, body.scope_id, write=True)
            selected = next(f for f in allowed if f["id"] == fabric)
            if not set(selected["roles"]) & {"owner", "administrator", "editor"}:
                raise WebUIError("WEBUI_IAM_FORBIDDEN", "追加配置の予約権限が必要です。", 403)
            return reserve(DesiredStore(registered, fabric), ident, actor="web:" + actor["user_id"],
                           reason=body.reason, roles=selected["roles"], vlan_pool_id=body.vlan_pool_id,
                           guard=lambda: service.guard(auth))

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/adoption-candidates")
    def adoption(project_id: str, fabric: str, body: AdoptCandidate, request: Request):
        session(request)
        with authorized(jobs, token(request)) as auth:
            actor, registered, _ = service.context(
                auth, token(request), project_id, fabric, body.scope_id, write=True
            )
            result = DesiredStore(registered, fabric).adoption_candidate(
                [r.model_dump() for r in body.selection],
                source_hash=body.source_hash,
                request_id=body.request_id,
                actor="web:" + actor["user_id"],
                reason=body.reason,
                guard=lambda: service.guard(auth),
            )
            result.pop("observation", None)
            return dict(
                result,
                yaml_text=yaml.safe_dump(
                    public_document(result["document"]), allow_unicode=True, sort_keys=False
                ),
            )

    @app.post("/api/v1/projects/{project_id}/desired/{fabric}/candidates/{ident}/adopt")
    def adopt(project_id: str, fabric: str, ident: str, body: Adopt, request: Request):
        session(request)
        with authorized(jobs, token(request)) as auth:
            actor, registered, _ = service.context(
                auth, token(request), project_id, fabric, body.scope_id, write=True
            )
            result = DesiredStore(registered, fabric).adopt(
                ident,
                candidate_hash=body.candidate_hash,
                actor="web:" + actor["user_id"],
                reason=body.reason,
                guard=lambda: service.guard(auth),
            )
            return dict(
                document=result,
                yaml_text=yaml.safe_dump(public_document(result), allow_unicode=True, sort_keys=False),
            )
