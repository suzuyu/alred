"""Owner-only temporary analysis authorization and bounded, restartable retention."""

from contextlib import contextmanager
import json
import os
import re
import shutil
import stat
from time import monotonic, sleep

from .config import WebUIError, private_directory
from ..runtime_locks import LockRoot, LockError, alive

RETENTION = 7 * 86400
TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}


def permitted(db, actor):
    row = db.execute(
        "SELECT system_admin,temporary_analysis FROM users WHERE id=?", (actor,)
    ).fetchone()
    return bool(row and (row["system_admin"] or row["temporary_analysis"]))


def require(db, actor):
    if not permitted(db, actor):
        raise WebUIError(
            "WEBUI_TEMPORARY_DENIED",
            "一時解析の利用許可がありません。利用者管理で許可してください。",
            403,
        )


def expired(store, row):
    return bool(
        row["purge_pending"]
        or row["purged_at"] is not None
        or row["expires_at"] is not None
        and row["expires_at"] <= store.clock()
    )


def require_data(store, row):
    if row["project"] is None and expired(store, row):
        raise WebUIError(
            "WEBUI_JOB_RESULT_EXPIRED",
            "一時解析データは期限切れ、または削除済みです。再アップロードしてください。",
            410,
        )


def reserve(jobs, token, ident):
    """Register even interrupted/failed previews so their bytes can be reclaimed."""
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        require(db, actor["user_id"])
        row = db.execute(
            "SELECT * FROM temporary_inputs WHERE id=?", (ident,)
        ).fetchone()
        if row:
            if (
                row["actor"] != actor["user_id"]
                or row["expires_at"] <= jobs.store.clock()
            ):
                raise WebUIError(
                    "WEBUI_OFFLINE_EXPIRED",
                    "準備入力の期限を過ぎました。整理後に入力を確認し直してください。",
                    410,
                )
            return row["expires_at"]
        if db.execute("SELECT count(*) FROM temporary_inputs").fetchone()[0] >= 100:
            raise WebUIError(
                "WEBUI_OFFLINE_LIMIT",
                "一時入力が 100 集合に達しました。不要な解析データを削除してください。",
                429,
            )
        now = jobs.store.clock()
        db.execute(
            "INSERT INTO temporary_inputs VALUES (?,?,?,?)",
            (ident, actor["user_id"], now, now + RETENTION),
        )
        jobs.store.audit(
            db, actor["user_id"], "temporary.inputs.reserve", "success", ident
        )
        return now + RETENTION


def remove_tree(state, container, ident):
    """Only DB-owned, private directories; never follow a substituted root/symlink."""
    if container not in {"jobs", "offline-inputs"} or not re.fullmatch(
        r"[a-f0-9]{32}|[a-f0-9]{64}", ident
    ):
        raise WebUIError("WEBUI_TEMPORARY_RETENTION", "削除対象が不正です。", 409)
    fds = []
    try:
        for name in (state, container):
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    **({"dir_fd": fds[-1]} if fds else {}),
                )
            except FileNotFoundError:
                return
            fds.append(fd)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise WebUIError(
                    "WEBUI_TEMPORARY_RETENTION",
                    "保存先の所有者・権限を確認してください。",
                    409,
                )
        try:
            info = os.stat(ident, dir_fd=fds[-1], follow_symlinks=False)
        except FileNotFoundError:
            return
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise WebUIError(
                "WEBUI_TEMPORARY_RETENTION",
                "削除対象の directory を確認してください。",
                409,
            )
        if not shutil.rmtree.avoids_symlink_attacks:
            raise WebUIError(
                "WEBUI_TEMPORARY_RETENTION",
                "この環境では安全な directory 整理を利用できません。",
                409,
            )
        shutil.rmtree(ident, dir_fd=fds[-1])
        os.fsync(fds[-1])
    finally:
        for fd in reversed(fds):
            os.close(fd)


@contextmanager
def retention_lock(jobs, resource):
    # Retention has a persisted intent; a caught filesystem error can release OUR lease.
    # A crashed process still leaves the normal recoverable lock, never force-unlocked here.
    lease = LockRoot(jobs.lock_path).acquire([resource], "offline-analysis")
    try:
        yield lease
    finally:
        lease.release()


def worker_stopped(row):
    return not row["worker"] or alive(json.loads(row["worker"])) is False


def _wait_for_worker_exit(jobs, ident, token):
    # A terminal result is visible before the supervisor reaps its worker.
    # Never hold a DB snapshot or a retention lease while it finishes.
    with jobs.store.read_snapshot() as db:
        _, row = jobs.access(db, token, ident, stopping=True, readonly=True)
        if row["project"] is not None or row["state"] not in TERMINAL or not row["worker"]:
            return
        owner = json.loads(row["worker"])
    deadline = monotonic() + 1
    while alive(owner) is True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(0.05, remaining))


