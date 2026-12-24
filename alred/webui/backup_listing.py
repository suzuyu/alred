"""Read only the current state's receipts. Never enumerate a requested filesystem path."""

from datetime import datetime
from functools import lru_cache
import json
from pathlib import Path
import re

from pydantic import ValidationError

from .. import backup_requests
from .backup_models import BackupOptionsReply, BackupReceiptReply
from .config import WebUIError, read_private
from .large_files import FileSource


def file_source(record, receipt, ident):
    path = Path(receipt.get("output", ""))
    if (
        receipt.get("phase") != "COMPLETED"
        or receipt.get("verified_files") is not True
        or not path.is_absolute()
        or path.parent != Path(record["output_directory"])
        or not re.fullmatch(
            r"alred-backup-[0-9]{8}T[0-9]{6}Z-(?:management|management-config|management-latest|full)-"
            + ident
            + r"\.tar\.gz\.zip",
            path.name,
        )
        or type(receipt.get("encrypted_bytes")) is not int
        or receipt["encrypted_bytes"] <= 0
        or not isinstance(receipt.get("sha256"), str)
        or not re.fullmatch("[0-9a-f]{64}", receipt["sha256"])
    ):
        raise WebUIError("WEBUI_BACKUP", "検証済み backup 出力がありません。", 409)
    return FileSource(path, receipt["sha256"], receipt["encrypted_bytes"])


def stored(settings, ident):
    record = backup_requests.load(settings, ident)
    receipt = json.loads(
        read_private(
            settings.state / "backup-plans" / (ident + ".result.json"),
            maximum=65536,
            single_link=True,
        )
    )
    if not isinstance(receipt, dict):
        raise WebUIError("WEBUI_BACKUP", "作成記録を確認してください。", 409)
    return file_source(record, receipt, ident)


def row(store, path, ident):
    try:
        record = backup_requests.load(store, ident)
        options = BackupOptionsReply.model_validate(record["options"], strict=True)
        at = datetime.fromisoformat(record["created_at"]).timestamp()
        raw = json.loads(read_private(path, maximum=65536, single_link=True))
        if not isinstance(raw, dict):
            raise ValueError()
        data = BackupReceiptReply.model_validate(dict(raw, plan_id=ident), strict=True)
        data.options = options
        data.planned_at = at
        data.availability = "unavailable"
        if data.phase == "COMPLETED":
            file_source(record, raw, ident)
            data.availability = "unchecked"
        return data
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        WebUIError,
        ValidationError,
        RecursionError,
    ):
        return BackupReceiptReply(
            plan_id=ident, phase="UNKNOWN", output="", availability="invalid"
        )


@lru_cache(maxsize=256)
def _listed_digest(source, signature):
    # Display only. Downloads and recovery always verify independently.
    source.verify()
    return "matched"


def receipts(store, limit, offset, query, inspect=False):
    items = []
    for path in (store.state / "backup-plans").glob("*.result.json"):
        ident = path.name.removesuffix(".result.json")
        if not re.fullmatch("[0-9a-f]{32}", ident):
            continue
        item = row(store, path, ident)
        if (
            query.casefold()
            in " ".join(
                [ident, item.phase, item.options.profile if item.options else ""]
            ).casefold()
        ):
            items.append(item)
    items.sort(
        key=lambda v: (v.snapshot_at or v.planned_at or 0, v.plan_id), reverse=True
    )
    page = items[offset : offset + limit]
    for item in page:
        if item.availability == "unchecked":
            path = Path(item.output)
            if path.is_symlink() or any(p.is_symlink() for p in path.parents):
                item.availability = "invalid"
            elif not path.exists():
                item.availability = "missing"
            else:
                try:
                    info = path.stat()
                    item.availability = (
                        "unchecked"
                        if info.st_size == item.encrypted_bytes and path.is_file()
                        else "changed"
                    )
                    if inspect and item.availability == "unchecked":
                        item.availability = _listed_digest(
                            FileSource(path, item.sha256, item.encrypted_bytes),
                            (
                                info.st_dev,
                                info.st_ino,
                                info.st_size,
                                info.st_mtime_ns,
                                info.st_ctime_ns,
                            ),
                        )
                except WebUIError:
                    item.availability = "changed"
                except OSError:
                    item.availability = "invalid"
    return [i.model_dump(exclude_none=True) for i in page], len(items)
