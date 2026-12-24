"""Project device picker. The catalog proposes sources, never authorizes a draft."""

from pydantic import Field

from ..report_export import safe_cell
from .artifact_views import resolve
from .check_exceptions import InspectionResults
from .config import WebUIError
from .exception_conditions import Model, Ref, stale
from .iam import roles_for
from .reference_access import authorized
from .role_policy import permits


class Catalog(Model):
    before: int | None = Field(default=None, ge=1, le=2**63 - 1)
    inventory: Ref | None = None
    profile: str = Field(default="", max_length=256)


class Source(Model):
    ident: Ref
    inventory: Ref
    fabric: Ref
    profile: str = Field(default="", max_length=256)


class Candidates(InspectionResults):
    def listing_metadata(self, payload, result):
        groups = payload.get("fabric_groups") or [
            {"id": payload.get("shared_fabric_id"), "rows": payload["rows"]}
        ]
        ids = payload.get("inspection_targets", {})
        return dict(
            partial=bool(result.get("fabric_failed")),
            inventory=payload["state"]["current"],
            targets=[
                {"fabric": g["id"], "ids": [ids.get(r["hostname"]) for r in g["rows"]]}
                for g in groups
                if g["id"]
            ],
        )


def catalog(inv, token, project, body):
    with authorized(inv.jobs, token) as auth:
        view = inv.read(token, project)
        generation = view["current"]
        if (
            not generation
            or view["pending"]
            or body.inventory
            and generation != body.inventory
        ):
            stale()
        with inv.store.transaction() as db:
            _, service = inv.registered(db, project)
            state = auth.inventory_states[str(service.root)]
            inv.require_identity(db, project, state)
            scopes, grants = inv.iam._graph(db, auth.actor)
            bindings = inv.bindings(db, project)
            fabrics = {}
            for f in view["fabrics"]:
                scope = bindings.get(("fabric", f["id"]), project)
                roles = roles_for(scopes, grants, scope)
                if roles and permits(db, project, roles, "secret_read"):
                    fabrics[f["id"]] = f["infrastructure"]
        devices = []
        registered = state["plan"].get("device_registry", {}).get("bindings", {})
        keys = set()
        for row in view["rows"]:
            host = row["hostname"]
            ident = registered.get(host)
            if not ident or safe_cell(ident) != ident or safe_cell(host) != host:
                continue
            for fabric in row["fabric_ids"]:
                if fabric not in fabrics:
                    continue
                if (fabric, ident) in keys:
                    stale()
                keys.add((fabric, ident))
                devices.append(
                    dict(host=host, id=ident, fabric=fabric, infra=fabrics[fabric])
                )
        reader = Candidates(inv.jobs, project, sensitive=True)
        page = reader.listing(
            token,
            body.before,
            state="succeeded",
            input_source="device",
            profile=body.profile,
        )
        sources = []
        for item in page["items"]:
            if item["inventory"] != generation or not item["available"]:
                continue
            successful = None
            if item["partial"]:
                try:
                    _, _, manifest, _, _ = resolve(reader, token, item["id"])
                except WebUIError as exc:
                    if exc.status not in (409, 410, 422):
                        raise
                    continue
                successful = {
                    g["id"]
                    for g in manifest["fabric_results"]
                    if g["state"] == "succeeded"
                }
            for t in item["targets"]:
                if successful is not None and t["fabric"] not in successful:
                    continue
                ids = [i for i in t["ids"] if (t["fabric"], i) in keys]
                if ids:
                    sources.append(
                        dict(
                            ident=item["id"],
                            created=item["created_at"],
                            fabric=t["fabric"],
                            ids=ids,
                            profiles=item["profiles"],
                        )
                    )
        return dict(
            inventory=generation,
            devices=devices if not body.before else [],
            sources=sources,
            before=page["next_before"],
        )


def source(inv, token, project, body):
    reader = InspectionResults(inv.jobs, project, sensitive=True)
    with authorized(inv.jobs, token):
        payload, _, manifest, _, _ = resolve(reader, token, body.ident)
        if payload["state"]["current"] != body.inventory or (
            body.profile and body.profile not in payload.get("profiles", [])
        ):
            stale()
        if payload.get("fabric_groups"):
            paths = [
                g["result_path"]
                for g in manifest["fabric_results"]
                if g["id"] == body.fabric and g["state"] == "succeeded"
            ]
        else:
            paths = (
                [manifest["result_path"]]
                if payload.get("shared_fabric_id") == body.fabric
                else []
            )
        files = [f for f in manifest["files"] if f["path"] in paths]
        if len(files) != 1:
            stale()
        return dict(artifact=files[0]["id"], generation=files[0]["sha256"])
