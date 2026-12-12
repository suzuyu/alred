"""Current work projection, separate from immutable plan capability."""

import json

from pydantic import BaseModel

from ..operation import OperationError, load_operation_metadata
from .config import WebUIError


class PlanStatusReply(BaseModel):
    state: str
    lifecycle: str | None = None
    plan_job: str | None = None


def current(jobs, db, actor, ident, *, withdrawn=None):
    from .overlay_operations import OverlayOperations
    from .project_inventory import ProjectInventory

    service = OverlayOperations(ProjectInventory(jobs.iam, jobs), jobs)
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    unknown = dict(state="unavailable", lifecycle=None, plan_job=None)
    if not row:
        return unknown
    payload = json.loads(row["payload"])
    if payload.get("kind") != "overlay-plan" or not jobs.readable(
        db, actor["user_id"], payload
    ):
        return unknown
    if withdrawn is None:
        withdrawn = jobs.overlay_withdrawn(db, actor, ident)
    if withdrawn:
        return dict(state="cancelled", lifecycle="cancelled", plan_job=ident)
    if payload.get("preparation_input"):
        for child in db.execute(
            "SELECT * FROM jobs WHERE project=? AND json_extract(payload,'$.preparation_job')=? ORDER BY created DESC,rowid DESC",
            (row["project"], ident),
        ):
            p = json.loads(child["payload"])
            if p.get("kind") != "overlay-plan":
                continue
            # Do not substitute an older successful plan after authorization loss.
            if not jobs.readable(db, actor["user_id"], p):
                return unknown
            if jobs.overlay_withdrawn(db, actor, child["id"]):
                continue
            row, payload = child, p
            break
    if row["state"] != "succeeded":
        return dict(state="plan_" + row["state"], lifecycle=None, plan_job=row["id"])
    try:
        _, _, _, ws = service.resolve(db, actor, row["id"])
        spec = load_operation_metadata(ws.operation_root)["spec"]
        return dict(
            state="cancelled"
            if spec["lifecycle"] == "cancelled"
            else spec["workflow_state"]
            or ("PLANNED" if payload.get("preparation_input") else "unavailable"),
            lifecycle=spec["lifecycle"],
            plan_job=row["id"],
        )
    except (OperationError, WebUIError, OSError):
        return unknown
