"""Read model and scoped, audited display preferences for the existing allocation page."""

from datetime import datetime, timezone
import json
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field, SecretStr, model_validator

from ..desired_store import DesiredStore
from ..ipam import build_view, compare, digest, hierarchy
from ..ipam_health import ARP, CONFIG, EVPN, ND, freshness
from .allocation_models import Strict, AllocationStateReply
from .config import WebUIError
from .iam import roles_for
from .ipam_history import history
from .role_policy import permits

ROOT = "/api/v1/projects/{project_id}/allocations/ipam"


class Settings(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=128)
    layer: Literal["overlay", "underlay", "management", "other"]
    af: Literal[4, 6]
    lengths: list[int] = Field(max_length=8)
    expected_revision: int = Field(ge=0)
    current_password: SecretStr = Field(min_length=1, max_length=4096)
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_lengths(self):
        if self.lengths != sorted(set(self.lengths)) or any(
            not 0 <= n < (32 if self.af == 4 else 128) for n in self.lengths
        ):
            raise ValueError("AF に合う集約長を昇順で指定してください。")
        return self


def stale():
    raise WebUIError(
        "IPAM_STALE", "表示対象が更新されました。再読込してから操作してください。", 409
    )


def missing():
    raise WebUIError("IPAM_NOT_FOUND", "対象を参照できません。", 404)


def _defaults(db, project):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("ipam:" + project,)
    ).fetchone()
    return json.loads(row[0]) if row else dict(revision=0, items={})


def inputs(service, db, token, project, scope):
    context = service.context(db, token, project, scope)
    actor, registered, allowed, state = context
    ledger = service.read(token, project, scope, db=db, context=context)
    scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
    targets = {}
    readable = set()
    exportable = set()
    for pool in ledger["pools"]:
        fabric = pool["scope_id"]
        site = scopes[fabric]["parent"]
        pool.update(site_id=site, site=scopes[site]["name"])
        for ident in (fabric, site, project):
            roles = roles_for(scopes, grants, ident)
            targets[ident] = dict(
                name=scopes[ident]["name"],
                manage=permits(db, project, roles, "allocation_manage"),
            )
        if permits(db, project, pool["roles"], "secret_read"):
            readable.add(pool["fabric_id"])
            if permits(db, project, pool["roles"], "secret_export"):
                exportable.add(pool["fabric_id"])
    existing = {f for r in state["rows"] for f in r["fabric_ids"]}
    desired = {
        f: DesiredStore(registered.root, f).export() for f in existing & allowed.keys()
    }
    lab = state["project"].get("backend") == "containerlab"
    protected = set()
    if lab and scope == project and targets[project]["manage"]:
        from ..lab_composition_allocations import protected_assignments

        with registered.locked(readonly=True) as database:
            for assignments in protected_assignments(registered, database):
                protected.update(assignments.values())
    base = dict(
        project=project,
        revision=ledger["revision"],
        user=digest([actor["user_id"], project, scope]),
        can_unmask=exportable == allowed.keys(),
        targets=targets,
        coverage=dict(
            complete=ledger["coverage"]["complete"], issues=ledger["coverage"]["issues"]
        ),
        lab=lab,
        lab_ranges=sorted(protected),
    )
    defaults = _defaults(db, project)
    return base, ledger, desired, state, readable, defaults


def project_view(parts, generations=(), notices=()):
    base, ledger, desired, state, readable, defaults = parts
    view = build_view(
        ledger["pools"],
        ledger["observed_segments"],
        ledger["reservations"],
        desired=desired,
        generations=generations,
    )
    targets = base["targets"]
    shared = {s["id"] for s in ledger["address_spaces"]}
    for space in view["spaces"]:
        key = "vrf:" + space["key"]
        manage = (
            any(digest(["shared", ident])[:32] == space["key"] for ident in shared)
            if space["shared"]
            else space["members"][0]["manage"]
        )
        targets[key] = dict(name=space["name"], manage=manage, layer=space["layer"])
        space["hierarchy"] = hierarchy(
            space, space["members"], base["project"], defaults["items"], targets
        )
        for member in space["members"]:
            member["hierarchy"] = hierarchy(
                space, [member], base["project"], defaults["items"], targets
            )
    view.update(
        base,
        generations=generations,
        notices=notices,
        settings_revision=defaults["revision"],
        settings={k: v for k, v in defaults["items"].items() if k in targets},
    )
    now = datetime.now(timezone.utc).timestamp()
    for g in generations:
        for q in g["quality"]:
            q["freshness"] = freshness(q["at"], q["source"], now)
    return view


