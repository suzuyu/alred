"""Bounded, provenance-preserving per-host log rendering from fixed manifests."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .collection_catalog import CatalogError
from .health.transcript import _clean_transcript


MAX_LINE = 1024 * 1024
MAX_LOG = 1024**3


def render_host_log(
    hostname, manifest, raw_root, output, *, check=lambda: None, command_index=None
):
    root = Path(raw_root).absolute()
    host = manifest["spec"]["hosts"][hostname]
    total = 0
    checked = 0
    body_digest = None

    def write(text):
        nonlocal total, checked
        raw = text.encode("utf-8")
        total += len(raw)
        if total > MAX_LOG:
            raise CatalogError(
                "COLLECTION_LOG_LIMIT", "統合ログが 1 GiB を超えています。"
            )
        if total - checked >= 1024 * 1024:
            check()
            checked = total
        output.write(raw)
        if body_digest is not None:
            body_digest.update(raw)

    def sequence(item):
        identifier, command = item
        match = re.match(r"^(\d+)[_-]", Path(command["file"]).name)
        return (
            int(match.group(1))
            if match
            else -1
            if identifier == "running_config"
            else 10**9,
            command.get("start_line", 0),
            identifier,
        )

    for number, (identifier, command) in enumerate(
        sorted(host["commands"].items(), key=sequence), 1
    ):
        check()
        metadata = dict(
            hostname=hostname,
            collection_id=manifest["metadata"]["collection_id"],
            sequence=number,
            command_id=identifier,
            command=command.get("command", identifier),
            status=command["status"],
            collected_at=command["collected_at"],
            source=command["file"],
            source_sha256=command["sha256"],
            source_order="canonical filename / line"
            if re.match(r"^\d+[_-]", Path(command["file"]).name)
            else "元の実行順は不明",
        )
        write(
            "\n### COLLECTION COMMAND "
            + json.dumps(metadata, ensure_ascii=False, sort_keys=True)
            + "\n"
        )
        byte_start = total
        body_digest = hashlib.sha256()

        def finish():
            if command_index is not None:
                command_index.append(
                    dict(
                        id=identifier,
                        status=command["status"],
                        start=byte_start,
                        end=total,
                        sha256=body_digest.hexdigest(),
                    )
                )

        if command["status"] != "success":
            write(
                "### FAILED "
                + json.dumps(
                    command.get("error", "取得失敗・未取得"), ensure_ascii=False
                )
                + "\n"
            )
            finish()
            body_digest = None
            continue
        path = Path(command["file"])
        path = path if path.is_absolute() else root / path
        if (
            ".." in path.parts
            or not path.is_relative_to(root)
            or any(p.is_symlink() for p in [path, *path.parents])
        ):
            raise CatalogError(
                "COLLECTION_INDEX_PATH", "command source が原本 root の外側です。"
            )
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.getuid()
                or before.st_size > MAX_LOG
            ):
                raise CatalogError(
                    "COLLECTION_LOG_LIMIT",
                    "command source の形式・サイズを確認してください。",
                )
            digest = hashlib.sha256()
            count = 0
            while chunk := stream.read(1024 * 1024):
                count += len(chunk)
                if count > MAX_LOG:
                    raise CatalogError(
                        "COLLECTION_LOG_LIMIT", "command source が大きすぎます。"
                    )
                digest.update(chunk)
                check()
            if digest.hexdigest() != command["sha256"]:
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY",
                    "command source の hash が一致しません。",
                )
            stream.seek(0)
            start, end = (
                command.get("output_start_line", 1),
                command.get("output_end_line"),
            )
            if (
                (end is None) != ("output_start_line" not in command)
                or end is not None
                and start > end + 1
            ):
                raise CatalogError(
                    "COLLECTION_INDEX_INVALID",
                    "command output の行範囲を確認してください。",
                )
            line_number = 0
            while raw := stream.readline(MAX_LINE + 1):
                line_number += 1
                if len(raw) > MAX_LINE:
                    raise CatalogError(
                        "COLLECTION_LOG_LIMIT",
                        "command output の 1 行が 1 MiB を超えています。",
                    )
                if line_number < start or end is not None and line_number > end:
                    continue
                try:
                    text = _clean_transcript(raw.decode("utf-8")).rstrip("\r\n")
                except UnicodeError as exc:
                    raise CatalogError(
                        "COLLECTION_INDEX_INVALID",
                        "command output が UTF-8 ではありません。",
                    ) from exc
                write("".join(c for c in text if ord(c) >= 32 or c == "\t") + "\n")
            if end is not None and start == end + 1:
                write("### EMPTY OUTPUT（応答本文なし）\n")
            after = os.fstat(stream.fileno())
            if (
                (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or end is not None
                and end > line_number
            ):
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY",
                    "command source が変更されたか行範囲が不正です。",
                )
        finish()
        body_digest = None
    return total
