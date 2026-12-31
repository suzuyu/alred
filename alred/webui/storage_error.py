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


_ATTACHMENTS = {
    "/api/v1/projects/{project_id}/lab-composition-attachments": "lab_attachments",
    "/api/v1/projects/{project_id}/lab-composition-device": "lab_device",
}


_JOB_READS = {
    "/api/v1/jobs/{ident}": "job_status",
    "/api/v1/jobs/{ident}/artifacts": "job_artifacts",
}

_LAB_ENDPOINTS = {
    "/api/v1/projects/{project_id}/lab-templates": "lab_templates",
    "/api/v1/projects/{project_id}/lab-history": "lab_history",
    "/api/v1/projects/{project_id}/lab-activity": "lab_activity",
    "/api/v1/projects/{project_id}/lab-policy": "lab_policy",
    "/api/v1/projects/{project_id}/lab-generation-draft": "lab_generation_draft",
    "/api/v1/projects/{project_id}/lab-composition-draft": "lab_draft",
    "/api/v1/lab-sources": "lab_sources",
    "/api/v1/lab-estimate": "lab_estimate",
    "/api/v1/projects/{project_id}/lab-selection": "lab_selection",
    "/api/v1/projects/{project_id}/lab-plan": "lab_plan",
    "/api/v1/projects/{project_id}/lab-update": "lab_update",
    "/api/v1/projects/{project_id}/lab-generation-comparison": "lab_generation_comparison",
    "/api/v1/projects/{project_id}/lab-package": "lab_package",
    "/api/v1/projects/{project_id}/lab-capacity": "lab_capacity",
    "/api/v1/projects/{project_id}/lab-plan-cli": "lab_plan_cli",
    "/api/v1/projects/{project_id}/lab-plan-jobs": "lab_plan_submit",
    "/api/v1/projects/{project_id}/lab-subnet-preview": "lab_subnet",
    "/api/v1/projects/{project_id}/inventory": "inventory",
    "/api/v1/admin/clab-server-routes": "clab_routes",
    "/api/v1/admin/image-preview-jobs": "image_preview",
    "/api/v1/admin/clab-images/defaults": "image_defaults",
    "/api/v1/admin/clab-servers": "clab_servers",
    "/api/v1/admin/clab-networks": "clab_networks",
    "/api/v1/projects/{project_id}/lab-networks": "lab_networks",
    "/api/v1/admin/clab-images": "clab_images",
    "/api/v1/admin/local-image-list": "image_list",
    "/api/v1/admin/image-status": "image_status",
    "/api/v1/admin/image-import-jobs": "image_import",
    "/api/v1/admin/image-uploads/{upload_id}/jobs": "image_register",
    "/api/v1/admin/image-load-jobs": "image_load",
}


