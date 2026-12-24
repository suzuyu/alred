"""Management backup ingress, bounded review and stopped-target authorization."""

import asyncio
from contextlib import contextmanager
import hashlib
import os
import tempfile

from starlette.requests import ClientDisconnect

from .. import backup_archive, backup_crypto, backup_recovery, backup_restore_finalize
from . import recovery_state as state
from .backup_listing import stored
from .backup_maintenance import administrator
from .config import WebUIError
from .large_files import FileSource, bulk_file_checkpoint, opened, digest_file
from .recovery_models import Summary


def problem(code, message, status=409):
    raise WebUIError(code, message, status)


def cause(exc):
    if isinstance(exc, WebUIError):
        if exc.code in (
            "BACKUP_EXPIRED",
            "BACKUP_LOCATION",
            "BACKUP_CAPACITY",
            "BACKUP_TOO_LARGE",
            "BACKUP_EMPTY",
            "BACKUP_CHANGED",
            "BACKUP_REFERENCE",
        ):
            return exc.code, str(exc)
        if exc.status in (401, 403):
            return "BACKUP_FORBIDDEN", "権限または認証期限が変わりました。"
        if exc.code == "WEBUI_JOB_RESULT":
            return "BACKUP_CHANGED", "暗号化ファイルが変更されたか利用できません。"
    if isinstance(exc, backup_recovery.management.UnsupportedSchema):
        return (
            "BACKUP_SCHEMA",
            "未対応の管理 DB 形式です。作成元と移行先の対応版を確認してください。",
        )
    if isinstance(exc, (backup_archive.ExpansionLimit, backup_crypto.DecryptionLimit)):
        return (
            "BACKUP_TOO_LARGE",
            "復号・展開の上限を超えています。CLI の上限と空き容量を確認してください。",
        )
    if isinstance(exc, backup_crypto.InsufficientCapacity):
        return "BACKUP_CAPACITY", "空き容量と保護領域を確保してから再実行してください。"
    if isinstance(exc, backup_crypto.BackupCryptoError):
        return (
            exc.code,
            "専用パスフレーズまたは暗号化ファイルの形式・容量を確認してください。",
        )
    if isinstance(exc, (OSError, ClientDisconnect)):
        return (
            "BACKUP_STORAGE",
            "入出力に失敗しました。保存状態と空き容量を確認してください。",
        )
    return (
        "BACKUP_REVIEW",
        "アーカイブの破損、参照不整合、隔離先の停止状態と固定後の変更を確認してください。",
    )


def finish(store, actor, row, exc=None):
    if exc is not None:
        code, message = cause(exc)
        row.update(status="failed", code=code, message=message)
    try:
        state.log(
            store,
            actor,
            row,
            "failure" if exc or row["status"] == "unknown" else "success",
        )
    except state.EXPECTED:
        row.update(
            status="unknown",
            code="BACKUP_AUDIT",
            message="完了監査に失敗しました。再実行せず履歴と許可記録を照合してください。",
        )
    state.write(store, row)


def size_check(size):
    if size <= 0:
        problem("BACKUP_EMPTY", "空のファイルは使用できません。", 422)
    if size > state.UPLOAD:
        problem(
            "BACKUP_TOO_LARGE",
            "Web の容量上限を超えています。CLI を使用してください。",
            413,
        )


def begin(store, actor, row):
    try:
        state.log(store, actor, row, "started")
    except state.EXPECTED as exc:
        raise WebUIError(
            "BACKUP_AUDIT", "監査記録に失敗したため開始できません。", 503
        ) from exc
    state.write(store, row)


def validate_envelope(path, size):
    with opened(path) as f:
        with backup_crypto.envelope(f, size, state.EXPAND):
            pass


