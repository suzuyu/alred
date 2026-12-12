"""Safe SQLite diagnostics without SQL, bound values or filesystem paths."""

import logging
import sqlite3

# CLI collection attaches a FileHandler to the "alred" logger. Server
# diagnostics must not append to an already sealed collection artifact.
LOGGER_NAME = "alred_webui.storage"


def describe(exc, request_id):
    code = getattr(exc, "sqlite_errorcode", None)
    primary = code & 255 if isinstance(code, int) else None
    messages = {
        sqlite3.SQLITE_BUSY: "管理データを別の処理が使用中です。少し待って状態を更新してください。予約確定時の場合は、予約一覧を確認してから再操作してください。",
        sqlite3.SQLITE_LOCKED: "管理データの参照・更新が競合しています。少し待って状態を更新してください。予約確定時の場合は、予約一覧を確認してから再操作してください。",
        sqlite3.SQLITE_FULL: "管理データの保存領域が不足しています。管理者がディスク容量・利用上限を確認してください。",
        sqlite3.SQLITE_READONLY: "管理データの保存先に書き込めません。管理者が所有者・書込権限・読み取り専用状態を確認してください。",
        sqlite3.SQLITE_CANTOPEN: "管理データを開けません。管理者が保存先・アクセス権・マウント状態を確認してください。",
        sqlite3.SQLITE_CORRUPT: "管理データの整合性エラーです。管理者が保存先とバックアップを確認してください。",
        sqlite3.SQLITE_NOTADB: "管理データを SQLite として読み取れません。管理者が保存先とバックアップを確認してください。",
    }
    # Exception text can contain SQL values or private paths. Log only a
    # numeric SQLite result and the server-generated request ID.
    logging.getLogger(LOGGER_NAME).error(
        "WEBUI_STORAGE_UNAVAILABLE request_id=%s sqlite_code=%s", request_id, code
    )
    message = messages.get(primary, "管理データを保存・参照できません。管理者が request_id に対応するサーバーログと実行版を確認してください。")
    return message + (f" [SQLite code: {code}]" if isinstance(code, int) else "")


from contextvars import ContextVar
import os
import threading
import time

REQUEST_ID = ContextVar("webui_storage_request", default="background")
COMPONENTS = {"store", "reference", "inventory", "preview", "enqueue"}
_BACKGROUND = {}
_BACKGROUND_LOCK = threading.Lock()


def transaction_diagnostic(component, began, acquired, finished, outcome, code):
    wait_ms = ((acquired or finished) - began) * 1000
    hold_ms = (finished - acquired) * 1000 if acquired is not None else 0
    if max(wait_ms, hold_ms) < 1000 and outcome in {"commit", "rollback"} and code is None:
        return
    try:
        component = component if component in COMPONENTS else "store"
        count = 1
        if REQUEST_ID.get() == "background":
            # Bounded keys: never retain request IDs, paths or arbitrary error text.
            key = (component, code & 255 if isinstance(code, int) else None, outcome)
            with _BACKGROUND_LOCK:
                now = time.monotonic()
                previous, count = _BACKGROUND.get(key, (now - 60, 0))
                count += 1
                if now - previous < 60:
                    _BACKGROUND[key] = (previous, count)
                    return
                if len(_BACKGROUND) >= 64 and key not in _BACKGROUND:
                    _BACKGROUND.clear()
                _BACKGROUND[key] = (now, 0)
        logging.getLogger(LOGGER_NAME).warning(
            "WEBUI_TRANSACTION component=%s request_id=%s pid=%s thread=%s wait_ms=%.1f hold_ms=%.1f outcome=%s sqlite_code=%s count=%s",
            component, REQUEST_ID.get(), os.getpid(), threading.get_ident(), wait_ms, hold_ms, outcome, code, count,
        )
    except Exception:
        # Diagnostics must neither turn committed work into failure nor hide its original error.
        pass
