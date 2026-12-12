"""Saved collection history and Config comparison independent of Git."""

import difflib
from collections import Counter

from .collection_catalog import CatalogError
from .config_body import project_config
from .collection_export import sanitize_log


def history(service, hostname, *, kind="config", limit=50):
    if kind not in {"config", "log"} or type(limit) is not int or not 1 <= limit <= 200:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "履歴の種別・件数（1～200）を確認してください。"
        )
    ident = service.device(hostname)
    with service.catalog.lock.guard(), service.catalog.db() as db:
        records = db.execute(
            "SELECT id,at FROM records WHERE device=? AND kind=? AND status='success' AND at IS NOT NULL ORDER BY at DESC,id DESC LIMIT ?",
            (ident, kind, limit),
        ).fetchall()
        result = []
        for row in records:
            record = service.catalog.load(row[0], verify_content=False)
            if (
                record["device_id"] != ident
                or record["kind"] != kind
                or record["status"] != "success"
                or record["collected_at"] != row[1]
            ):
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY", "履歴と記録の対応が一致しません。"
                )
            result.append(
                {
                    key: record[key]
                    for key in ("id", "collected_at", "source_id", "status")
                }
            )
        return result


def compare(
    service,
    hostname,
    before,
    after,
    *,
    mode="sanitized",
    kind="config",
    command_id=None,
    comparison_offset=None,
):
    if kind not in {"config", "log"} or mode not in {"sanitized", "verbatim"}:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "比較対象・表示方式を確認してください。"
        )
    label = "Config" if kind == "config" else "収集ログ"
    if command_id is not None and kind != "log":
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "command ID は log 比較でのみ指定できます。"
        )
    ident = service.device(hostname)
    inputs = []
    missing = []
    for record_id in (before, after):
        record = service.catalog.load(record_id, verify_content=False)
        if (
            record["device_id"] != ident
            or record["kind"] != kind
            or record["status"] != "success"
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                f"同じ機器の成功した {label} を指定してください。",
            )
        if record["object"]["size"] > 16 * 1024**2:
            raise CatalogError(
                "CONFIG_DIFF_LIMIT",
                f"比較入力が 16 MiB を超えています。{label} を個別に取得してください。",
            )
        raw = service.catalog.content(record_id)
        if command_id is not None:
            from .log_command_index import command_body

            if comparison_offset is not None:
                from .log_command_index import load
                index = load(service.catalog, record)
                if index is None:
                    raise CatalogError("COLLECTION_LOG_INDEX", "コマンド境界が未登録です。全文比較を利用してください。")
                found = next((c for c in index["commands"] if c["id"] == command_id), None)
                if not found or found["status"] != "success":
                    missing.append("before" if record_id == before else "after")
                    raw = b""
                else:
                    raw = command_body(service.catalog, record, raw, command_id)
            else:
                raw = command_body(service.catalog, record, raw, command_id)
        elif kind == "log":
            from .log_command_index import comparison_body

            raw = comparison_body(service.catalog, record, raw)
        content = (
            project_config(raw, hostname=hostname, mode=mode).content
            if kind == "config"
            else sanitize_log(raw, record_id)
            if mode == "sanitized"
            else raw
        )
        inputs.append(content.decode("utf-8"))
    diff = text_diff(inputs, before, after, label=label)
    extra = {}
    if comparison_offset is not None:
        from .log_comparison_view import page
        if len(missing) == 2:
            raise CatalogError("COLLECTION_LOG_INDEX", "両側に選択したコマンドの成功ログがありません。")
        extra["comparison"] = dict(page(inputs[0], inputs[1], offset=comparison_offset), missing=missing)
    return dict(
        **extra,
        hostname=hostname,
        before_record=before,
        after_record=after,
        mode=mode,
        diff=diff,
    )


def text_diff(inputs, before, after, *, label="Config"):
    """Bounded comparison shared by saved revisions and sanitized Git blobs."""
    lines = [text.splitlines(keepends=True) for text in inputs]
    if any(len(side) > 100000 for side in lines):
        raise CatalogError(
            "CONFIG_DIFF_LIMIT",
            "比較入力が 10 万行を超えています。個別取得またはコマンド単位で比較してください。",
        )
    left, right = (Counter(side) for side in lines)
    popular_threshold = (
        len(lines[1]) // 100 + 1 if len(lines[1]) >= 200 else float("inf")
    )
    candidates = sum(
        count * right[line]
        for line, count in left.items()
        if right[line] <= popular_threshold
    )
    if candidates > 2000000:
        raise CatalogError(
            "CONFIG_DIFF_LIMIT",
            "一致行の候補が多すぎるため同期比較を中止しました。個別取得またはコマンド単位で比較してください。",
        )
    result, size = [], 0
    for line in difflib.unified_diff(
        lines[0],
        lines[1],
        fromfile=before,
        tofile=after,
    ):
        size += len(line.encode("utf-8"))
        if size > 4 * 1024**2:
            raise CatalogError(
                "CONFIG_DIFF_LIMIT",
                f"差分が 4 MiB を超えています。{label} を個別に取得してください。",
            )
        result.append(line)
    return "".join(result)