async def receive(store, token, request):
    actor = administrator(store, token)
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 20:
            problem("BACKUP_LENGTH", "Content-Length を確認してください。", 422)
        size_check(int(length))
    with state.exclusive(store):
        row = state.new(store, actor, "upload")
        path = state.upload_file(store, row["id"])
        begin(store, actor, row)
        total = 0
        digest = hashlib.sha256()
        try:
            state.ensure_space(path.parent, int(length) if length else state.UPLOAD)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            check = bulk_file_checkpoint(lambda: administrator(store, token))
            with os.fdopen(fd, "wb") as stream:
                async with asyncio.timeout(900):
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        total += len(chunk)
                        size_check(total)
                        check()
                        state.ensure_space(path.parent, len(chunk))
                        digest.update(chunk)
                        await asyncio.to_thread(stream.write, chunk)
                size_check(total)
                if length and int(length) != total:
                    problem("BACKUP_CHANGED", "転送サイズが一致しません。")
                stream.flush()
                await asyncio.to_thread(os.fsync, fd)
            validate_envelope(path, total)
            administrator(store, token)
            row.update(
                status="uploaded",
                size=total,
                _sha=digest.hexdigest(),
                expires=store.clock() + state.LIFETIME,
            )
            finish(store, actor, row)
        except (*state.EXPECTED, ClientDisconnect) as exc:
            finish(store, actor, row, exc)
            if isinstance(exc, WebUIError) and exc.status in (401, 403, 413, 422):
                raise
            problem(*cause(exc))
        finally:
            if row["status"] != "uploaded":
                path.unlink(missing_ok=True)
        return state.public(row)


def source(store, actor, kind, ident):
    if kind == "stored":
        return stored(store, ident)
    upload = state.get(store, actor, ident, "upload", "uploaded")
    return FileSource(state.upload_file(store, ident), upload["_sha"], upload["size"])


@contextmanager
def snapshot(store, row, actor, check):
    """Copy from an authenticated open file, then decrypt only the private copy."""
    original = source(store, actor, row["source"], row["source_id"])
    size_check(original.size)
    if original.sha256 != row.get("_sha", original.sha256):
        problem("BACKUP_CHANGED", "検証時と異なるファイルです。")
    directory = state.control(store)
    state.ensure_space(directory, original.size)
    with tempfile.TemporaryDirectory(
        prefix="work-" + row["id"] + "-", dir=directory
    ) as tmp:
        from pathlib import Path

        path = Path(tmp) / "archive"
        original.copy(path, check)
        original.verify(check)
        row["_sha"] = original.sha256
        yield path
        if source(store, actor, row["source"], row["source_id"]) != original:
            problem("BACKUP_CHANGED", "処理中に保管記録が変更されました。")


def review(store, token, body):
    actor = administrator(store, token)
    with state.exclusive(store):
        row = state.new(
            store,
            actor,
            "review",
            source=body.source,
            source_id=body.source_id,
            verify_only=body.verify_only,
        )
        begin(store, actor, row)
        check = bulk_file_checkpoint(lambda: administrator(store, token))
        try:
            with snapshot(store, row, actor, check) as path:
                summary = backup_recovery.inspect_backup(
                    path,
                    body.passphrase.get_secret_value(),
                    maximum_bytes=state.EXPAND,
                    scratch=path.parent,
                    review_management=True,
                    check=check,
                )
            administrator(store, token)
            row.update(
                status="finished" if body.verify_only else "verified",
                summary=Summary.model_validate(summary).model_dump(by_alias=True),
                expires=store.clock() + state.LIFETIME,
            )
            if body.source == "upload":
                upload = state.get(store, actor, body.source_id, "upload", "uploaded")
                if body.verify_only:
                    state.end_upload(store, body.source_id, "discarded")
                else:
                    upload.update(expires=row["expires"])
                    state.write(store, upload)
        except state.EXPECTED as exc:
            finish(store, actor, row, exc)
            if isinstance(exc, WebUIError) and exc.status in (401, 403, 413, 422):
                raise
            problem(*cause(exc))
        finish(store, actor, row)
        return state.public(row)


def discard(store, token, ident):
    actor = administrator(store, token)
    with state.exclusive(store):
        row = state.get(store, actor, ident)
        if row["kind"] not in ("review", "upload"):
            state.denied()
        if row["status"] in {"verified", "uploaded"}:
            state.log(store, actor, row, "discard")
            if row["kind"] == "upload":
                state.end_upload(store, ident, "discarded")
            elif row["source"] == "upload":
                state.end_upload(store, row["source_id"], "discarded")
            row.update(status="discarded")
            state.write(store, row)
        return state.public(row)


