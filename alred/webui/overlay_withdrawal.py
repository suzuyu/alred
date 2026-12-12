"""Pre-apply plan withdrawal, without requiring an approvable capability summary."""

import json

from ..operation import close_operation_workspace, load_operation_metadata, OperationError
from ..resource_allocation import ResourceAllocation
from ..runtime_locks import LockRoot
from ..runtime_reservations import Reservations
from ..schema import canonical_sha256
from .overlay_operations import fail


def inspect(service, db, actor, ident, *, restart_before=False, resuming_expired_work=False):
    job = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if not job or not service.jobs.readable(db, actor["user_id"], json.loads(job["payload"])):
        fail("参照可能な計画がありません。", 404)
    payload = json.loads(job["payload"])
    if payload.get("kind") != "overlay-plan":
        fail("Overlay 計画を選択してください。")
    root = payload.get("preparation_job") or ident
    related = list(db.execute(
        "SELECT * FROM jobs WHERE project=? AND (id=? OR json_extract(payload,'$.preparation_job')=? OR json_extract(payload,'$.overlay_work')=?) ORDER BY rowid",
        (job["project"], root, root, root),
    ))
    plans = [r for r in related if json.loads(r["payload"]).get("kind") == "overlay-plan"]
    ids = {r["id"] for r in plans}
    for r in db.execute("SELECT * FROM jobs WHERE project=?", (job["project"],)):
        if json.loads(r["payload"]).get("plan_job") in ids:
            related.append(r)
    if any(r["state"] in {"queued", "running", "cancel_requested"} for r in related):
        fail("関連ジョブが実行中または結果不明です。実行履歴で中断・状態確認を完了してください。")
    mutations = [r for r in related if json.loads(r["payload"]).get("kind") == "managed-change"]
    if mutations:
        from ..pre_apply_failure import never_sent
        # Multiple attempts or a rollback/save are not an unused plan. Keep
        # this narrow until each historical attempt has an independent proof.
        if len(mutations) != 1 or json.loads(mutations[0]["payload"]).get("action", "apply") != "apply":
            fail("投入工程の実行記録があります。投入結果・切り戻し状態を確認してください。")
        parent = json.loads(mutations[0]["payload"]).get("plan_job")
        _, _, _, failed_workspace = service.resolve(db, actor, parent)
        from .route_precheck_withdrawal import read_only_failure
        if not never_sent(failed_workspace) and not read_only_failure(service.jobs, mutations[0], failed_workspace):
            fail("未送信の証跡を確認できません。投入結果・切り戻し状態を確認してください。")
    proven = {r["id"] for r in mutations}
    if any(r["state"] == "unknown" and r["id"] not in proven for r in related):
        fail("関連ジョブが結果不明です。状態確認を完了してください。")
    work_row = db.execute("SELECT value FROM metadata WHERE key=?", ("overlay-work:" + root,)).fetchone()
    work = json.loads(work_row[0]) if work_row else None
    if work and work["actor"] != actor["user_id"] and not actor["system_admin"]:
        fail("作業担当者または管理者が取り下げてください。", 403)
    spaces = []
    allocation_ids = set()
    for r in plans:
        p = json.loads(r["payload"])
        if not service.jobs.readable(db, actor["user_id"], p) or not service.jobs.permitted(db, actor["user_id"], {**p, "kind": "managed-change", "mutation": True}):
            fail("関連計画すべての参照・変更権限が必要です。", 403)
        if not actor["system_admin"] and r["actor"] != actor["user_id"] and (not work or work["actor"] != actor["user_id"]):
            fail("計画作成者・作業担当者または管理者が取り下げてください。", 403)
        if r["state"] != "succeeded":
            if restart_before and r["id"] != root and r["state"] in {"failed", "cancelled"}:
                continue  # Read-only unpublished plans never authorize apply.
            fail("未完了・失敗した計画があります。実行履歴で保存状態を確認してください。")
        if json.loads(r["result"]).get("overlay_plan", {}).get("operation"):
            _, _, _, workspace = service.resolve(db, actor, r["id"])
        else:
            from .overlay_advance import context
            _, _, _, workspace = context(service, db, actor, r["id"])
        meta = load_operation_metadata(workspace.operation_root)
        if meta["spec"]["lifecycle"] != "cancelled":
            close_operation_workspace(workspace.operations_root, workspace.change_id, reason="withdrawal preview", dry_run=True)
        spaces.append((r["id"], workspace, meta))
        if p.get("allocation"):
            allocation_ids.add(p["allocation"]["id"])
        if p.get("desired_allocation_id"):
            allocation_ids.add(p["desired_allocation_id"])
    if not spaces:
        fail("取り下げ対象の計画がありません。")
    item = None
    if work:
        reservations = Reservations(LockRoot(work["root"]))
        item = next((r for r in reservations.listing() if r["id"] == work["id"]), None)
        if not item and not resuming_expired_work:
            fail("作業排他の保存状態を確認してください。")
        if item and any(reservations.root.inspect(r)[k] for r in item["resources"] for k in ("lock", "hold")):
            fail("機器ロックまたは復旧 hold があります。ロック管理で状態を確認してください。")
    _, registered = service.inventory.registered(db, job["project"])
    allocation = ResourceAllocation(registered.root) if allocation_ids else None
    state = allocation.snapshot() if allocation else None
    rows = [allocation._row(state, key) for key in sorted(allocation_ids)] if allocation else []
    paths = {str(w.operation_root.resolve()) for _, w, _ in spaces}
    for row in rows:
        if row["state"] not in {"reserved", "bound", "released"}:
            fail("投入中・使用中・結果不明の割当予約は解放できません。")
        if row.get("operation_ref") and row["operation_ref"] not in paths:
            fail("割当予約が別の計画へ移っています。関連を確認してください。")
        if not actor["system_admin"] and row["actor"] != "web:" + actor["user_id"]:
            fail("割当予約の本人または管理者が取り下げてください。", 403)
    public = dict(
        root_job=root,
        plans=[dict(id=i, change_id=w.change_id, withdrawn=m["spec"]["lifecycle"] == "cancelled") for i, w, m in spaces],
        reservations=[dict(id=r["id"], state=r["state"]) for r in rows],
        work_reserved=bool(item and not item["released"]),
        withdrawn=all(m["spec"]["lifecycle"] == "cancelled" for _, _, m in spaces),
    )
    public["confirmation"] = canonical_sha256(dict(
        public=public, operations=[m for _, _, m in spaces],
        allocation_revision=state["revision"] if state else None,
        work_version=item["version"] if item else None,
        related_jobs=[(r["id"], r["state"]) for r in related],
    ))
    return public, spaces, allocation, state, rows, work, item


