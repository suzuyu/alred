"""Private standalone SQLite transaction for Containerlab metadata CLI adapters."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat

from .clab_servers import ServerError
from .runtime_capacity import inspect_capacity


def _existing(path):
    """Validate an existing private store without creating directories/files."""
    if path.resolve() != path:
        raise ServerError('管理 store は symlink のない保存先を指定してください。')
    parent = path.parent.lstat()
    info = path.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077
            or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
            or os.name == 'posix' and (parent.st_uid != os.getuid() or info.st_uid != os.getuid())):
        raise ServerError('管理 store は実行 user 専用 directory の私有 regular file にしてください。')
    return info.st_dev, info.st_ino


@contextmanager
def readonly(filename):
    """Snapshot read alongside a Web writer; never BEGIN IMMEDIATE or initialize.

    Do not use immutable=1: a Web store may have committed WAL changes. Hold a
    descriptor and validate the path identity before and after SQLite access.
    """
    path = Path(filename).absolute()
    expected = _existing(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    db = None
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != expected:
            raise ServerError('参照中に管理 store が変更されました。', 'CLAB_SERVER_CONFLICT')
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)
        if _existing(path) != expected:
            raise ServerError('参照中に管理 store が変更されました。', 'CLAB_SERVER_CONFLICT')
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield db
        if _existing(path) != expected:
            raise ServerError('参照中に管理 store が変更されました。', 'CLAB_SERVER_CONFLICT')
    finally:
        if db is not None:
            db.close()
        os.close(fd)


@contextmanager
def transaction(filename):
    from .webui.config import private_directory
    path = Path(filename).absolute()
    if path.parent.resolve() != path.parent or path.is_symlink():
        raise ServerError('管理 store は symlink のない保存先を指定してください。')
    private_directory(path.parent)
    if inspect_capacity(path.parent, 65536)['status'] not in {'ok', 'warning'}:
        raise ServerError('管理 store の保護空き容量を確保できません。', 'CLAB_SERVER_CAPACITY')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        info = path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                or (os.name == 'posix' and info.st_uid != os.getuid())):
            raise ServerError('管理 store は所有者のみ読書きできる通常 file にしてください。')
    db = sqlite3.connect(path, timeout=1)
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            yield db
    finally:
        db.close()
