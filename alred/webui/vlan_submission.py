"""Two-store approval submission: reserve first, publish inbox only after bind."""

import json
from time import sleep
from ..desired_state import DesiredError
from ..vlan_allocation import VlanAllocations
from ..vlan_submission import attach
from ..project import load_text
from ..resource_allocation import AllocationError
from .config import WebUIError
from .reference_access import authorized
from .resource_allocation import Allocations
from .iam import roles_for
from .store import token_hash
from .work_policy import effective
from . import overlay_advance


def submit(service, token, ident, body, ip):
    jobs = service.jobs
    # Reauthentication commits failed-login counters even if later validation fails.
    with jobs.store.hashing(), jobs.store.transaction() as db:
        actor = jobs.access(db, token, ident)[0]
        verified = jobs.store.authenticate(
            db, actor["username"], body.current_password.get_secret_value(), ip
        )
    if not verified:
        raise WebUIError(
            "WEBUI_LOGIN_FAILED",
            "ログイン中のご自身のパスワードを確認してください。",
            401,
        )
    with authorized(jobs, token) as auth:
        with jobs.store.transaction() as db:
            actor = auth.check(db)
            source = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            initial = json.loads(source["payload"])
            if initial.get("preparation_input"):
                row, payload, result, workspace = overlay_advance.context(
                    service, db, actor, ident
                )
            else:
                row, payload, result, workspace = service.resolve(db, actor, ident)
            if row["actor"] != actor["user_id"] or not jobs.permitted(
                db, actor["user_id"], payload
            ):
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "計画作成者が承認を申請してください。", 403
                )
            from .inspection_maintenance import require_overlay
            require_overlay(service.inventory, db, payload)
            scopes, grants = jobs.iam._graph(db, actor["user_id"])
            roles = roles_for(scopes, grants, payload["scope_id"])
            policy = effective(db, scopes, payload["scope_id"])
            prior_raw = row["payload"]
        if not initial.get("preparation_input"):
            # Artifact hashes may cover a whole Fabric's Before. The commit
            # guard rechecks authorization and attach locks the operation.
            service.pinned(ident, payload, result, workspace)
        from .desired_state import DesiredAPI

        api = VlanAllocations(
            payload["project_root"],
            guard=lambda: DesiredAPI(service.inventory, jobs).guard(auth),
        )
        candidate = payload["allocation_candidate"]
        try:
            attach_fn = attach
            kwargs = dict(document=load_text(payload["desired"]))
            if payload.get("desired_candidate_id"):
                from ..vlan_desired_submission import attach as attach_desired

                attach_fn = attach_desired
                kwargs = dict(candidate_id=payload["desired_candidate_id"])
            for delay in (0.05, 0.15, None):
                try:
                    binding = attach_fn(
                        api,
                        workspace,
                        candidate,
                        Allocations.observed(api.project.root),
                        request_id="web-" + ident,
                        actor="web:" + actor["user_id"],
                        reason=body.reason,
                        roles=roles,
                        **kwargs,
                    )
                    break
                except DesiredError as exc:
                    if exc.code != "DESIRED_BUSY":
                        raise
                    if delay is None:
                        raise DesiredError(
                            "DESIRED_BUSY",
                            "別の管理操作と競合し、承認申請を確定できませんでした。"
                            "同じ計画で再度申請してください。確保済みの予約があれば引き継ぎます。",
                        ) from exc
                # No DB or Operation lock is held here. A partial reservation
                # is resumed by the same submission ID. No device I/O occurs.
                sleep(delay)
        except AllocationError as exc:
            raise WebUIError(
                exc.code, str(exc), 403 if exc.code == "ALLOCATION_FORBIDDEN" else 409
            ) from exc
        # No expensive resolution/Config read occurs while holding this writer.
        with jobs.store.transaction() as db:
            auth.check(db)
            latest = db.execute(
                "SELECT payload FROM jobs WHERE id=?", (ident,)
            ).fetchone()
            if latest[0] != prior_raw:
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "計画の関連が変わりました。状態を更新してください。",
                    409,
                )
            require_overlay(service.inventory, db, payload)
            payload["allocation"] = binding
            value = dict(
                state="requested",
                actor=actor["user_id"],
                actor_name=actor["username"],
                reason=body.reason,
                at=jobs.store.clock(),
                plan_hash=binding["plan_hash"],
                work_policy=policy,
                allocation_submission="web-" + ident,
            )
            db.execute(
                "UPDATE jobs SET payload=? WHERE id=?", (json.dumps(payload), ident)
            )
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES(?,?)",
                ("overlay-request:" + ident, json.dumps(value)),
            )
            jobs.store.audit(
                db, actor["user_id"], "overlay.request.request", "success", ident
            )
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
            new_token = jobs.store.new_session(db, verified)
            from .device_access import carry

            carry(db, actor, new_token)
        # The original token was deliberately rotated after the durable publication.
        auth.token = new_token
        return new_token, value


def require_submission(payload):
    """No approval bypass via direct endpoint while resources are unreserved."""
    if payload.get("allocation_candidate"):
        if not payload.get("allocation"):
            raise WebUIError(
                "ALLOCATION_STATE",
                "未予約の計画です。承認申請で資源を確保してから承認してください。",
                409,
            )
        api = VlanAllocations(payload["project_root"])
        state = api.ledger.snapshot()
        row = api.ledger._row(state, payload["allocation"]["id"])
        entry = state.get("allocation_submissions", {}).get(row.get("submission_ref"))
        if (
            not entry
            or entry["state"] != "submitted"
            or row["state"]
            != ("reserved" if payload.get("desired_candidate_id") else "bound")
        ):
            raise WebUIError(
                "ALLOCATION_STATE", "申請と資源予約の関連確定を確認してください。", 409
            )
