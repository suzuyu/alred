"""Shared readable log projection; never changes stored logs or invents prompts."""

import hashlib
import json
import os
import stat

from .collection_catalog import CatalogError
from .log_command_index import load

NOTICE = "! alred 統合ログ：コマンド見出しは収集記録から再構成しています。実際に受信したプロンプトではありません。\n"


def readable(catalog, record, target, *, check=lambda: None):
    """Return False for legacy logs without trustworthy display metadata."""
    index = load(catalog, record)
    if not index or not index["commands"]:
        return False
    source = catalog.object_path(record["object"]["sha256"])
    catalog.safe(source)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_size != record["object"]["size"]
        ):
            raise CatalogError(
                "COLLECTION_INDEX_INTEGRITY",
                "ログ原本の形式・サイズを確認してください。",
            )
        digest = hashlib.sha256()
        while chunk := stream.read(1024**2):
            check()
            digest.update(chunk)
        if digest.hexdigest() != record["object"]["sha256"]:
            raise CatalogError(
                "COLLECTION_INDEX_INTEGRITY", "ログ原本の hash が一致しません。"
            )
        entries = []
        previous = 0
        for entry in index["commands"]:
            check()
            length = entry["start"] - previous
            if not 0 < length <= 1024**2:
                return False
            stream.seek(previous)
            header = stream.read(length)
            prefix = b"\n### COLLECTION COMMAND "
            if not header.startswith(prefix) or not header.endswith(b"\n"):
                return False
            try:
                meta = json.loads(header[len(prefix) :])
            except (ValueError, UnicodeError):
                return False
            if (
                not isinstance(meta, dict)
                or meta.get("hostname") != record["hostname"]
                or meta.get("command_id") != entry["id"]
                or meta.get("status") != entry["status"]
            ):
                return False
            if any(
                not isinstance(meta.get(k, ""), str)
                or any(ord(c) < 32 for c in meta.get(k, ""))
                for k in ("command", "collected_at", "source_order")
            ):
                return False
            entries.append((entry, meta))
            previous = entry["end"]
        if previous != record["object"]["size"]:
            return False
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:

            def write(raw):
                output.write(raw)
                if output.tell() > 1024**3:
                    raise CatalogError(
                        "COLLECTION_LOG_LIMIT", "閲覧用ログが 1 GiB を超えています。"
                    )

            write(NOTICE.encode())
            for entry, meta in entries:
                check()
                command = meta.get("command")
                if command == entry["id"]:
                    command = None
                heading = (
                    f"{record['hostname']}# {command}"
                    if command
                    else f"[{entry['id']}] 実行コマンド未記録"
                )
                write(
                    f"\n! 取得日時: {meta.get('collected_at', '未記録')} / 状態: {entry['status']}\n! 表示順: {meta.get('source_order', '元の実行順は不明')}\n{heading}\n".encode()
                )
                stream.seek(entry["start"])
                remaining = entry["end"] - entry["start"]
                body_hash = hashlib.sha256()
                while remaining:
                    check()
                    body = stream.read(min(1024**2, remaining))
                    if not body:
                        raise CatalogError(
                            "COLLECTION_INDEX_INTEGRITY",
                            "ログ本文が途中で終わっています。",
                        )
                    remaining -= len(body)
                    body_hash.update(body)
                    write(body)
                if body_hash.hexdigest() != entry["sha256"]:
                    raise CatalogError(
                        "COLLECTION_INDEX_INTEGRITY",
                        "コマンド本文の hash が一致しません。",
                    )
            output.flush()
            os.fsync(output.fileno())
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise CatalogError(
                "COLLECTION_INDEX_INTEGRITY", "処理中にログ原本が変更されました。"
            )
    return True


def export_log(
    catalog,
    record,
    target,
    *,
    mode="sanitized",
    presentation="readable",
    check=lambda: None,
):
    """Shared CLI/Web export; projection then sanitization, bounded memory."""
    import tempfile
    from pathlib import Path
    from .collection_log_export import sanitize_file

    if mode not in {"sanitized", "verbatim"} or presentation not in {
        "readable",
        "technical",
    }:
        raise CatalogError(
            "COLLECTION_EXPORT_INVALID", "ログの表示形式を確認してください。"
        )
    source = catalog.object_path(record["object"]["sha256"])
    digest, size = record["object"]["sha256"], record["object"]["size"]
    catalog.capacity(size * 2 + 1024**2)
    with tempfile.TemporaryDirectory(
        prefix="log-projection-", dir=catalog.path("staging")
    ) as directory:
        projected = Path(directory) / "readable.txt"
        converted = presentation == "readable" and readable(
            catalog, record, projected, check=check
        )
        if converted:
            source = projected
            size = source.stat().st_size
            with source.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if mode == "sanitized":
            sanitize_file(source, target, digest, expected_size=size, check=check)
        else:
            catalog.safe(source)
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                outfd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(outfd, "wb") as output:
                    actual, total = hashlib.sha256(), 0
                    while chunk := stream.read(1024**2):
                        check()
                        actual.update(chunk)
                        total += len(chunk)
                        if total > size:
                            raise CatalogError(
                                "COLLECTION_INDEX_INTEGRITY",
                                "ログのサイズが変化しました。",
                            )
                        output.write(chunk)
                    if total != size or actual.hexdigest() != digest:
                        raise CatalogError(
                            "COLLECTION_INDEX_INTEGRITY", "ログの hash が一致しません。"
                        )
                    output.flush()
                    os.fsync(output.fileno())
    return dict(
        size=Path(target).stat().st_size,
        presentation="readable" if converted else "technical",
    )
