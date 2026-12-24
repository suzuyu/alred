"""Safe SQLite diagnostics without SQL, bound values or filesystem paths."""

import logging
import sqlite3

# CLI collection attaches a FileHandler to the "alred" logger. Server
# diagnostics must not append to an already sealed collection artifact.
LOGGER_NAME = "alred_webui.storage"


_AUTH_ENDPOINTS = {
    "/api/v1/auth/csrf": "login_challenge",
    "/api/v1/auth/login": "login",
    "/api/v1/auth/me": "session",
}


_CHAT_ENDPOINTS = {
    "/api/v1/projects/{project_id}/ai/conversations": "ai_open",
    "/api/v1/ai/conversations/{cid}/preview": "ai_preview",
    "/api/v1/ai/conversations/{cid}/turns": "ai_enqueue",
    "/api/v1/ai/turns/{tid}": "ai_status",
    "/api/v1/ai/conversations/{ident}": "ai_history_detail",
}


def busy_status(exc, route):
    code = getattr(exc, "sqlite_errorcode", None)
    return (
        _CHAT_ENDPOINTS.get(route) in {"ai_status", "ai_history_detail"}
        and isinstance(code, int)
        and code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    )


def describe(exc, request_id, route=None):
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
    operation = _AUTH_ENDPOINTS.get(route, "other")
    if operation != "other" and primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        messages[primary] = (
            "管理データが使用中のためログイン状態を確認できません。"
            "少し待って画面を再読み込みし、ログイン画面が表示された場合だけ再度ログインしてください。"
        )
    if route in _CHAT_ENDPOINTS:
        operation = _CHAT_ENDPOINTS[route]
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if operation == "ai_history_detail":
                advice = "保存した回答を確認できません。質問を再送せず、少し待って履歴を再取得してください。"
            elif operation == "ai_status":
                advice = "回答の状態を取得できません。質問を再送せず、少し待って状態を再取得するか、ベルの「すべて」から AI Chat を開いてください。"
            elif operation == "ai_enqueue":
                advice = "質問の受付状況をベルの「すべて」と「自分の利用状況」で確認してから再操作してください。"
            else:
                advice = "質問は推論先に送信していません。少し待って送信内容を再確認してください。"
            messages[primary] = "管理データを別の処理が使用中です。" + advice
    # Log only fixed operation names, the numeric code and server-generated ID.
    logging.getLogger(LOGGER_NAME).error(
        "WEBUI_STORAGE_UNAVAILABLE request_id=%s sqlite_code=%s operation=%s",
        request_id, code, operation,
    )
    message = messages.get(primary, "管理データを保存・参照できません。管理者が request_id に対応するサーバーログと実行版を確認してください。")
    return message + (f" [SQLite code: {code}]" if isinstance(code, int) else "")


from contextlib import contextmanager
from contextvars import ContextVar
import os
import threading
import time

REQUEST_ID = ContextVar("webui_storage_request", default="background")
COMPONENTS = {
    "store", "login", "password", "activity", "shutdown", "reference", "inventory",
    "preview", "enqueue", "ai_open", "ai_preview", "ai_enqueue", "ai_reserve",
    "ai_settle", "ai_answer", "startup_maintenance", "maintenance",
    "download_start", "download_complete", "report_audit", "artifact_audit", "viewer_audit",
}
_BACKGROUND = {}
_BACKGROUND_LOCK = threading.Lock()


_TIMED_ENDPOINTS = {
    **_AUTH_ENDPOINTS,
    **_CHAT_ENDPOINTS,
    "/api/v1/auth/activity": "activity",
    "/api/v1/auth/password": "password",
    "/api/v1/projects/{project_id}/offline-preview": "offline_preview",
    "/api/v1/temporary-analysis/offline-preview": "temporary_preview",
    "/api/v1/jobs/{ident}/download": "job_archive",
    "/api/v1/jobs/{ident}/route-viewer-access": "route_viewer_access",
    "/api/v1/jobs/{ident}/route-viewer": "route_viewer",
    "/api/v1/jobs/{ident}/artifacts": "job_artifacts",
    "/api/v1/jobs/{ident}/artifacts/{artifact_id}": "job_artifact",
    "/api/v1/projects/{project_id}/saved-results/{ident}/download": "saved_archive",
    "/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}": "saved_artifact",
    "/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}/report/{format}": "saved_report",
}


def request_diagnostic(route, elapsed):
    _slow_operation("WEBUI_REQUEST", _TIMED_ENDPOINTS.get(route, "other"), elapsed)


@contextmanager
def timed_stage(stage):
    started = time.monotonic()
    try:
        yield
    finally:
        operation = stage if stage in ("archive_lock", "download_hash", "report_write") else "other"
        _slow_operation("WEBUI_STAGE", operation, time.monotonic() - started)


def _slow_operation(event, operation, elapsed):
    if elapsed < 1:
        return
    try:
        logging.getLogger(LOGGER_NAME).warning(
            "%s operation=%s request_id=%s elapsed_ms=%.1f",
            event, operation, REQUEST_ID.get(), elapsed * 1000,
        )
    except Exception:
        # A logging failure must not change the response or mask an API error.
        pass


def transaction_diagnostic(component, began, acquired, finished, outcome, code, ending=None, closing=None):
    wait_ms = ((acquired if acquired is not None else finished) - began) * 1000
    hold_ms = (finished - acquired) * 1000 if acquired is not None else 0
    if max(wait_ms, hold_ms) < 1000 and outcome in {"commit", "rollback"} and code is None:
        return
    try:
        body_ms, finish_ms, close_ms = hold_ms, 0, 0
        if acquired is not None and ending is not None and closing is not None:
            body_ms = (ending - acquired) * 1000
            finish_ms = (closing - ending) * 1000
            close_ms = (finished - closing) * 1000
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
            "WEBUI_TRANSACTION component=%s request_id=%s pid=%s thread=%s wait_ms=%.1f hold_ms=%.1f outcome=%s sqlite_code=%s count=%s "
            "body_ms=%.1f finish_ms=%.1f close_ms=%.1f",
            component, REQUEST_ID.get(), os.getpid(), threading.get_ident(), wait_ms, hold_ms, outcome, code, count,
            body_ms, finish_ms, close_ms,
        )
    except Exception:
        # Diagnostics must neither turn committed work into failure nor hide its original error.
        pass
