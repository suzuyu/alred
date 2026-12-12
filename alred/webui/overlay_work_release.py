"""Explicit pre-apply work lease return, independent of plan approval health."""

import json

from ..runtime_locks import LockRoot
from ..runtime_reservations import Reservations
from .overlay_operations import fail


def release(service, token, ident, body, ip):
    def operation(db, actor):
        _, job = service.jobs.access(db, token, ident)
        payload = json.loads(job["payload"])
        saved = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("overlay-work:" + ident,)
        ).fetchone()
        if not saved or payload.get("kind") != "overlay-plan" or not payload.get("preparation_input"):
            fail("開始済みの準備計画から作業を選択してください。")
        work = json.loads(saved[0])
        if work["actor"] != actor["user_id"]:
            fail("作業を開始した担当者が中止してください。", 403)
        if not service.jobs.permitted(db, actor["user_id"], {**payload, "kind": "managed-change", "mutation": True}):
            fail("作業中止には対象範囲の変更権限が必要です。", 403)
        related = list(db.execute(
            "SELECT id,state,payload FROM jobs WHERE project=? AND (id=? OR json_extract(payload,'$.overlay_work')=? OR json_extract(payload,'$.preparation_job')=?)",
            (job["project"], ident, ident, ident),
        ))
        plans = {r["id"] for r in related if json.loads(r["payload"]).get("kind") == "overlay-plan"}
        for r in db.execute("SELECT id,state,payload FROM jobs WHERE project=?", (job["project"],)):
            p = json.loads(r["payload"])
            if p.get("plan_job") in plans:
                related.append(r)
                if p.get("kind") == "managed-change":
                    fail("投入工程の実行記録があります。未投入として中止せず、作業結果・復旧状態を確認してください。")
        if any(r["state"] in {"queued", "running", "cancel_requested", "unknown"} for r in related):
            fail("関連ジョブが実行中または結果不明です。ジョブの中断・状態確認後に中止してください。")
        reservations = Reservations(LockRoot(work["root"]))
        item = next((r for r in reservations.listing() if r["id"] == work["id"]), None)
        if not item:
            fail("作業予約を確認できません。ロック管理で状態を確認してください。")
        service.store.audit(db, actor["user_id"], "overlay.work.release.prepare", "success", ident)
        # The shared guard rejects device locks, recovery holds and unsafe workflow states.
        result = reservations.update(work["id"], work["capability"], item["version"], action="release")
        return dict(released=result["released"], work_id=ident), dict(work_id=ident, reservation=work["id"])

    return service.store._admin_mutation(
        token, body.current_password, body.reason, ip, "overlay.work.release", operation,
        authorize=lambda db, token, action: service.store._session(db, token),
    )
