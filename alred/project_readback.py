"""Explicit synchronous readback while an owner holds a Project write lock.

Only the publishing caller lends its already-held connection. No other task,
thread or process may use this context, and nested writers remain locked out.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import threading
import asyncio

_owned = ContextVar('alred_project_readback', default=None)


def owner():
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return os.getpid(), threading.get_ident(), task


@contextmanager
def readback(project, db):
    # Private common-service handoff, never an API input. The caller must be
    # inside project.locked(). Readers borrow, never commit/close the owner DB.
    value = (*owner(), project.root, db)
    token = _owned.set(value)
    try:
        yield
    finally:
        _owned.reset(token)


def connection(project):
    value = _owned.get()
    if value is None or value[:4] != (*owner(), project.root):
        return None
    return value[4]


@contextmanager
def readonly(db):
    prior = db.execute('PRAGMA query_only').fetchone()[0]
    db.execute('PRAGMA query_only=ON')
    try:
        yield db
    finally:
        db.execute('PRAGMA query_only='+str(prior))