def authorized_target(store, review, actor, row, password, check):
    parent = state.destination(store, row["id"])
    with snapshot(store, row, actor, check) as path:
        if review["expires"] <= store.clock():
            problem("BACKUP_EXPIRED", "検証期限を過ぎました。再検証してください。")
        state.ensure_space(
            parent.parent, review["summary"]["logical_bytes"] + path.stat().st_size
        )
        parent.mkdir(mode=0o700)
        report = backup_recovery.inspect_backup(
            path,
            password,
            maximum_bytes=state.EXPAND,
            output_directory=parent,
            scratch=path.parent,
            check=check,
        )
    if not report["ready_for_activation"]:
        state.denied()
    row.update(
        status="prepared",
        seal=state.seal_hash(parent / "restored"),
        summary=review["summary"],
        sessions=report["sessions_invalidated"],
        interrupted=len(report["interrupted_jobs"]),
        artifacts=report["artifacts"]["summary"],
    )


def authorize_start(store, restore, seal, row, check):
    folder = state.destination(store, restore["id"]) / "restored"
    if (
        folder.resolve() != folder
        or restore["seal"] != seal
        or state.seal_hash(folder) != seal
    ):
        problem("BACKUP_CHANGED", "固定記録が変更されています。起動許可はできません。")
    result = backup_restore_finalize.activate(folder, check=check)
    row.update(status="authorized", config=result["config"], seal=seal)


def mutation(store, token, body, ip, restore_id=None):
    """Commit reauthentication before file I/O. Return rotated credentials even on a failed attempt."""
    actor = administrator(store, token)
    kind = "activate" if restore_id else "restore"
    key = hashlib.sha256(
        (actor["user_id"] + ":" + body.request_key).encode()
    ).hexdigest()[:32]
    ref = restore_id or body.review_id
    fingerprint = hashlib.sha256(
        (kind + ref + getattr(body, "seal", "") + body.reason.strip()).encode()
    ).hexdigest()
    with state.exclusive(store):
        if (state.control(store) / (key + ".json")).exists():
            prior = state.get(store, actor, key, kind)
            if prior.get("_request") != fingerprint:
                problem("BACKUP_CONFLICT", "同じ受付キーで入力が変更されました。")
            return token, state.reconcile(store, prior)
        if restore_id:
            source_row = state.get(store, actor, ref, "restore")
            if (
                source_row["status"] != "prepared"
                or source_row.get("seal") != body.seal
                or state.activation_state(store, source_row) != "prepared"
            ):
                problem(
                    "BACKUP_CHANGED", "復元記録・起動許可の状態を再確認してください。"
                )
        else:
            source_row = state.get(store, actor, ref, "review", "verified")

        def accept(db, current):
            if not state.owned(source_row, current):
                state.denied()
            if db.execute(
                "SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested') AND json_extract(payload,'$.kind')='backup-create'"
            ).fetchone():
                state.busy()
            return None, dict(request=key, target=ref)

        fresh, _ = store._admin_mutation(
            token,
            body.current_password.get_secret_value(),
            body.reason,
            ip,
            "backup." + kind + ".accept",
            accept,
        )
        row = state.new(
            store,
            actor,
            kind,
            restore_id=restore_id or key,
            _request=fingerprint,
            source=source_row["source"],
            source_id=source_row["source_id"],
            _sha=source_row["_sha"],
            reason=body.reason.strip(),
        )
        row["id"] = key
        state.write(store, row)

        def valid():
            current = administrator(store, fresh)
            if not state.owned(row, current):
                state.denied()

        try:
            valid()
            if restore_id:
                authorize_start(store, source_row, body.seal, row, valid)
            else:
                source_row.update(status="consumed")
                state.write(store, source_row)
                authorized_target(
                    store,
                    source_row,
                    actor,
                    row,
                    body.passphrase.get_secret_value(),
                    bulk_file_checkpoint(valid),
                )
                if row["source"] == "upload":
                    state.end_upload(store, row["source_id"], "consumed")
            valid()
        except state.EXPECTED as exc:
            # A failed directory sync can follow the removal of the guard.
            # Never tell the operator to retry an authorization that took effect.
            if restore_id and state.activation_state(store, source_row) == "authorized":
                row.update(
                    status="unknown",
                    code="BACKUP_INTERRUPTED",
                    message="起動許可記録があります。再送せず復元 ID と履歴を照合してください。",
                )
                finish(store, actor, row)
            else:
                finish(store, actor, row, exc)
        else:
            finish(store, actor, row)
        valid()
        return fresh, state.public(row)
