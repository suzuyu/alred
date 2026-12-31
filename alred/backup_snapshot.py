"""Private consistent backup materialization. Caller owns all quiescence locks."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import time

from .backup_crypto import capacity, source
from .runtime_capacity import DEFAULT


class BackupSnapshotError(ValueError):
    code = 'BACKUP_SNAPSHOT'


def fail(message):
    raise BackupSnapshotError(message)


def _member_characters(value):
    if re.fullmatch(r'[A-Za-z0-9_./-]+', value):
        return True
    # Preserve the signed timezone in the immutable ID of an imported Lab input.
    return bool(re.fullmatch(
        r'projects/[A-Za-z0-9_-]+/labs/[A-Za-z0-9_.-]+/generations/[a-f0-9]{32}/'
        r'inputs/evidence/digital-twin-[0-9]{8}T[0-9]{6}\+[0-9]{4}-[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+',
        value,
    ))


def relative(value):
    if (not isinstance(value, str) or len(value) > 1024 or not _member_characters(value)
            or value.startswith('/') or any(v in {'', '.', '..'} for v in value.split('/'))
            or PurePosixPath(value).parts[0] not in {'web', 'projects', 'settings', 'protected'}):
        fail('backup member は許可された相対 root 内の安全な path にしてください。')
    return value


def private_parents(root, target):
    """Unlike mkdir(parents=True), enforce private mode for every new ancestor."""
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        current.mkdir(mode=0o700, exist_ok=True)
        info = current.lstat()
        import stat
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            fail('snapshot／復元先の directory 権限を確認してください。')


def _integrity(path):
    # No immutable=1: the copy must genuinely be standalone with no live WAL.
    try:
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                fail('SQLite snapshot の整合検査に失敗しました。')
    except sqlite3.DatabaseError as exc:
        raise BackupSnapshotError('SQLite snapshot が破損または未完成です。') from exc


def capture(folder, members, metadata, *, check, policy=DEFAULT):
    """Capture an explicit plan; never scan arbitrary homes or infer latest by mtime.

    members: [{source: Path, path: archive relative name, kind: file|sqlite,
               category: nonsecret logical category}]. The caller MUST hold the
    writer barriers for Web, Projects, catalog and Git throughout this operation.
    """
    folder = Path(folder).absolute()
    if folder.exists() or folder.is_symlink() or folder.parent.resolve() != folder.parent:
        fail('snapshot は実ディレクトリ配下の新しい保存先に作成してください。')
    if not isinstance(members, list) or not members or len(members) > 100000:
        fail('snapshot の対象件数は 1〜100,000 件です。')
    names = set()
    for item in members:
        name = relative(item['path'])
        if name in names or item['kind'] not in {'file', 'sqlite'}:
            fail('snapshot の path 重複または用途が不正です。')
        names.add(name)
    check()
    folder.mkdir(mode=0o700)
    entries = []
    # Keep partial snapshots private for caller-owned cleanup; never mark them ready.
    for item in members:
        check()
        target = folder / item['path']
        private_parents(folder, target.parent)
        path = Path(item['source']).absolute()
        with source(path) as (incoming, info):
            capacity(folder, info.st_size * 2 + 2 * 1024**2, policy)
            if item['kind'] == 'sqlite':
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                os.close(fd)
                def progress(status, remaining, total):
                    check()
                    capacity(folder, max(remaining, 0) * 65536 + 1024**2, policy)
                with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1) as original:
                    with sqlite3.connect(target) as copied:
                        original.backup(copied, pages=256, progress=progress, sleep=0.05)
                        if item["path"] == "web/accounts.sqlite3" and copied.execute("SELECT 1 FROM sqlite_master WHERE name='ai_settings'").fetchone():
                            from .webui.ai_store import scrub
                            copied.execute("PRAGMA secure_delete=ON")
                            scrub(copied)
                            copied.commit()
                            copied.execute("VACUUM")
                            copied.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                _integrity(target)
            else:
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                digest, count = hashlib.sha256(), 0
                with os.fdopen(fd, 'wb') as copied:
                    while True:
                        check()
                        capacity(folder, 2 * 1024**2, policy)
                        block = incoming.read(min(1024**2, info.st_size - count + 1))
                        if not block:
                            break
                        count += len(block)
                        if count > info.st_size:
                            fail('snapshot 中に file が増加しました。')
                        copied.write(block); digest.update(block)
                    copied.flush(); os.fsync(copied.fileno())
                after = os.fstat(incoming.fileno())
                if count != info.st_size or (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    fail('snapshot 中に file が変更されました。')
            check()
        with target.open('rb') as copied:
            digest = hashlib.file_digest(copied, 'sha256').hexdigest()
            os.fsync(copied.fileno())
        entries.append(dict(path=item['path'], kind=item['kind'], category=item['category'],
                            size=target.stat().st_size, sha256=digest))
    check()
    return dict(schema_version=1, snapshot_at=time.time(), metadata=metadata, files=entries,
                restores_runtime=False, requires_restore_finalize=True)
