"""Scoped approval inbox and immutable plan request fingerprints."""

import json
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from ..collection_catalog import encoded, sha
from ..operation import OperationError
from .config import WebUIError
from .overlay_operations import OverlayOperations
from . import overlay_advance
from .work_policy import effective


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern=r"^(request|rework)$")
    current_password: SecretStr = Field(min_length=1, max_length=4096)
    reason: str = Field(min_length=1, max_length=500)


def record(db, ident):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-request:" + ident,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def presentation(db, actor, row, payload, jobs, *, can_rework=False, restricted=False):
    """Scoped presentation metadata; callers must authorize the plan reader."""
    requested = record(db, row['id'])
    own = actor['user_id'] == row['actor']
    return dict(
        approval_request={key: requested[key] for key in ('state', 'actor_name', 'reason', 'at')} if requested else None,
        is_plan_creator=own,
        can_rework_request=bool(can_rework and (requested or {}).get('state') == 'requested'),
        can_request_approval=bool(not restricted and own and (requested or {}).get('state') != 'requested'
                                  and jobs.permitted(db, actor['user_id'], payload)),
    )


def submit(inventory, jobs, token, ident, body, ip):
    service = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        _, job = jobs.access(db, token, ident)
        uses_candidate = bool(json.loads(job["payload"]).get("allocation_candidate"))
    if uses_candidate and body.action == "request":
        from .vlan_submission import submit as allocated_submit
        return allocated_submit(service, token, ident, body, ip)

    def operation(db, actor):
        _, candidate = jobs.access(db, token, ident)
        preparation = bool(json.loads(candidate["payload"]).get("preparation_input"))
        if preparation:
            row, payload, result, ws = overlay_advance.context(
                service, db, actor, ident
            )
        else:
            row, payload, result, ws = service.resolve(db, actor, ident)
        if body.action == "rework":
            service.authorized(db, actor, row, payload)
        elif actor["user_id"] != row["actor"] or not jobs.permitted(
            db, actor["user_id"], payload
        ):
            raise WebUIError(
                "WEBUI_IAM_FORBIDDEN", "計画作成者が承認を申請してください。", 403
            )
        if body.action == "request":
            from .inspection_maintenance import require_overlay
            require_overlay(inventory, db, payload)
        from ..operation import load_operation_metadata

        state = load_operation_metadata(ws.operation_root)["spec"]["workflow_state"]
        if state not in {None, "planned", "plan_ready"}:
            raise WebUIError(
                "WEBUI_OVERLAY_OPERATION",
                "未承認の計画だけ申請・差し戻しできます。",
                409,
            )
        if not preparation:
            service.pinned(ident, payload, result, ws)
        scopes, _ = jobs.iam._graph(db, actor["user_id"])
        value = dict(
            state="requested" if body.action == "request" else "rework",
            actor=actor["user_id"],
            actor_name=actor["username"],
            reason=body.reason,
            at=jobs.store.clock(),
            plan_hash=sha(encoded(result)),
            work_policy=effective(db, scopes, payload["scope_id"]),
        )
        db.execute(
            "INSERT OR REPLACE INTO metadata VALUES (?,?)",
            ("overlay-request:" + ident, json.dumps(value)),
        )
        return value, dict(
            plan_job=ident, state=value["state"], plan_hash=value["plan_hash"]
        )

    return jobs.store._admin_mutation(
        token,
        body.current_password.get_secret_value(),
        body.reason,
        ip,
        "overlay.request." + body.action,
        operation,
        authorize=lambda db, t, a: jobs.store._session(db, t),
    )


