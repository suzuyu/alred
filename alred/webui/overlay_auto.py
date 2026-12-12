"""Server-owned approved workflow. Reuses existing previews, jobs and executors."""

import json
import secrets
import hashlib
from copy import deepcopy
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from ..collection_catalog import encoded, sha
from ..operation import atomic_write_bytes
from ..runtime_locks import identity
from .config import WebUIError
from .overlay_operations import OverlayOperations, fail
from .project_inventory import ProjectInventory
from . import overlay_advance
from .auto_dispatch import children


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    preview_confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    username: str = Field(min_length=1, max_length=128)
    ssh_port: int = Field(default=22, ge=1, le=65535)
    password: SecretStr = Field(min_length=1, max_length=4096)
    enable_secret: SecretStr = Field(default=SecretStr(""), max_length=4096)
    current_password: SecretStr = Field(min_length=1, max_length=4096)
    reason: str = Field(min_length=1, max_length=500)
    save_on_success: bool = False
    acknowledge_automatic: bool = False
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


def work_context(ops, db, actor, ident):
    """Keep the existing preparation flow and admit sealed route execution plans."""
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if row and json.loads(row["payload"]).get("preparation_input"):
        return overlay_advance.context(ops, db, actor, ident)
    row, payload, result, workspace = ops.resolve(db, actor, ident)
    if (
        not payload.get("desired_candidate_id")
        or not payload.get("forwarding_request")
        or payload.get("preparation_job")
    ):
        fail(
            "承認済みの準備計画、または FIB 条件を固定したルートリーク実行計画を選択してください。"
        )
    from ..desired_result import _document, pinned_forwarding_verification
    from ..schema import canonical_sha256

    root = workspace.operation_root
    candidate = _document(root, "plan/desired_candidate.json")
    pinned_forwarding_verification(workspace, candidate)
    plan = _document(root, "plan/execution-plan.json")
    entry = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
    ).fetchone()
    receipt = json.loads(entry[0]) if entry else None
    approval = ops.validated_approval(
        db, ident, row, payload, result, workspace, receipt
    )
    baseline = dict(
        devices=sorted(plan["devices"]),
        constraints=approval.get("constraints", {}),
        execution_sha256=canonical_sha256(plan),
        approval_sha256=receipt["sha256"],
    )
    return row, payload, baseline, workspace


def start_route_work(ops, token, ident):
    """Bind the already-approved reservation; never create/replan/reapprove here."""
    from .device_access import reference
    from .direct_changes import reservation
    from ..runtime_locks import LockRoot
    from ..runtime_reservations import Reservations
    from ..runtime_dispatch import execution, require_planning_reservation
    from ..desired_result import _document

    with ops.store.transaction() as db:
        actor = ops.jobs.access(db, token)
        _, payload, _, workspace = work_context(ops, db, actor, ident)
        saved = reservation(db, reference(db, actor, payload["project"]))
    if saved["scope"] != payload["scope_id"]:
        fail("計画と同じ Fabric の変更予約が必要です。")
    root = LockRoot(saved["root"])
    reservations = Reservations(root)
    actual = reservations.check(saved["capability"])
    evidence = _document(workspace.operation_root, "plan/desired_review.json")[
        "planning_reservation"
    ]
    with execution(
        root, saved["capability"], actual["resources"], str(workspace.operation_root)
    ):
        require_planning_reservation(evidence, workspace.operation_root)
    reservations.pin_work(
        saved["id"], saved["capability"], str(workspace.operation_root)
    )


def saved_before(db, ident):
    from .overlay_workspace import requires_new_before

    row = db.execute(
        "SELECT * FROM jobs WHERE json_extract(payload,'$.overlay_work')=? AND json_extract(payload,'$.purpose')='before' ORDER BY created DESC,rowid DESC LIMIT 1",
        (ident,),
    ).fetchone()
    return row if row and not requires_new_before(db, ident, row["id"]) else None


