"""Verified command byte ranges generated alongside immutable host logs."""

import json

from .collection_catalog import CatalogError, encoded, sha

MAX_INDEX = 2 * 1024**2


def invalid(
    message="ログのコマンド境界情報が不正です。元 Manifest から再登録してください。",
):
    raise CatalogError("COLLECTION_LOG_INDEX", message)


def validate(record, index):
    if (
        not isinstance(index, dict)
        or set(index) != {"schema_version", "record_id", "raw_sha256", "commands"}
        or index["schema_version"] != 1
        or type(index["schema_version"]) is not int
        or index["record_id"] != record["id"]
        or index["raw_sha256"] != record["object"]["sha256"]
        or not isinstance(index["commands"], list)
        or len(index["commands"]) > 10000
    ):
        invalid()
    seen, end = set(), 0
    for entry in index["commands"]:
        if not isinstance(entry, dict) or set(entry) != {
            "id",
            "status",
            "start",
            "end",
            "sha256",
        }:
            invalid()
        cid = entry["id"]
        if (
            not isinstance(cid, str)
            or not cid
            or len(cid) > 256
            or any(ord(c) < 32 for c in cid)
            or cid in seen
        ):
            invalid()
        seen.add(cid)
        if (
            entry["status"]
            not in ("success", "failed", "cancelled", "unknown", "skipped")
            or type(entry["start"]) is not int
            or type(entry["end"]) is not int
            or not end <= entry["start"] <= entry["end"] <= record["object"]["size"]
            or not isinstance(entry["sha256"], str)
            or len(entry["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in entry["sha256"])
        ):
            invalid()
        end = entry["end"]
    return index


def publish(catalog, record, commands):
    value = validate(
        record,
        dict(
            schema_version=1,
            record_id=record["id"],
            raw_sha256=record["object"]["sha256"],
            commands=commands,
        ),
    )
    data = encoded(value)
    if len(data) > MAX_INDEX:
        invalid("コマンド境界情報が 2 MiB を超えています。")
    with catalog.lock.guard():
        directory = catalog.path("log-index")
        directory.mkdir(mode=0o700, exist_ok=True)
        catalog.safe(directory, directory=True)
        path = directory / (record["id"] + ".json")
        if path.exists():
            if catalog.read(path, MAX_INDEX) != data:
                invalid(
                    "同じログのコマンド境界情報が異なります。原本と Manifest を確認してください。"
                )
        else:
            catalog.atomic(path, data)
    return value


def load(catalog, record):
    path = catalog.path("log-index/" + record["id"] + ".json")
    if not path.exists():
        return None
    try:
        return validate(record, json.loads(catalog.read(path, MAX_INDEX)))
    except (ValueError, UnicodeError) as exc:
        raise CatalogError(
            "COLLECTION_LOG_INDEX", "コマンド境界情報の形式を確認してください。"
        ) from exc


def command_body(catalog, record, raw, command_id):
    index = load(catalog, record)
    if index is None:
        invalid(
            "コマンド境界が未登録です。全文比較を使うか、元 Manifest から collection-index sync で再登録してください。"
        )
    entry = next((c for c in index["commands"] if c["id"] == command_id), None)
    if entry is None or entry["status"] != "success":
        invalid(
            "両世代に同じ command ID の成功応答が必要です。コマンド・取得世代を変更してください。"
        )
    body = raw[entry["start"] : entry["end"]]
    if sha(body) != entry["sha256"]:
        invalid("コマンド本文と境界情報の hash が一致しません。")
    return body


def comparison_body(catalog, record, raw):
    """Remove generated management headers, retaining command identity/status/body."""
    index = load(catalog, record)
    if index is None or not index["commands"]:
        return raw
    parts = []
    for entry in index["commands"]:
        body = raw[entry["start"] : entry["end"]]
        if sha(body) != entry["sha256"]:
            invalid("コマンド本文と境界情報の hash が一致しません。")
        parts.append(
            f"\n! command-id: {entry['id']} / status: {entry['status']}\n".encode()
            + body
        )
    return b"".join(parts)