def read(
    service,
    token,
    project,
    scope,
    *,
    include_allocation=False,
    compact=False,
    address=None,
):
    """Keep one revision across the full API, initial screen and per-IP lookups."""
    with service.store.transaction() as db:
        parts = inputs(service, db, token, project, scope)
    base, ledger, desired, state, readable, defaults = parts
    options = (
        {"address": address}
        if address is not None
        else ({"compact": True} if compact else {})
    )
    generations, notices = history(
        service.jobs, token, project, state, readable, **options
    )
    # Pin verified inputs before the projection adds VRF targets and presentation
    # fields. Never hash a partial response as if it represented the full view.
    pins = []
    for g in generations:
        sources = g.pop("_inputs")
        pins.append([g["id"], sources, g.get("incomplete", False)])
        if compact:
            g["fabrics"] = sorted({fid for _, _, rows in sources for _, fid in rows})
    revision = digest(
        [
            "ipam-v2",
            state["current"],
            base,
            sorted(readable),
            ledger["pools"],
            ledger["reservations"],
            ledger["address_spaces"],
            ledger["observed_segments"],
            desired,
            defaults["revision"],
            pins,
            notices,
        ]
    )
    if address is not None:
        view = build_view(
            ledger["pools"],
            ledger["observed_segments"],
            (),
            desired=desired,
            generations=generations,
            bindings_only=True,
        )
        view.update(base, generations=generations)
    else:
        view = project_view(parts, generations, notices)
    view["generation"] = revision
    if compact:
        view["generations"] = [
            dict(
                id=g["id"],
                at=g["at"],
                incomplete=g.get("incomplete", False),
                fabrics=g["fabrics"],
                quality=g["quality"] if g is generations[-1] else [],
            )
            for g in generations
        ]
    # Artifact verification can take time. Do not release a projection after
    # the session, registry, effective grants or disclosure policy changed.
    with service.store.transaction() as db:
        actor, _, allowed, state = service.context(db, token, project, scope)
        previous = {pool["fabric_id"]: pool["roles"] for pool in parts[1]["pools"]}
        readable = {
            f
            for f, rule in allowed.items()
            if permits(db, project, rule["roles"], "secret_read")
        }
        exportable = readable == allowed.keys() and all(
            permits(db, project, rule["roles"], "secret_export")
            for rule in allowed.values()
        )
        if (
            digest([actor["user_id"], project, scope]) != view["user"]
            or state["current"] != parts[3]["current"]
            or previous != {f: rule["roles"] for f, rule in allowed.items()}
            or readable != parts[4]
            or exportable != view["can_unmask"]
        ):
            stale()
        for generation in generations:
            service.jobs.access(db, token, generation["id"])
    if include_allocation:
        ledger = parts[1]
        for pool in ledger["pools"]:
            for field in ("observed_vrfs", "conflict", "site", "site_id"):
                pool.pop(field, None)
        view["allocation"] = AllocationStateReply.model_validate(ledger).model_dump()
    return view


