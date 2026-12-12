"""Shared preview writers versus an exclusive Web backup, with no wait cycle."""
from contextlib import contextmanager
import os
from pathlib import Path
import fcntl
import stat


@contextmanager
def barrier(state, *, exclusive=False):
    path = Path(state) / 'preview-writers.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError('Invalid private preview barrier')
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)
