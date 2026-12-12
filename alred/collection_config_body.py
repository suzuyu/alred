"""Isolate a single collector Config response for the shared catalog."""

import os
import stat

from .collection_catalog import CatalogError, sha
from .config_body import extract_eos_config, extract_nxos_config
from .route_diff.sections import prepare_sections
from .route_diff.domain import RouteInputError
from .config_body import ConfigBodyError
from .health.commands import normalize_command


def isolated_config(path, command, hostname, platform):
    # Mixed show logs still need their explicit import adapter. Do not slice
    # arbitrary caller-provided line ranges into a successful Config record.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_size > 64 * 1024**2
        ):
            raise CatalogError(
                "COLLECTION_INDEX_INVALID",
                "Config 原本の形式・所有者・容量を確認してください。",
            )
        raw = stream.read(64 * 1024**2 + 1)
        after = os.fstat(stream.fileno())
    if (
        len(raw) != before.st_size
        or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        or sha(raw) != command["sha256"]
    ):
        raise CatalogError(
            "COLLECTION_INDEX_INTEGRITY",
            "Config 原本の hash または読み取り中の変更を確認してください。",
        )
    try:
        sections = prepare_sections(raw).sections
    except RouteInputError as exc:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "Config の原本区切りを確認できません。"
        ) from exc
    if len(sections) != 1:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID",
            "単独の Config コマンド原本が必要です。混在ログは取込 adapter を使用してください。",
        )
    section = sections[0]
    if (
        command.get("source") != "alred_collect"
        or command.get("confidence") != "high"
        or normalize_command(command.get("command", "")) != "show running-config"
        or normalize_command(section.command) != "show running-config"
        or section.host != hostname
        or section.start != command.get("start_line")
        or section.end != command.get("end_line")
        or section.prompt + 1 != command.get("output_start_line")
        or section.end != command.get("output_end_line")
        or section.metadata.get("STATUS") != "OK"
        or section.metadata.get("COLLECTED_AT") != command.get("collected_at")
        or section.metadata.get("TRANSPORT") != command.get("transport")
    ):
        raise CatalogError(
            "COLLECTION_INDEX_INVALID",
            "Config のコマンド・機器・取得世代・行範囲が原本と一致しません。",
        )
    output = b"".join(raw.splitlines(keepends=True)[section.prompt : section.end])
    extractor = (
        extract_eos_config if platform in {"eos", "arista_eos"} else extract_nxos_config
    )
    try:
        extractor(output, hostname=hostname)
        # Keep the isolated device response (including the EOS Command header)
        # for existing Config/Git format detection and original downloads.
        return output
    except ConfigBodyError as exc:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "Config 本文の形式を確認してください。"
        ) from exc
