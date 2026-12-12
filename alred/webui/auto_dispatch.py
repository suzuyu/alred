"""Children belong to one automatic worker and cannot be stolen by supervisor."""

from contextlib import contextmanager
from contextvars import ContextVar

_parent = ContextVar("overlay_auto_parent", default=None)


def bind(payload):
    parent = _parent.get()
    if parent:
        payload["auto_parent"] = parent
    return payload


def require_control(db, work):
    """An automatic parent owns dispatch between its child jobs as well."""
    from .overlay_operations import fail

    row = db.execute(
        "SELECT id FROM jobs WHERE json_extract(payload,'$.auto_work')=? AND state IN ('queued','running','cancel_requested','unknown')",
        (work,),
    ).fetchone()
    if row and row["id"] != _parent.get():
        fail("自動実行が進行中または結果不明です。中断と状態確認を完了してから手動実行してください。")


@contextmanager
def children(ident):
    token = _parent.set(ident)
    try:
        yield
    finally:
        _parent.reset(token)