def description(inventory, jobs, token, ident):
    ops = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        row, source, baseline, _ = work_context(ops, db, actor, ident)
        latest = db.execute(
            "SELECT id FROM jobs WHERE json_extract(payload,'$.preparation_job')=? AND state='succeeded' ORDER BY created DESC,rowid DESC",
            (ident,),
        ).fetchall()
        active = next(
            (r["id"] for r in latest if not jobs.overlay_withdrawn(db, actor, r["id"])),
            None,
        )
        if not source.get("preparation_input"):
            active = ident
        previous = saved_before(db, ident) if not active else None
        if previous:
            jobs.access(db, token, previous["id"])
    selected = inventory.read(token, row["project"], source["scope_id"])
    targets = sorted(
        r["hostname"] for r in selected["rows"] if r["device_type"] == "nxos"
    )
    if active:
        execution = ops.view(token, active)
        targets = sorted(execution["before"]["hosts"])
    elif previous:
        targets = sorted(r["hostname"] for r in json.loads(previous["payload"])["rows"])
    value = dict(
        work=ident,
        plan_job=active,
        scope_id=source["scope_id"],
        targets=sorted(baseline["devices"]),
        before_targets=targets,
        before_job=previous["id"] if previous else None,
        requires_before=active is None and previous is None,
    )
    return dict(value, confirmation=sha(encoded(value)))


def require_idle_work(db, ident):
    """Reject unresolved children, including those of older execution plans."""
    if db.execute(
        """SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested','unknown')
        AND (json_extract(payload,'$.overlay_work')=?
             OR json_extract(payload,'$.preparation_job')=?
             OR json_extract(payload,'$.plan_job')=?
             OR json_extract(payload,'$.plan_job') IN
                (SELECT id FROM jobs WHERE json_extract(payload,'$.preparation_job')=?))""",
        (ident, ident, ident, ident),
    ).fetchone():
        fail(
            "同じ作業の工程が実行中または結果不明です。状態確認を完了してから自動実行を再開してください。"
        )