def purge(jobs, ident, token=None, confirm_job=None):
    if token is not None and confirm_job == ident:
        _wait_for_worker_exit(jobs, ident, token)
    # Commit deletion intent before touching bytes. Retrying a pending deletion is safe.
    with jobs.store.transaction() as db:
        if token is not None:
            actor, row = jobs.access(db, token, ident, stopping=True)
            if confirm_job != ident:
                raise WebUIError(
                    "WEBUI_INPUT_INVALID", "削除対象を確認してください。", 422
                )
        else:
            actor = None
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row or row["project"] is not None:
            raise WebUIError("WEBUI_JOB_NOT_FOUND", "一時解析がありません。", 404)
        if row["state"] not in TERMINAL or not worker_stopped(row):
            raise WebUIError(
                "WEBUI_TEMPORARY_BUSY",
                "実行中、または worker の終了を確認できないため削除を保留します。",
                409,
            )
        if row["purged_at"] is not None:
            return {"id": ident, "deleted": True}
        if token is None and not expired(jobs.store, row):
            return {"id": ident, "deleted": False}
        if not row["purge_pending"]:
            db.execute("UPDATE jobs SET purge_pending=1 WHERE id=?", (ident,))
            jobs.store.audit(
                db,
                actor["user_id"] if actor else None,
                "temporary.purge.prepare",
                "success",
                ident,
            )
    preview = None
    with retention_lock(jobs, "output:job:" + ident):
        with jobs.store.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            if row["state"] not in TERMINAL or not worker_stopped(row):
                raise WebUIError(
                    "WEBUI_TEMPORARY_BUSY", "worker の終了を確認できません。", 409
                )
            if row["purged_at"] is None:
                remove_tree(jobs.store.state, "jobs", ident)
                payload = json.loads(row["payload"])
                payload = {
                    k: payload[k]
                    for k in (
                        "kind",
                        "temporary",
                        "owner",
                        "preview_id",
                        "state",
                        "project",
                    )
                    if k in payload
                }
                payload.update(rows=[], files=[], required_scopes=[])
                db.execute(
                    "UPDATE jobs SET purged_at=?,purge_pending=0,payload=?,result=NULL WHERE id=?",
                    (jobs.store.clock(), json.dumps(payload), ident),
                )
                jobs.store.audit(
                    db, row["actor"], "temporary.purge.complete", "success", ident
                )
                preview = payload.get("preview_id")
                if preview:
                    # Keep shared prepared inputs if any other non-purged job refers to them.
                    refs = db.execute(
                        "SELECT 1 FROM jobs WHERE project IS NULL AND purged_at IS NULL AND json_extract(payload,'$.preview_id')=? LIMIT 1",
                        (preview,),
                    ).fetchone()
                    if not refs:
                        db.execute(
                            "UPDATE temporary_inputs SET expires_at=? WHERE id=?",
                            (jobs.store.clock(), preview),
                        )
    if preview:
        cleanup_input(jobs, preview)
    return {"id": ident, "deleted": True}


def cleanup_input(jobs, ident):
    with retention_lock(jobs, "output:offline-preview:" + ident):
        with jobs.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM temporary_inputs WHERE id=? AND expires_at<=?",
                (ident, jobs.store.clock()),
            ).fetchone()
            if not row:
                return
            if db.execute(
                "SELECT 1 FROM jobs WHERE project IS NULL AND purged_at IS NULL AND json_extract(payload,'$.preview_id')=? LIMIT 1",
                (ident,),
            ).fetchone():
                return
            remove_tree(jobs.store.state, "offline-inputs", ident)
            db.execute("DELETE FROM temporary_inputs WHERE id=?", (ident,))
            jobs.store.audit(
                db, row["actor"], "temporary.inputs.purge", "success", ident
            )


def cleanup(jobs):
    # Rotate bounded scans so blocked locks do not starve later expired data.
    with jobs.store.transaction() as db:
        query = "SELECT id FROM jobs WHERE project IS NULL AND purged_at IS NULL AND (expires_at<=? OR purge_pending=1) AND id>? ORDER BY id LIMIT 10"
        ids = [
            r[0]
            for r in db.execute(
                query, (jobs.store.clock(), getattr(jobs, "temporary_cursor", ""))
            )
        ]
        if not ids:
            ids = [r[0] for r in db.execute(query, (jobs.store.clock(), ""))]
        if ids:
            jobs.temporary_cursor = ids[-1]
        query = "SELECT id FROM temporary_inputs WHERE expires_at<=? AND id>? ORDER BY id LIMIT 10"
        inputs = [
            r[0]
            for r in db.execute(
                query, (jobs.store.clock(), getattr(jobs, "input_cursor", ""))
            )
        ]
        if not inputs:
            inputs = [r[0] for r in db.execute(query, (jobs.store.clock(), ""))]
        if inputs:
            jobs.input_cursor = inputs[-1]
    blocked = 0
    for ident in ids:
        try:
            purge(jobs, ident)
        except (WebUIError, LockError, OSError):
            blocked += 1  # Keep pending records, retry; never mask programming errors.
    for ident in inputs:
        try:
            cleanup_input(jobs, ident)
        except (WebUIError, LockError, OSError):
            blocked += 1
    if blocked:
        with jobs.store.transaction() as db:
            jobs.store.audit(db, None, "temporary.cleanup", "deferred", str(blocked))