def inbox(inventory, jobs, token, project, scope, mode, before=None):
    service = OverlayOperations(inventory, jobs)
    listing = jobs.listing(
        token, project=project, scope=scope, kind="overlay-plan", before=before
    )
    selected = []
    for item in listing["items"]:
        # The authorized listing already resolved the latest child Operation.
        # Terminal work cannot enter either inbox, even after approval expiry.
        terminal = item["overlay_work_status"]["state"] in {
            "completed", "rollback_closed", "cancelled"
        }
        if mode != "plans" and terminal:
            continue
        with jobs.store.read_snapshot() as db:
            requested = record(db, item["id"])
        if mode == "approve" and (requested or {}).get("state") != "requested":
            continue
        summary = dict(
            item,
            request=requested,
            approval_state=(requested or {}).get("state", "unrequested"),
        )
        if item["state"] != "succeeded" or item.get("overlay_withdrawn"):
            if mode == "plans":
                summary["approval_state"] = (
                    "withdrawn" if item.get("overlay_withdrawn") else "unavailable"
                )
                selected.append(summary)
            continue
        if terminal:
            # The plans tab reports workflow state. Opening the detail still
            # validates closure evidence, which can contain large snapshots.
            selected.append(dict(summary, approval_state="closed"))
            continue
        try:
            value = service.view(token, item["id"], 24)
        except (WebUIError, OperationError) as error:
            if isinstance(error, WebUIError) and error.status >= 500:
                raise
            if isinstance(error, WebUIError) and error.status in {401, 403}:
                continue
            if mode == "plans":
                selected.append(
                    dict(summary, approval_state="unavailable", reason=str(error))
                )
            continue
        if mode == "plans":
            selected.append(
                dict(
                    summary,
                    approval_state="closed"
                    if value.get("linked_execution")
                    or value.get("state")
                    in {"completed", "rollback_closed", "cancelled"}
                    else "approved"
                    if value["approval_valid"]
                    else "approval_invalid"
                    if value.get("approval")
                    else summary["approval_state"],
                    reason=value.get("maintenance_notice") or value["blocked_reason"],
                )
            )
            continue
        if value.get("linked_execution") or value.get("state") in {"completed", "rollback_closed", "cancelled"}:
            continue  # Terminal work must not reappear as pending preparation.
        with jobs.store.transaction() as db:
            actor = jobs.access(db, token)
            requested = record(db, item["id"])
            source = db.execute(
                "SELECT payload FROM jobs WHERE id=?", (item["id"],)
            ).fetchone()
            payload = json.loads(source[0])
            root = payload.get("preparation_job") or item["id"]
            started = db.execute(
                "SELECT 1 FROM metadata WHERE key=?", ("overlay-work:" + root,)
            ).fetchone()
            if not started:
                started = db.execute(
                    "SELECT 1 FROM jobs WHERE json_extract(payload,'$.plan_job')=? LIMIT 1",
                    (item["id"],),
                ).fetchone()
            if mode == "approve":
                row = db.execute(
                    "SELECT * FROM jobs WHERE id=?", (item["id"],)
                ).fetchone()
                try:
                    service.authorized(db, actor, row, json.loads(row["payload"]))
                except WebUIError:
                    continue
        if (
            mode == "approve"
            and requested
            and requested["state"] == "requested"
            and not value["approval_valid"]
        ):
            selected.append(
                dict(
                    item,
                    request=requested,
                    can_approve=value["can_approve"],
                    reason=value.get("maintenance_notice") or value["blocked_reason"],
                )
            )
        elif (
            mode == "work"
            and not started
            and value["approval_valid"]
        ):
            selected.append(
                dict(
                    item,
                    request=requested,
                    can_work=value.get("permitted", value.get("can_apply", False)),
                    reason=value.get("maintenance_notice") or value["blocked_reason"],
                )
            )
    return dict(items=selected, next_before=listing["next_before"])


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    from fastapi import Request

    @app.post("/api/v1/jobs/{ident}/overlay-request")
    def post(ident: str, body: Body, request: Request):
        session(request)
        return management_reply(
            submit(inventory, jobs, token(request), ident, body, peer(request))
        )

    @app.get("/api/v1/overlay-requests")
    def get(
        request: Request,
        project_id: str,
        scope_id: str,
        mode: str = "approve",
        before: int | None = None,
    ):
        if mode not in {"plans", "approve", "work"}:
            raise WebUIError(
                "WEBUI_INPUT", "計画・承認または作業を選択してください。", 422
            )
        return inbox(
            inventory, jobs, token(request), project_id, scope_id, mode, before
        )