def start(inventory, jobs, token, ident, body, ip):
    ops = OverlayOperations(inventory, jobs)
    described = description(inventory, jobs, token, ident)

    def operation(db, actor):
        row, payload, baseline, ws = work_context(ops, db, actor, ident)
        reference_id = payload.get("reference", {}).get("id")
        reference_row = (
            db.execute(
                "SELECT payload FROM jobs WHERE id=?", (reference_id,)
            ).fetchone()
            if reference_id
            else None
        )
        if reference_row and json.loads(reference_row[0]).get("bastion"):
            fail(
                "踏み台経由の自動実行は未対応です。同じ固定経路を指定して手動工程で実行してください。"
            )
        latest = db.execute(
            "SELECT id FROM jobs WHERE json_extract(payload,'$.preparation_job')=? AND state='succeeded' ORDER BY created DESC,rowid DESC",
            (ident,),
        ).fetchall()
        execution = None
        for item in latest:
            if not jobs.overlay_withdrawn(db, actor, item["id"]):
                execution = ops.resolve(db, actor, item["id"])[3]
                break
        if payload.get("preparation_input"):
            overlay_advance.validated(
                ops, db, actor, ident, execution_workspace=execution
            )
        if not body.acknowledge_automatic:
            fail("承認済み計画の自動実行を明示確認してください。", 422)
        if not jobs.permitted(
            db, actor["user_id"], {**payload, "kind": "overlay-auto", "mutation": True}
        ):
            fail("設定対象の変更・正常性収集・機密情報閲覧権限が必要です。", 403)
        old = db.execute(
            "SELECT * FROM jobs WHERE actor=? AND request_key=? AND project=?",
            (actor["user_id"], body.request_key, row["project"]),
        ).fetchone()
        request_hash = sha(
            encoded(
                dict(
                    work=ident,
                    preview_confirmation=body.preview_confirmation,
                    username=body.username,
                    ssh_port=body.ssh_port,
                    save_on_success=body.save_on_success,
                )
            )
        )
        if old:
            if old["request_hash"] != request_hash:
                fail("同じ受付キーの入力が変わりました。")
            return jobs.public(old), dict(repeated=True)
        from .inspection_maintenance import require_overlay
        require_overlay(inventory, db, payload, apply=True)
        if body.preview_confirmation != described["confirmation"]:
            fail("自動実行の対象・工程が変わりました。対象一覧を再確認してください。")
        active_id = next(
            (
                item["id"]
                for item in latest
                if not jobs.overlay_withdrawn(db, actor, item["id"])
            ),
            None,
        )
        if not payload.get("preparation_input"):
            active_id = ident
        if active_id != described["plan_job"]:
            fail("確認後に実行計画が変わりました。対象一覧を再確認してください。")
        previous = saved_before(db, ident) if not active_id else None
        if (previous["id"] if previous else None) != described["before_job"]:
            fail("確認後に Before が変わりました。対象一覧を再確認してください。")
        if db.execute(
            "SELECT 1 FROM jobs WHERE json_extract(payload,'$.auto_work')=? AND state IN ('queued','running','cancel_requested','unknown')",
            (ident,),
        ).fetchone():
            fail("この作業の自動実行が進行中または結果不明です。状態確認してください。")
        require_idle_work(db, ident)
        from .device_access import reference
        from .direct_changes import reservation

        key = reference(db, actor, row["project"])
        reserved = reservation(db, key)
        if reserved["scope"] != payload["scope_id"]:
            fail("同じ Fabric の変更予約を取得してください。")
        if body.save_on_success and not baseline.get("constraints", {}).get(
            "save_on_success", True
        ):
            fail("承認で設定保存が許可されていません。")
        ident_auto = secrets.token_hex(16)
        now = jobs.store.clock()
        fixed = deepcopy(payload)
        fixed.update(
            kind="overlay-auto",
            input_source="device",
            owner=actor["user_id"],
            auto_work=ident,
            mutation=True,
            access_key=key,
            auto_generation=reserved["id"],
            auto_before_targets=described["before_targets"],
            auto_before_job=described["before_job"],
            auto_plan_hash=sha(encoded(baseline)),
            username=body.username,
            ssh_port=body.ssh_port,
            save_on_success=body.save_on_success,
        )
        _, registered = inventory.registered(db, row["project"])
        bindings = inventory.bindings(db, row["project"])
        fabric_id = next(
            k
            for (kind, k), scope in bindings.items()
            if kind == "fabric" and scope == payload["scope_id"]
        )
        fixed["storage_root"] = str(
            registered.path("fabrics/" + fabric_id) / "operations/webui"
        )
        from pathlib import Path
        from .config import private_directory

        # Older direct jobs created this application-owned parent via mkdir's
        # parents=True (0755). Tighten only this registered Fabric job root;
        # never relax permissions or follow a symlink to a different directory.
        import os
        import stat

        storage = Path(fixed["storage_root"])
        if any(p.is_symlink() for p in [storage, *storage.parents]):
            fail("自動実行の保存先に symbolic link は使用できません。")
        storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(storage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid():
                fail("自動実行の保存先所有者を確認してください。")
            os.fchmod(fd, stat.S_IMODE(info.st_mode) & ~0o077)
        finally:
            os.close(fd)
        private_directory(storage)
        fixed["auto_receipt"] = baseline.get("created_at")
        fixed.pop("preparation_job", None)
        db.execute(
            "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
            (
                ident_auto,
                actor["user_id"],
                row["project"],
                body.request_key,
                request_hash,
                json.dumps(fixed),
                now,
                now,
            ),
        )
        jobs.credentials.put(
            ident_auto,
            dict(
                username=body.username,
                password=body.password.get_secret_value(),
                enable_secret=body.enable_secret.get_secret_value(),
            ),
        )
        return jobs.public(
            db.execute("SELECT * FROM jobs WHERE id=?", (ident_auto,)).fetchone()
        ), dict(work=ident, job=ident_auto, save_on_success=body.save_on_success)

    with jobs.credentials.mutex:
        return jobs.store._admin_mutation(
            token,
            body.current_password.get_secret_value(),
            body.reason,
            ip,
            "overlay.auto.start",
            operation,
            authorize=lambda db, t, a: jobs.store._session(db, t),
        )


def _worker_session_activity(store, token):
    next_update = 0

    def record(db):
        nonlocal next_update
        now = store.clock()
        if now >= next_update:
            # Record work only for a valid private session. A child already in
            # flight keeps its normal cancellation and device-access checks.
            # The parent revalidates this session before its next action.
            store._session(db, token, activity=True)
            next_update = now + 300

    return record


def child_run(jobs, token, job, credentials, check):
    from .job_worker import run_worker

    ident = job["id"]
    claim = secrets.token_hex(32)
    with jobs.store.transaction() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if row["state"] != "queued" or not jobs.eligible(db, row):
            fail("子工程の権限・状態が変わりました。")
        db.execute(
            "UPDATE jobs SET claim_hash=?,manager=? WHERE id=?",
            (hashlib.sha256(claim.encode()).hexdigest(), json.dumps(identity()), ident),
        )
        jobs.transition(db, row, "running")
    check()
    try:
        run_worker(jobs, ident, claim, credentials=dict(credentials),
                   on_activity=_worker_session_activity(jobs.store, token))
    finally:
        with jobs.credentials.mutex:
            jobs.credentials.items.pop(ident, None)
    check()
    value = jobs.detail(token, ident)
    if value["state"] != "succeeded":
        raise WebUIError(
            "WEBUI_OVERLAY_AUTO_PAUSED",
            f"工程 Job {ident} は {value['state']} です。状態を確認してください。",
            409,
        )
    return value


def execute(jobs, folder, payload, check, credentials):
    from .store import token_hash
    from .device_access import reference

    inventory = ProjectInventory(jobs.iam, jobs)
    ops = OverlayOperations(inventory, jobs)
    if not credentials or not credentials.get("password"):
        fail("機器認証情報が失効しました。入力し直してください。")
    with jobs.store.transaction() as db:
        user = db.execute(
            "SELECT * FROM users WHERE id=?", (payload["owner"],)
        ).fetchone()
        if not user or jobs.store.account_info(user)["statuses"] != ["active"]:
            fail("作業者のアカウントが無効です。", 403)
        token = jobs.store.new_session(db, user)
        actor = jobs.access(db, token)
        key = reference(db, actor, payload["project"])
        for prefix in ("", "change-reservation:"):
            old = db.execute(
                "SELECT value FROM metadata WHERE key=?",
                (prefix + payload["access_key"],),
            ).fetchone()
            if not old:
                fail("変更予約・機器アクセスを確認してください。")
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)", (prefix + key, old[0])
            )
    progress = dict(
        schema_version=1,
        work=payload["auto_work"],
        state="running",
        stage="before",
        jobs=[],
        saved=False,
    )

    def persist():
        atomic_write_bytes(folder, folder / "auto-progress.json", encoded(progress))

    def run(service, body, submit_type, **extra):
        check()
        preview = service.prepare(token, payload["project"], body)
        # DeviceCollection returns a tuple, fixed inputs already bound to IAM.
        confirmation = (
            preview[2] if isinstance(preview, tuple) else preview["confirmation"]
        )
        arguments = (
            body.model_dump()
            | dict(confirmation=confirmation, request_key=secrets.token_hex(16))
            | extra
        )
        submitted = submit_type.model_validate(
            {k: v for k, v in arguments.items() if k in submit_type.model_fields}
        )
        job = (
            service.submit(token, payload["project"], submitted)
            if hasattr(service, "submit")
            else service.enqueue(token, payload["project"], submitted)
        )
        progress["jobs"].append(dict(id=job["id"], stage=progress["stage"]))
        persist()
        return child_run(jobs, token, job, credentials, check)

    try:
        with children(folder.name):
            check()
            with jobs.store.transaction() as db:
                row, source, baseline, ws = work_context(
                    ops, db, actor, payload["auto_work"]
                )
                from .inspection_maintenance import require_overlay
                require_overlay(inventory, db, source, apply=True)
                if sha(encoded(baseline)) != payload["auto_plan_hash"]:
                    fail("自動実行を確認した計画が変わりました。")
                from .direct_changes import reservation

                if reservation(db, key)["id"] != payload["auto_generation"]:
                    fail("予約世代が変わりました。Before から確認してください。")
            if source.get("preparation_input"):
                overlay_advance.start_work(ops, token, payload["auto_work"])
            else:
                start_route_work(ops, token, payload["auto_work"])
            from .overlay_workspace import view as workspace_view

            work = workspace_view(inventory, jobs, token, payload["auto_work"])
            with jobs.store.transaction() as db:
                require_idle_work(db, payload["auto_work"])
            active_plans = [
                r
                for r in work["plans"]
                if r["state"] == "succeeded" and not r.get("withdrawn")
            ]
            if not active_plans:
                from .app import (
                    DeviceCollectionBody,
                    DeviceCollectionSubmit,
                    OverlayPlanBody,
                    CollectionExportJobBody,
                )
                from .device_collection import DeviceCollection
                from .overlay_plans import OverlayPlans
                from .overlay_replan import reply as handoff
                import yaml

                collector = DeviceCollection(inventory, jobs)
                body = DeviceCollectionBody(
                    scope_id=payload["scope_id"],
                    purpose="before",
                    targets=payload["auto_before_targets"],
                    profiles=["network-baseline-nxos", "nxos-overlay"],
                    username=credentials["username"],
                    ssh_port=payload["ssh_port"],
                    access_mode="read",
                    overlay_work=payload["auto_work"],
                    observation={"mode": "full"},
                )
                previous = work.get("before", [])
                selected_before = (
                    previous[-1]["id"]
                    if previous and not work.get("before_refresh_required")
                    else None
                )
                if selected_before != payload.get("auto_before_job"):
                    fail(
                        "確認した Before が変わりました。対象と収集結果を再確認してください。"
                    )
                if previous and not work.get("before_refresh_required"):
                    if previous[-1]["state"] != "succeeded":
                        fail(
                            "Before の収集が完了していません。工程 1 で再収集してください。"
                        )
                    before = jobs.detail(token, previous[-1]["id"])
                else:
                    before = run(
                        collector,
                        body,
                        DeviceCollectionSubmit,
                        password=credentials["password"],
                        enable_secret=credentials.get("enable_secret", ""),
                    )
                assessment = before["result"].get("summary", {}).get("assessment")
                from .auto_warn import before_allowed

                if assessment != "PASS" and not (
                    assessment == "WARN"
                    and before_allowed(
                        inventory, jobs, token, payload["auto_work"], before
                    )
                ):
                    fail(
                        "Before は PASS ではありません。Checklist を確認し、許可された受入操作を実施してください。"
                    )
                progress["stage"] = "replan"
                persist()
                handed = handoff(
                    OverlayPlans(inventory, jobs),
                    token,
                    payload["project"],
                    payload["scope_id"],
                    payload["auto_work"],
                )
                desired = handed["change_set"]
                from .health_followup import load_before

                descriptor, _, _ = load_before(
                    OverlayPlans(inventory, jobs),
                    token,
                    payload["project"],
                    payload["scope_id"],
                    before["id"],
                    source["state"]["current"],
                )
                desired["metadata"]["change_id"] = descriptor["change_id"]
                planned = run(
                    OverlayPlans(inventory, jobs),
                    OverlayPlanBody(
                        scope_id=payload["scope_id"],
                        before_job=before["id"],
                        change_set=yaml.safe_dump(desired),
                        preparation_job=payload["auto_work"],
                        allocation_id=handed.get("allocation_id"),
                    ),
                    CollectionExportJobBody,
                )
                plan_id = planned["id"]
            else:
                plan_id = active_plans[-1]["id"]
            progress["plan_job"] = plan_id
            progress["stage"] = "replan"
            persist()
            current = ops.view(token, plan_id)
            if current.get("can_verify"):
                overlay_advance.verify(
                    ops, token, plan_id, current["verification_confirmation"]
                )
                current = ops.view(token, plan_id)
            if not current["approval_valid"]:
                fail("投入・切り戻し Config が承認時と一致しません。再承認が必要です。")
            if current["state"] not in {
                "approved",
                "apply_completed",
                "after_completed",
                "rollback_required",
            }:
                fail(
                    "自動継続できる作業状態ではありません。各工程の実行結果・切り戻し状態を確認してください。"
                )
            from .app import (
                ManagedChangeBody,
                ManagedChangeSubmit,
                ManagedHealthBody,
                ManagedHealthSubmit,
            )
            from .managed_changes import ManagedChanges
            from .managed_health import ManagedHealthChanges

            common = dict(
                scope_id=payload["scope_id"],
                plan_job=plan_id,
                username=credentials["username"],
                ssh_port=current["before"].get("ssh_port") or payload["ssh_port"],
                use_enable=bool(credentials.get("enable_secret")),
            )
            if current["state"] == "approved":
                progress["stage"] = "apply"
                persist()
                run(
                    ManagedChanges(inventory, jobs),
                    ManagedChangeBody(
                        **common, action="apply", targets=current["targets"]
                    ),
                    ManagedChangeSubmit,
                    password=credentials["password"],
                    enable_secret=credentials.get("enable_secret", ""),
                    confirm_change_id=current["change_id"],
                )
                current = ops.view(token, plan_id)
            from .after_health_review import view as review

            resume_route_observation = False
            if current["state"] == "rollback_required":
                checked = review(inventory, jobs, token, plan_id)
                resume_route_observation = bool(
                    checked.get("continuation_only")
                    and checked.get("accepted")
                    and not checked["blocking"]
                )
            if current["state"] == "apply_completed" or resume_route_observation:
                progress["stage"] = "after"
                persist()
                run(
                    ManagedHealthChanges(inventory, jobs),
                    ManagedHealthBody(
                        **common,
                        action="after",
                        targets=current["before"]["hosts"],
                    ),
                    ManagedHealthSubmit,
                    password=credentials["password"],
                    enable_secret=credentials.get("enable_secret", ""),
                    confirm_change_id=current["change_id"],
                )
                current = ops.view(token, plan_id)
            progress["stage"] = "review"
            persist()
            checked = review(inventory, jobs, token, plan_id)
            from .auto_warn import allowed

            allow_warn = (
                allowed(inventory, jobs, token, plan_id, phase="after")
                if checked["health"]["result"] == "WARN"
                else False
            )
            scoped_no_save = (not payload["save_on_success"] and not checked.get("continuation_only")
                              and (checked.get("stage_assessment") or {}).get("result") == "MATCH"
                              and "ds05a_planned_rs" in checked["artifacts"])
            if checked["blocking"] or not (
                checked["all_pass"] or checked["accepted"] or allow_warn or scoped_no_save
            ):
                fail(
                    "機器正常性と設定差分を確認してください。非 PASS の受入、または原因解消が必要です。"
                )
            if payload["save_on_success"]:
                progress["stage"] = "save"
                persist()
                run(
                    ManagedChanges(inventory, jobs),
                    ManagedChangeBody(
                        **common, action="save", targets=current["targets"]
                    ),
                    ManagedChangeSubmit,
                    password=credentials["password"],
                    enable_secret=credentials.get("enable_secret", ""),
                    confirm_change_id=current["change_id"],
                )
                progress["saved"] = True
                from .direct_changes import reservation
                from ..runtime_locks import LockRoot
                from ..runtime_reservations import Reservations

                with jobs.store.transaction() as db:
                    reserved = reservation(db, key)
                r = Reservations(LockRoot(reserved["root"]))
                item = next(i for i in r.listing() if i["id"] == reserved["id"])
                r.update(
                    item["id"],
                    reserved["capability"],
                    item["version"],
                    action="release",
                )
            else:
                from .overlay_completion import close

                close(
                    inventory,
                    jobs,
                    token,
                    plan_id,
                    reason="承認済み計画を自動実行し、保存せず終了",
                    allow_warn=allow_warn,
                )
            progress.update(state="completed", stage="finished")
            persist()
    except WebUIError as exc:
        progress.update(state="paused", reason=str(exc), code=exc.code)
        persist()
    finally:
        with jobs.store.transaction() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
        credentials.clear()
    return dict(auto=progress), None


