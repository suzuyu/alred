"""Common backup pipeline: freeze, snapshot, encrypt, verify, then publish."""
import os
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile

from .backup_archive import create, inspect_archive
from .backup_crypto import capacity, encrypt, decrypt, password, source
from .backup_snapshot import capture, fail, relative
from .runtime_capacity import DEFAULT, inspect_capacity


def estimate(members, output_directory, *, policy=DEFAULT, check=lambda: None):
    """No assumed compression ratio. All temporary copies share the output volume."""
    if not isinstance(members, list) or not 1 <= len(members) <= 100000:
        fail('backup 対象を 1〜100,000 file で指定してください。')
    categories, names, total = {}, set(), 0
    for member in members:
        check()
        name = relative(member['path'])
        if name in names or member['kind'] not in {'file', 'sqlite'}:
            fail('backup 対象の重複または用途が不正です。')
        names.add(name)
        path = Path(member['source']).absolute()
        with source(path) as (_, info):
            size = info.st_size
            if member['kind'] == 'sqlite':
                with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                    # Includes committed WAL pages, unlike main-file stat alone.
                    size = max(size, db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0])
        category = member['category']
        if not isinstance(category, str) or not category or len(category) > 64:
            fail('backup 容量分類が不正です。')
        row = categories.setdefault(category, dict(files=0, logical_bytes=0))
        row['files'] += 1; row['logical_bytes'] += size; total += size
    # snapshot + compressed + encrypted + decrypted + validation extraction.
    # Account for small-file tar/PAX and gzip/ZIP overhead, without promising a ratio.
    peak = total * 5 + (len(members) + 1) * 10240 + 96 * 1024**2
    return dict(files=len(members), categories=categories, logical_bytes=total,
                compressed_bytes=None, peak_additional_bytes=peak,
                capacity=inspect_capacity(output_directory, peak, policy), estimate_only=True)


def run(members, metadata, output, passphrase, *, barrier, validate, check,
        phase=lambda value: None, policy=DEFAULT):
    """Internal adapter boundary; roots/permissions must be fixed by the caller.

    barrier is a context factory; validate checks the accepted plan while frozen.
    check must not acquire writer locks held by barrier (e.g. Store.transaction).
    phase runs outside the barrier, so Web adapters can persist progress there.
    This validates backup files but does not activate a restored Web instance.
    """
    password(passphrase)
    output = Path(output).absolute()
    if output.exists() or output.is_symlink() or output.parent.resolve() != output.parent:
        fail('backup は実 directory 配下の新しい file に保存してください。')
    if not callable(barrier) or not callable(validate):
        fail('backup の書込停止と計画再検証が必要です。')
    summary = estimate(members, output.parent, policy=policy, check=check)
    capacity(output.parent, summary['peak_additional_bytes'], policy)
    temporary = Path(tempfile.mkdtemp(prefix='.alred-backup-', dir=output.parent))
    published = False
    active_error = None
    try:
        phase('snapshot'); check()
        with barrier():
            validate()
            manifest = capture(temporary / 'snapshot', members, metadata, check=check, policy=policy)
            # Earlier members may have changed during a later copy (external editor).
            # Revalidate the complete accepted selection before releasing barriers.
            validate()
        total = sum(e['size'] for e in manifest['files'])
        capacity(output.parent, total * 4 + len(members) * 8192 + 96 * 1024**2, policy)
        phase('compress'); check()
        plaintext = temporary / 'backup.tar.gz'
        create(temporary / 'snapshot', manifest, plaintext, check=check, policy=policy)
        phase('encrypt'); check()
        encrypted = temporary / 'backup.tar.gz.zip'
        encryption = encrypt(plaintext, encrypted, passphrase, check=check, policy=policy)
        phase('verify'); check()
        decrypted = temporary / 'verify.tar.gz'
        decrypt(encrypted, decrypted, passphrase, maximum_bytes=plaintext.stat().st_size, check=check, policy=policy)
        inspect_archive(decrypted, temporary / 'verified', maximum_bytes=max(total, 1), check=check, policy=policy)
        digest = hashlib.sha256()
        with source(encrypted) as (incoming, _):
            while chunk := incoming.read(1024**2):
                check()
                digest.update(chunk)
        check()
        # Exclusive publication: concurrent output creation must never be replaced.
        os.link(encrypted, output)
        published = True
        fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return dict(schema_version=1, output=str(output), snapshot_at=manifest['snapshot_at'],
                    files=len(members), logical_bytes=total, encrypted_bytes=output.stat().st_size,
                    sha256=digest.hexdigest(),
                    format=encryption['format'], verified_files=True, activated=False)
    except BaseException as exc:
        active_error = exc
        if published:
            try:
                # Only retract the inode we published. Never unlink an output
                # that another process replaced after our exclusive link.
                if output.samefile(encrypted):
                    output.unlink()
            except OSError as cleanup:
                exc.add_note(f'backup 公開失敗後の出力整理を確認してください: {type(cleanup).__name__}')
        raise
    finally:
        try:
            shutil.rmtree(temporary)
        except OSError as cleanup:
            if active_error is None:
                raise
            active_error.add_note(f'private staging の整理を確認してください: {temporary} ({type(cleanup).__name__})')
