"""Explicit recovery reservation and inverse-only approval for completed work."""

import json
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from ..approval import ApprovalError, build_approval_summary, create_rollback_approval_record, load_approval_record
from ..operation import OperationLock, OperationError, load_operation_metadata
from ..schema import canonical_sha256
from ..collection_catalog import sha
from ..runtime_locks import LockRoot, LockError
from ..runtime_reservations import Reservations
from .overlay_operations import OverlayOperations, fail
from .after_health_review import authorize_read, idle
from .device_access import reference
from .direct_changes import reservation


STATES = {"completed", "after_completed", "rollback_required", "save_failed"}


def recovery_summary(ws):
    root = ws.operation_root
    original = load_approval_record(root / "approval/approval-record.json")
    return build_approval_summary(ws, plan_path=root / "plan/execution-plan.json",
                                  rollback_plan_path=root / "plan/rollback-plan.json",
                                  **original["constraints"])


def context(ops, db, actor, ident):
    row, payload, result, ws = ops.resolve(db, actor, ident)
    authorize_read(ops, db, actor, payload)
    idle(db, ident)
    if (
        load_operation_metadata(ws.operation_root)["spec"]["workflow_state"]
        not in STATES
    ):
        fail("切り戻し再開が可能な投入済み状態ではありません。")
    ops.pinned(ident, payload, result, ws)
    return row, payload, result, ws


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern="^(renew|reopen)$")
    current_password: SecretStr = Field(min_length=1, max_length=4096)
    reason: str = Field(min_length=1, max_length=500)
    confirmation: str = Field(pattern="^sha256:[a-f0-9]{64}$")
    confirm_change_id: str
    acknowledge_unverified: bool = False


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    from fastapi import Request

    ops = OverlayOperations(inventory, jobs)

    @app.get("/api/v1/jobs/{ident}/overlay-recovery")
    def get(ident: str, request: Request):
        with jobs.store.transaction() as db:
            actor = jobs.access(db, token(request))
            _, payload, _, ws = context(ops, db, actor, ident)
            summary = recovery_summary(ws)
            return dict(
                change_id=ws.change_id,
                scope_id=payload["scope_id"],
                confirmation=canonical_sha256(summary),
                summary=summary,
            )

    @app.post("/api/v1/jobs/{ident}/overlay-recovery")
    def post(ident: str, body: Body, request: Request):
        session(request)

        def operation(db, actor):
            row, payload, result, ws = context(ops, db, actor, ident)
            summary = recovery_summary(ws)
            if (
                body.confirm_change_id != ws.change_id
                or body.confirmation != canonical_sha256(summary)
            ):
                fail("切り戻し対象・固定 Config が変わりました。再確認してください。")
            if body.action == "renew":
                ops.authorized(db, actor, row, payload)
                with OperationLock(ws, "web-rollback-approval") as lock:
                    path = create_rollback_approval_record(
                        ws,
                        summary,
                        lock=lock,
                        approver=dict(
                            user_id=actor["user_id"],
                            username=actor["username"],
                            project_id=row["project"],
                            scope_id=payload["scope_id"],
                            request_id=request.state.request_id,
                        ),
                        confirmed_summary_sha256=body.confirmation,
                        acknowledge_unverified=body.acknowledge_unverified,
                        now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
                    )
                raw = path.read_bytes()
                record = json.loads(raw)
                saved = dict(
                    path=str(path),
                    sha256=sha(raw),
                    size=len(raw),
                    approver=actor["user_id"],
                    approval_id=record["approval_id"],
                    expires_at=record["expires_at"],
                    purpose="rollback_only",
                    confirmation=body.confirmation,
                )
                db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                    ("overlay-approval:" + ident, json.dumps(saved)),
                )
                return dict(renewed=True), dict(plan_job=ident, receipt=saved)
            if not jobs.permitted(
                db,
                actor["user_id"],
                {**payload, "kind": "managed-change", "mutation": True},
            ):
                fail("切り戻し対象の変更権限が必要です。", 403)
            receipt = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
            ).fetchone()
            # Recovery approval validates independently of the released forward lease.
            if not receipt or json.loads(receipt[0]).get("purpose") != "rollback_only":
                fail(
                    "切り戻し専用の再承認を依頼してください。通常の投入承認は再利用しません。"
                )
            ops.validated_approval(
                db, ident, row, payload, result, ws, json.loads(receipt[0])
            )
            access = reference(db, actor, row["project"])
            held = reservation(db, access)
            if held["scope"] != payload["scope_id"]:
                fail("切り戻しと同じ Fabric の変更予約を取得してください。")
            work_id = payload.get("preparation_job") or ident
            old = db.execute(
                "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + work_id,)
            ).fetchone()
            runtime = Reservations(LockRoot(held["root"]))
            if old and json.loads(old[0])["id"] != held["id"]:
                previous = json.loads(old[0])
                entry = next(
                    (
                        r
                        for r in Reservations(LockRoot(previous["root"])).listing()
                        if r["id"] == previous["id"]
                    ),
                    None,
                )
                if entry and (entry["active"] or entry["busy"]):
                    fail("元の作業予約を安全に返却してから再開してください。")
            runtime.pin_work(held["id"], held["capability"], str(ws.operation_root))
            work = dict(
                held,
                actor=actor["user_id"],
                access_key=access,
                lease_schema=2,
                recovery=True,
                started_at=datetime.fromtimestamp(
                    jobs.store.clock(), timezone.utc
                ).isoformat(),
            )
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                ("overlay-work:" + work_id, json.dumps(work)),
            )
            return dict(reopened=True), dict(plan_job=ident, generation=held["id"])

        try:
            return management_reply(
                jobs.store._admin_mutation(
                    token(request),
                    body.current_password.get_secret_value(),
                    body.reason,
                    peer(request),
                    "overlay.recovery." + body.action,
                    operation,
                    authorize=lambda db, t, a: jobs.store._session(db, t),
                )
            )
        except (ApprovalError, OperationError, LockError) as exc:
            fail(str(exc) + " [" + exc.code + "]")