def preview(service, token, ident, *, restart_before=False):
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        return inspect(service, db, actor, ident, restart_before=restart_before)[0]


def replan(service, token, ident):
    """Read-only seed; binding rechecks the retained claim before transferring it."""
    from ..project import load_text
    from ..overlay_render import resolve_changeset

    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        public, spaces, _, state, rows, _, _ = inspect(service, db, actor, ident)
        if not public["withdrawn"]:
            fail("取り下げ済みの計画から再計画してください。")
        if len(rows) != 1 or rows[0]["state"] != "reserved":
            fail("引き継げる未使用の割当予約がありません。解放済みの場合は新しく計画してください。")
        job = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        payload = json.loads(job["payload"])
        if payload.get("desired_candidate_id"):
            fail("希望状態の候補は希望状態の編集画面で作成し直してください。")
        document = load_text(payload["desired"])
        row = rows[0]
        previous = None
        if row.get("submission_ref"):
            entry = state.get("allocation_submissions", {}).get(row["submission_ref"])
            paths = {str(w.operation_root.resolve()) for _, w, _ in spaces}
            previous_seed = (payload.get("allocation") or {}).get("replan_previous_ref")
            if previous_seed and load_operation_metadata(previous_seed)["spec"]["lifecycle"] == "cancelled":
                paths.add(previous_seed)
            if not entry or entry["state"] != "submitted" or entry.get("plan_ref") not in paths:
                fail("予約の申請参照が変わりました。現在の関連計画を確認してください。")
            previous = entry["plan_ref"]
        return dict(id=ident, project=job["project"], scope=payload["scope_id"],
                    change_set=document, targets=sorted(resolve_changeset(document, require_bgp_address_families=False)),
                    allocation_id=row["id"]), previous


