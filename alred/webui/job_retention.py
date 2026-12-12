"""Explicit, recoverable disposal of successful offline job downloads only."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sqlite3

from ..runtime_locks import LockRoot, LockError, fingerprint
from .config import WebUIError
from .store import iso


def fail(message):
    raise WebUIError("WEBUI_JOB_RETENTION", message, 409)


@contextmanager
def artifact(jobs, ident):
    if not re.fullmatch(r"[a-f0-9]{32}", ident):
        fail("job ID が不正です。")
    fds = []
    try:
        for name in (jobs.store.state, "jobs", ident):
            fd = os.open(
                name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                **({"dir_fd": fds[-1]} if fds else {}),
            )
            fds.append(fd)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                fail("成果物 directory の所有者・権限を確認してください。")
        if set(os.listdir(fds[-1])) - {"hosts.zip"}:
            fail("未知のファイルがあるため整理できません。")
        yield fds[-1]
    finally:
        for fd in reversed(fds):
            os.close(fd)


def inspect_file(directory, result, *, verify=False):
    try:
        fd = os.open(
            "hosts.zip", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
    except FileNotFoundError:
        if result.get("purge", {}).get("status") in {"pending", "deleted"}:
            return None
        fail("成果物が見つかりません。保存先を確認してください。")
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size != result["size"]
            or info.st_size > 32 * 1024**2
        ):
            fail("成果物の形式・容量・所有者・権限が一致しません。")
        if verify:
            digest = hashlib.sha256()
            remaining = 32 * 1024**2 + 1
            while remaining:
                chunk = os.read(fd, min(remaining, 1024**2))
                if not chunk:
                    break
                remaining -= len(chunk)
                digest.update(chunk)
            if not remaining:
                fail("成果物の読取上限を超えました。")
            if digest.hexdigest() != result["sha256"]:
                fail("成果物の hash が一致しません。整理を停止しました。")
        return {
            "device": info.st_dev,
            "inode": info.st_ino,
            "size": info.st_size,
            "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns,
        }
    finally:
        os.close(fd)


def unlocked(root, ident):
    resource = "output:job:" + ident
    if root.read(root.path(resource)) or root.read(root.path(resource, "hold")):
        fail("出力ロック・復旧確認待ちがあります。先に状態を確認してください。")


def candidate(jobs, row, root, *, verify=False):
    if json.loads(row["payload"]).get("kind", "inventory-export") != "inventory-export":
        from .collection_zip_retention import candidate as zip_candidate
        return zip_candidate(jobs, row, root, verify)
    result = json.loads(row["result"]) if row["result"] else None
    if row["state"] != "succeeded" or not result:
        fail("成功した台帳 ZIP のみ整理できます。")
    if result.get("purge", {}).get("status") == "deleted":
        fail("この成果物は整理済みです。")
    if result.get("purge") and result["purge"].get("lock_root") != str(root.root):
        fail("整理予定の lock root と一致しません。")
    expected_root = json.loads(row["payload"]).get("lock_root")
    if expected_root and expected_root != str(root.root):
        fail("job 受付時の lock root と一致しません。")
    unlocked(root, row["id"])
    with artifact(jobs, row["id"]) as directory:
        identity = inspect_file(directory, result, verify=verify)
    return {
        "job_id": row["id"],
        "project_id": row["project"],
        "completed_at": iso(row["updated"]),
        "status": result.get("purge", {}).get("status", "available"),
        "bytes": identity["size"] if identity else 0,
        "confirmation": fingerprint(
            {
                "job": row["id"],
                "revision": row["revision"],
                "result": result,
                "file": identity,
                "lock_root": str(root.root),
            }
        ),
    }


def listing(jobs, db, days=30, before=None):
    if type(days) is not int or not 0 <= days <= 3650:
        raise WebUIError("WEBUI_INPUT_INVALID", "経過日数は 0～3650 日です。", 422)
    if before is not None and (type(before) is not int or not 1 <= before <= 2**63 - 1):
        raise WebUIError("WEBUI_INPUT_INVALID", "ページ位置が不正です。", 422)
    root = LockRoot(jobs.lock_path)
    rows = db.execute(
        "SELECT rowid AS cursor,* FROM jobs WHERE rowid<? AND updated<=? AND project IS NOT NULL ORDER BY rowid DESC LIMIT 100",
        (before or 2**63 - 1, jobs.store.clock() - days * 86400),
    ).fetchall()
    items = []
    with root.guard():
        for row in rows:
            result = json.loads(row["result"]) if row["result"] else {}
            item = {
                "job_id": row["id"],
                "project_id": row["project"],
                "completed_at": iso(row["updated"]),
                "bytes": 0,
                "status": "protected",
                "reason": "未完了・失敗・取消・結果不明の証跡を保護します。",
            }
            if result.get("purge", {}).get("status") == "deleted":
                item.update(status="deleted", reason="整理済み（履歴・hash は保持）")
            elif row["state"] == "succeeded":
                try:
                    item = candidate(jobs, row, root)
                except (OSError, WebUIError, LockError) as exc:
                    item["reason"] = (
                        str(exc)
                        if isinstance(exc, (WebUIError, LockError))
                        else "保存先を安全に検査できません。"
                    )
            if "confirmation" in item:
                item["purge_cli"] = (
                    "alred webui jobs purge --state-dir "
                    + shlex.quote(str(jobs.store.state.absolute()))
                    + " --lock-root "
                    + shlex.quote(str(root.root))
                    + " --job-id "
                    + item["job_id"]
                    + " --confirmation "
                    + item["confirmation"]
                    + " --confirm-job "
                    + item["job_id"]
                )
            if item.get('kind') == 'collection-zip' and 'purge_cli' in item:
                item['regenerate_cli'] = item['purge_cli'].replace(' jobs purge ', ' jobs regenerate ')
            items.append(item)
    return {
        "items": items,
        "older_than_days": days,
        "candidate_bytes": sum(i["bytes"] for i in items if "confirmation" in i),
        "next_before": rows[-1]["cursor"] if len(rows) == 100 else None,
        "cli": "alred webui jobs artifacts --state-dir "
        + shlex.quote(str(jobs.store.state.absolute()))
        + " --lock-root "
        + shlex.quote(str(root.root))
        + " --older-than-days "
        + str(days),
    }


def prepare(jobs, db, ident, confirmation, confirm_job, actor, reason, action="purge"):
    if ident != confirm_job or not reason.strip() or len(reason) > 500:
        fail("job ID の再入力と整理理由を確認してください。")
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if not row:
        fail("job が見つかりません。")
    if json.loads(row['payload']).get('kind', 'inventory-export') != 'inventory-export':
        from .collection_zip_retention import prepare as zip_prepare
        return zip_prepare(jobs, db, row, confirmation, actor, reason, action)
    if action != 'purge':
        fail('台帳 ZIP の再生成は、新しい出力 job を実行してください。')
    root = LockRoot(jobs.lock_path)
    with root.guard():
        try:
            value = candidate(jobs, row, root, verify=True)
        except (OSError, LockError) as exc:
            raise WebUIError(
                "WEBUI_JOB_RETENTION", "成果物・ロックを安全に検査できません。", 409
            ) from exc
        if value["confirmation"] != confirmation:
            fail("候補が変化しました。再確認してください。")
        result = json.loads(row["result"])
        # Persist intent BEFORE touching the artifact; failed finalization is retryable.
        result["purge"] = {
            "status": "pending",
            "requested_at": iso(jobs.store.clock()),
            "actor": actor,
            "lock_root": str(root.root),
        }
        jobs.store.audit(
            db,
            actor,
            "job.artifact.purge.prepare",
            "success",
            json.dumps({"job": ident, "reason": reason}),
        )
        db.execute(
            "UPDATE jobs SET result=?,revision=revision+1 WHERE id=?",
            (json.dumps(result), ident),
        )
    return {"job_id": ident, "status": "pending"}


def finish(jobs, ident):
    """Idempotent finalization after committed intent; no automatic background retry."""
    with jobs.store.transaction() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        is_collection = row and json.loads(row['payload']).get('kind', 'inventory-export') != 'inventory-export'
    if is_collection:
        from .collection_zip_retention import finish as zip_finish
        return zip_finish(jobs, ident)
    with jobs.store.transaction() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row or row["state"] != "succeeded":
            fail("整理対象の状態が変化しました。")
        result = json.loads(row["result"])
        purge = result.get("purge", {})
        if purge.get("status") == "deleted":
            return {"job_id": ident, "status": "deleted"}
        root = LockRoot(jobs.lock_path)
        if purge.get("status") != "pending" or purge.get("lock_root") != str(root.root):
            fail("確定済みの整理予定・lock root が一致しません。")
        with root.guard():
            unlocked(root, ident)
            with artifact(jobs, ident) as directory:
                identity = inspect_file(directory, result, verify=True)
                # Audit/capacity failure occurs before unlink. The committed intent survives.
                jobs.store.audit(
                    db, purge["actor"], "job.artifact.purge.complete", "success", ident
                )
                if identity:
                    current = os.stat(
                        "hosts.zip", dir_fd=directory, follow_symlinks=False
                    )
                    if (current.st_dev, current.st_ino) != (
                        identity["device"],
                        identity["inode"],
                    ):
                        fail("成果物が置換されました。再確認してください。")
                    os.unlink("hosts.zip", dir_fd=directory)
                os.fsync(directory)
                result["purge"] = {
                    **purge,
                    "status": "deleted",
                    "deleted_at": iso(jobs.store.clock()),
                }
                db.execute(
                    "UPDATE jobs SET result=?,revision=revision+1 WHERE id=?",
                    (json.dumps(result), ident),
                )
    return {"job_id": ident, "status": "deleted"}


def web_listing(jobs, token, days, before):
    with jobs.store.transaction() as db:
        actor, failure = jobs.store._administrator(db, token, "job.artifacts.read")
        if failure:
            raise failure
        result = listing(jobs, db, days, before)
        roots = [row[0] for row in db.execute("SELECT root FROM project_registry")]
        jobs.store.audit(db, actor["user_id"], "job.artifacts.read", "success")
    from .storage_usage import measure
    result["storage_usage"] = measure(roots, jobs.store.state)
    return result


def web_purge(jobs, token, body, ip):
    def operation(db, actor):
        value = prepare(
            jobs,
            db,
            body.job_id,
            body.confirmation,
            body.confirm_job,
            actor["user_id"],
            body.reason,
            getattr(body, "action", "purge"),
        )
        return value, {"job": body.job_id}

    new_token, value = jobs.store._admin_mutation(
        token, body.current_password, body.reason, ip, "job.artifact.purge", operation
    )
    try:
        value = finish(jobs, body.job_id)
    except (OSError, WebUIError, LockError, sqlite3.Error):
        # Return rotated session even when FS finalization is pending.
        value["message"] = (
            "整理保留です。容量・ロック・成果物を確認して候補を再取得してください。"
        )
    return new_token, value


def run_cli(args):
    import sys
    from .audit import local_db, reject_startup_options
    from .store import Store
    from .jobs import Jobs

    try:
        reject_startup_options(args)
        local_db(args.state_dir).close()
        jobs = Jobs(
            Store(Path(args.state_dir).expanduser().absolute()),
            None,
            Path(args.lock_root),
        )
        actor = f"cli:uid:{os.getuid()}"
        with jobs.store.transaction() as db:
            if args.jobs_command == "artifacts":
                result = listing(jobs, db, args.older_than_days, args.before)
                jobs.store.audit(db, actor, "job.artifacts.read", "success")
            else:
                result = prepare(
                    jobs,
                    db,
                    args.job_id,
                    args.confirmation,
                    args.confirm_job,
                    actor,
                    args.reason,
                    "regenerate" if args.jobs_command == "regenerate" else "purge",
                )
        if args.jobs_command in {"purge", "regenerate"}:
            result = finish(jobs, args.job_id)
        if args.jobs_command == 'artifacts':
            from .storage_usage import measure
            with jobs.store.transaction() as db:
                roots = [row[0] for row in db.execute('SELECT root FROM project_registry')]
            result['storage_usage'] = measure(roots, jobs.store.state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WebUIError, LockError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print(
            "WEBUI_JOB_RETENTION: 管理領域・容量・整理保留の状態を確認してください。",
            file=sys.stderr,
        )
        return 2