def save(service, token, project, body, ip):
    def operation(db, actor):
        parts = inputs(service, db, token, project, body.scope_id)
        defaults = parts[-1]
        target = project_view(parts)["targets"].get(body.target)
        if not target or target.get("layer", body.layer) != body.layer:
            missing()
        if not target["manage"]:
            raise WebUIError("IPAM_DENIED", "対象範囲の割当管理権限が必要です。", 403)
        if body.expected_revision != defaults["revision"]:
            stale()
        items = defaults["items"]
        field = body.layer + str(body.af)
        if body.lengths:
            items.setdefault(body.target, {})[field] = body.lengths
        else:
            items.get(body.target, {}).pop(field, None)
            if not items.get(body.target):
                items.pop(body.target, None)
        defaults["revision"] += 1
        db.execute(
            "INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
            ("ipam:" + project, json.dumps(defaults)),
        )
        result = dict(revision=defaults["revision"])
        return result, dict(
            project=project,
            target=body.target,
            field=field,
            lengths=body.lengths,
            **result,
        )

    return service.store._admin_mutation(
        token,
        body.current_password.get_secret_value(),
        body.reason,
        ip,
        "ipam.settings",
        operation,
        authorize=lambda db, token, action: service.store._session(db, token),
    )


def register_ipam(app, service, token, session, peer, management_reply):
    @app.get(ROOT)
    def ipam_view(
        project_id: str,
        scope_id: str,
        request: Request,
        include_allocation: bool = False,
        compact: bool = False,
    ):
        result = read(
            service,
            token(request),
            project_id,
            scope_id,
            include_allocation=include_allocation,
            compact=compact,
        )
        return JSONResponse(result) if compact else result

    @app.get(ROOT + "/history")
    def ipam_host_history(
        project_id: str,
        scope_id: str,
        request: Request,
        generation: str,
        space: str,
        ip: str,
    ):
        view = read(service, token(request), project_id, scope_id, address=ip)
        if view["generation"] != generation:
            stale()
        if not any(s["key"] == space for s in view["spaces"]):
            missing()
        return {
            "generation": generation,
            "facts": [
                dict(f, job=g["id"])
                for g in view["generations"]
                if g["at"]
                for f in g["facts"]
                if f["space"] == space and f["ip"] == ip
            ],
        }

    @app.post(ROOT + "/settings")
    def ipam_settings(project_id: str, body: Settings, request: Request):
        session(request)
        return management_reply(
            save(service, token(request), project_id, body, peer(request))
        )

    @app.get(ROOT + "/evidence")
    def ipam_evidence(
        project_id: str,
        scope_id: str,
        request: Request,
        generation: str,
        space: str,
        ip: str,
        job: str,
        host: str,
        source: str,
    ):
        from .ipam_evidence import evidence

        return evidence(
            service,
            token(request),
            project_id,
            scope_id,
            generation,
            space,
            ip,
            job,
            host,
            source,
        )

    @app.get(ROOT + "/compare")
    def ipam_compare(
        project_id: str,
        scope_id: str,
        request: Request,
        generation: str,
        space: str,
        cidr: str,
        before: str,
        after: str,
        common: bool = True,
    ):
        view = read(service, token(request), project_id, scope_id)
        if generation != view["generation"]:
            stale()
        s = next((s for s in view["spaces"] if s["key"] == space), None)
        if not s or cidr not in {r["cidr"] for r in s["segments"]}:
            missing()
        fabrics = {m["fabric"] for m in s["members"]}

        def select(ident):
            g = next(
                (r for r in view["generations"] if r["id"] == ident and r["at"]), None
            )
            if not g:
                missing()
            if space not in g["comparable"]:
                raise ValueError(
                    "同じ VRF の継続を確認できません。Config の取得結果を確認してください。"
                )
            sources = {CONFIG, EVPN, ND if ":" in cidr else ARP}
            return dict(
                g,
                facts=[r for r in g["facts"] if r["space"] == space],
                success=[
                    [q["device"], q["source"]]
                    for q in g["quality"]
                    if q["fabric"] in fabrics
                    and q["status"] == "成功"
                    and q["source"] in sources
                ],
            )

        try:
            return compare(select(before), select(after), cidr, common=common)
        except ValueError as exc:
            raise WebUIError("IPAM_COMPARE", str(exc), 422) from exc

    from .ipam_download import register_exports

    register_exports(app, service, token, session)