def withdraw(service, token, ident, body, ip, *, restart_before=False):
    def operation(db, actor):
        public, spaces, allocation, state, rows, work, item = inspect(service, db, actor, ident, restart_before=restart_before)
        if body.confirmation != public["confirmation"]:
            fail("計画・予約の状態が変わりました。取り下げ対象を再確認してください。")
        if restart_before:
            from .overlay_advance import work_context, context
            context(service, db, actor, public["root_job"])
            work_context(service, db, actor, public["root_job"])
            spaces = [entry for entry in spaces if entry[0] != public["root_job"]]
            paths = {str(w.operation_root.resolve()) for _, w, _ in spaces}
            rows = [r for r in rows if r.get("operation_ref") in paths]
        service.store.audit(db, actor["user_id"], "overlay.plan.withdraw.prepare", "success", ident)
        revision = state["revision"] if state else None
        for row in rows:
            if row["state"] == "bound":
                from ..allocation_overlay import cancel_plan
                revision = cancel_plan(allocation.project.root, row["id"], revision,
                    actor="web:" + actor["user_id"], is_admin=bool(actor["system_admin"]), reason=body.reason)["revision"]
        for _, workspace, _ in spaces:
            if load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] != "cancelled":
                close_operation_workspace(workspace.operations_root, workspace.change_id, reason=body.reason)
        if not restart_before and item and not item["released"]:
            Reservations(LockRoot(work["root"])).update(work["id"], work["capability"], item["version"], action="release")
        if not restart_before and body.release_allocation:
            for row in rows:
                if row["state"] != "released":
                    if row.get("submission_ref"):
                        from ..vlan_allocation import VlanAllocations
                        from ..allocation_observation import observe
                        revision = VlanAllocations(allocation.project.root).cancel_confirmed(
                            row["submission_ref"], observe(allocation.project.root),
                            expected_revision=revision, actor="web:" + actor["user_id"],
                            is_admin=bool(actor["system_admin"]), reason=body.reason)["revision"]
                        continue
                    revision = allocation.release(row["id"], revision, actor="web:" + actor["user_id"],
                        is_admin=bool(actor["system_admin"]), reason=body.reason)["revision"]
        for key, _, _ in spaces:
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (
                "overlay-withdrawn:" + key, json.dumps(dict(actor=actor["user_id"], reason=body.reason)),
            ))
        if restart_before:
            previous = [r[0] for r in db.execute("SELECT id FROM jobs WHERE json_extract(payload,'$.overlay_work')=? AND json_extract(payload,'$.purpose')='before'", (public["root_job"],))]
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", ("overlay-before-restart:" + public["root_job"], json.dumps(previous)))
        return dict(withdrawn=True, work_released=bool(work) and not restart_before, allocation_released=bool(body.release_allocation and rows) and not restart_before), dict(plan_job=ident, plans=[i for i, _, _ in spaces], restart_before=restart_before, release_allocation=bool(body.release_allocation))

    try:
        return service.store._admin_mutation(token, body.current_password, body.reason, ip,
            "overlay.before.restart" if restart_before else "overlay.plan.withdraw", operation,
            authorize=lambda db, token, action: service.store._session(db, token))
    except OperationError as exc:
        fail("計画の取り下げを完了できません。Operation の状態を確認し、取り下げ対象を再確認してください。 [" + exc.code + "]")