def register_routes(app, inventory, jobs, token, session, peer, management_reply):
    from fastapi import Request

    @app.get("/api/v1/jobs/{ident}/overlay-auto-preview")
    def preview(ident: str, request: Request):
        return description(inventory, jobs, token(request), ident)

    @app.get("/api/v1/jobs/{ident}/overlay-auto")
    def get(ident: str, request: Request):
        return status(inventory, jobs, token(request), ident)

    @app.get("/api/v1/jobs/{ident}/overlay-auto-latest")
    def latest(ident: str, request: Request):
        return latest_status(inventory, jobs, token(request), ident)

    @app.post("/api/v1/jobs/{ident}/overlay-auto")
    def post(ident: str, body: Body, request: Request):
        session(request)
        return management_reply(
            start(inventory, jobs, token(request), ident, body, peer(request))
        )


def status(inventory, jobs, token, ident):
    from .config import read_private

    with jobs.store.transaction() as db:
        actor, row = jobs.access(db, token, ident)
        payload = json.loads(row["payload"])
        if payload.get("kind") != "overlay-auto":
            fail("自動実行 Job を選択してください。", 404)
        path = jobs.folder(ident, payload) / "auto-progress.json"
        progress = (
            json.loads(read_private(path, maximum=1024**2))
            if path.exists()
            else dict(state=row["state"], stage="queued", jobs=[])
        )
        if (
            row["state"] in {"unknown", "failed", "cancelled"}
            and progress.get("state") != "completed"
        ):
            progress.update(
                state="review_required",
                reason="自動実行が停止しました。各工程の送信結果と機器状態を確認してください。",
            )
        return dict(
            job=jobs.public(row),
            progress=progress,
            save_on_success=payload["save_on_success"],
        )


def latest_status(inventory, jobs, token, ident):
    """Restore progress using a work ID without exposing another scope's Jobs."""
    ops = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        _, source = jobs.access(db, token, ident)
        if json.loads(source["payload"]).get("preparation_input"):
            overlay_advance.context(ops, db, actor, ident)
        else:
            ops.resolve(db, actor, ident)
        row = db.execute(
            "SELECT id FROM jobs WHERE json_extract(payload,'$.auto_work')=? ORDER BY created DESC,rowid DESC LIMIT 1",
            (ident,),
        ).fetchone()
    # The browser API contract requires an object even when no run exists.
    return status(inventory, jobs, token, row["id"]) if row else {"available": False}
