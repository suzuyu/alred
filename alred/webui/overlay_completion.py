"""Current IAM and reservation guards for apply completion without save."""

import json
from datetime import datetime, timezone
from ..desired_state import DesiredError
from ..operation import OperationLock, OperationError
from ..runtime_locks import LockRoot
from ..runtime_reservations import Reservations
from ..work_completion import complete_without_save
from .overlay_operations import OverlayOperations, fail
from .after_health_review import authorize_read, idle, validate_for_save


def close(inventory, jobs, token, ident, *, reason="保存せず終了", allow_warn=False):
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        return _close(
            inventory, jobs, db, actor, ident, reason=reason, allow_warn=allow_warn
        )


def _close(inventory, jobs, db, actor, ident, *, reason, allow_warn=False):
    try:
        return _close_checked(
            inventory, jobs, db, actor, ident, reason=reason, allow_warn=allow_warn
        )
    except (OperationError, DesiredError) as exc:
        fail(str(exc) + " [" + exc.code + "]")


def _close_checked(inventory, jobs, db, actor, ident, *, reason, allow_warn=False):
    ops = OverlayOperations(inventory, jobs)
    row, payload, result, ws = ops.resolve(db, actor, ident)
    from .auto_dispatch import require_control
    require_control(db, payload.get("preparation_job") or ident)
    authorize_read(ops, db, actor, payload)
    idle(db, ident)
    if not jobs.permitted(
        db, actor["user_id"], {**payload, "kind": "managed-change", "mutation": True}
    ):
        fail("作業対象の変更権限が必要です。", 403)
    work_id = payload.get("preparation_job") or ident
    work = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + work_id,)
    ).fetchone()
    if work:
        reserved = json.loads(work[0])
        if reserved["actor"] != actor["user_id"]:
            fail("作業担当者が終了してください。", 403)
    else:
        from .device_access import reference
        from .direct_changes import reservation

        reserved = reservation(db, reference(db, actor, row["project"]))
        if reserved["scope"] != payload["scope_id"]:
            fail("作業と同じ Fabric の変更予約が必要です。")
    from ..after_health_review import review
    from ..lab_src_foundation import current_proof
    from ..lab_route_closure import after_proof
    with OperationLock(ws, "web-complete-without-save") as lock:
        ops.pinned(ident, payload, result, ws)
        stage_proof = current_proof(ws) or after_proof(ws)
        if stage_proof is not None:
            ops.authorized_accept(db, actor, row, payload)
            Reservations(LockRoot(reserved["root"])).check(reserved["capability"])
        if (
            stage_proof is None and review(ws, enforce_state=False)["health"]["result"] in {"FAIL", "WARN"}
            and not allow_warn
        ):
            validate_for_save(ops, db, row, payload, ws)
        record = complete_without_save(
            ws,
            actor=actor["user_id"],
            reason=reason,
            now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
            lock=lock,
            allow_warn=allow_warn,
            **({"lab_proof": stage_proof} if stage_proof is not None else {}),
        )
    root = Reservations(LockRoot(reserved["root"]))
    item = next(x for x in root.listing() if x["id"] == reserved["id"])
    root.update(item["id"], reserved["capability"], item["version"], action="release")
    jobs.store.audit(
        db, actor["user_id"], "overlay.complete.without-save", "success", ident
    )
    return record


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    from fastapi import Request
    from pydantic import BaseModel, ConfigDict, Field, SecretStr

    class Body(BaseModel):
        model_config = ConfigDict(extra="forbid")
        current_password: SecretStr = Field(min_length=1, max_length=4096)
        reason: str = Field(min_length=1, max_length=500)
        acknowledged: bool = False

    @app.post("/api/v1/jobs/{ident}/overlay-complete-without-save")
    def post(ident: str, body: Body, request: Request):
        session(request)
        if not body.acknowledged:
            fail("設定保存せず終了することを確認してください。", 422)
        # Reauthenticate first, then use the fresh session for the common gate.
        changed = jobs.store._admin_mutation(
            token(request),
            body.current_password.get_secret_value(),
            body.reason,
            peer(request),
            "overlay.complete.confirm",
            lambda db, actor: (
                _close(inventory, jobs, db, actor, ident, reason=body.reason),
                dict(plan_job=ident),
            ),
            authorize=lambda db, t, a: jobs.store._session(db, t),
        )
        return management_reply(changed)