def busy_status(exc, route, method="GET"):
    code = getattr(exc, "sqlite_errorcode", None)
    return (
        (
            (method == "GET" and _CHAT_ENDPOINTS.get(route) in {"ai_status", "ai_history_detail"})
            or (method == "GET" and route in _JOB_READS)
            or (method == "GET" and _LAB_ENDPOINTS.get(route) in {"lab_networks", "lab_history"})
            or (method == "POST" and route in _ATTACHMENTS)
        )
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
    operation = _TIMED_ENDPOINTS.get(route, "other")
    if operation == "lab_networks" and primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        messages[primary] = "管理データが使用中のため、管理網と予約を取得できません。"
    if route in _AUTH_ENDPOINTS and primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        messages[primary] = (
            "管理データが使用中のためログイン状態を確認できません。"
            "少し待って画面を再読み込みし、ログイン画面が表示された場合だけ再度ログインしてください。"
        )
    if route in _JOB_READS:
        operation = _JOB_READS[route]
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            messages[primary] = "管理データが使用中です。再実行せず、少し待って実行状態と結果を確認してください。"
    if route in _ATTACHMENTS:
        operation = _ATTACHMENTS[route]
        if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            messages[primary] = "管理データが使用中です。少し待って「機器情報を再取得」を押してください。" if operation == "lab_device" else (
                "管理データが使用中のため、接続候補を取得できませんでした。"
                "少し待って「候補を再取得」を押してください。"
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
    # Never include the exception message or concrete route.
    logging.getLogger(LOGGER_NAME).error(
        "WEBUI_STORAGE_UNAVAILABLE request_id=%s sqlite_code=%s operation=%s end_mono_ms=%.1f",
        request_id, code, operation, time.monotonic() * 1000,
    )
    message = messages.get(primary, "管理データを保存・参照できません。管理者が request_id に対応するサーバーログと実行版を確認してください。")
    return message + (f" [SQLite code: {code}]" if isinstance(code, int) else "")


from contextlib import contextmanager
from contextvars import ContextVar
import os
import threading
import time

REQUEST_ID = ContextVar("webui_storage_request", default="background")
IMAGE_ACCEPT_COMPONENTS = {
    "clab.image.accept": "image_register_accept",
    "clab.image.preview.accept": "image_preview_accept",
    "clab.image.load.accept": "image_load_accept",
    "clab.image.observe.accept": "image_observe_accept",
}
COMPONENTS = {
    *IMAGE_ACCEPT_COMPONENTS.values(),
    "clab_servers", "clab_images", "image_register", "image_preview", "image_load", "job-list-audit", "job_detail_audit",
    "lab_attachments", "lab_device", "store", "login", "password", "activity", "shutdown", "reference", "inventory",
    "preview", "enqueue", "ai_open", "ai_preview", "ai_enqueue", "ai_reserve",
    "ai_settle", "ai_answer", "startup_maintenance", "maintenance",
    "download_start", "download_complete", "report_audit", "artifact_audit", "viewer_audit",
}
_BACKGROUND = {}
_BACKGROUND_LOCK = threading.Lock()


_TIMED_ENDPOINTS = {
    **_LAB_ENDPOINTS,
    **_JOB_READS,
    "/api/v1/activity": "activity_center",
    "/api/v1/admin/image-uploads": "image_upload_begin",
    "/api/v1/admin/image-uploads/{upload_id}/chunk": "image_upload_chunk",
    "/api/v1/admin/image-uploads/{upload_id}/seal": "image_upload_seal",
    "/api/v1/branding": "branding",
    "/api/v1/display-settings": "display_settings",
    "/api/v1/preferences": "preferences",
    "/api/v1/info": "info",
    "/api/v1/scopes": "scopes",
    "/api/v1/waiting": "waiting",
    "/api/v1/jobs": "job_list",
    "/api/v1/jobs/{ident}/events": "job_events",
    **_AUTH_ENDPOINTS,
    **_CHAT_ENDPOINTS,
    **_ATTACHMENTS,
    "/api/v1/auth/activity": "activity",
    "/api/v1/auth/password": "password",
    "/api/v1/projects/{project_id}/offline-preview": "offline_preview",
    "/api/v1/temporary-analysis/offline-preview": "temporary_preview",
    "/api/v1/jobs/{ident}/download": "job_archive",
    "/api/v1/jobs/{ident}/route-viewer-access": "route_viewer_access",
    "/api/v1/jobs/{ident}/route-viewer": "route_viewer",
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


def image_input_diagnostic(elapsed):
    if elapsed < 1:
        return
    try:
        logging.getLogger(LOGGER_NAME).warning(
            "WEBUI_STAGE operation=image_input_save pid=%s elapsed_ms=%.1f end_mono_ms=%.1f",
            os.getpid(), elapsed * 1000, time.monotonic() * 1000,
        )
    except Exception:
        # A diagnostic must not change the outcome of preparing a worker input.
        pass


def background_error_fields(error):
    code = getattr(error, "sqlite_errorcode", None)
    return f"sqlite_code={code if type(code) is int else '-'} end_mono_ms={time.monotonic() * 1000:.1f}"


def image_worker_diagnostic(kind, error):
    if kind not in ("clab-image-register", "clab-image-load-preview", "clab-image-load", "clab-image-load-observe"):
        return
    if not isinstance(error, (sqlite3.OperationalError, OSError)):
        return
    try:
        sqlite_code = getattr(error, "sqlite_errorcode", None)
        errno = getattr(error, "errno", None)
        logging.getLogger(LOGGER_NAME).warning(
            "WEBUI_IMAGE_STORAGE operation=%s pid=%s sqlite_code=%s errno=%s",
            kind, os.getpid(), sqlite_code if type(sqlite_code) is int else "-",
            errno if type(errno) is int else "-",
        )
    except Exception:
        # Logging must never prevent the audited terminal transition.
        pass


def transaction_diagnostic(component, began, acquired, finished, outcome, code, ending=None, closing=None,
                           finish_cpu=None, changes=None):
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
            "body_ms=%.1f finish_ms=%.1f close_ms=%.1f finish_cpu_ms=%s changes=%s end_mono_ms=%.1f",
            component, REQUEST_ID.get(), os.getpid(), threading.get_ident(), wait_ms, hold_ms, outcome, code, count,
            body_ms, finish_ms, close_ms,
            "-" if finish_cpu is None else f"{finish_cpu * 1000:.1f}", changes if type(changes) is int else "-",
            finished * 1000,
        )
    except Exception:
        # Diagnostics must neither turn committed work into failure nor hide its original error.
        pass
