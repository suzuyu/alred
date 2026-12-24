"""Bounded audit queries and export shared by Web and local administration CLI."""

from __future__ import annotations

import base64
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import shlex
import stat
import sys
import time

from .config import WebUIError, read_private

MAX_EXPORT_ROWS = 10000
MAX_EXPORT_BYTES = 8 * 1024 * 1024
COLUMNS = ("id", "at", "actor", "username", "action", "outcome", "detail")


def invalid(message="監査ログの検索条件を確認してください。"):
    raise WebUIError("WEBUI_AUDIT_INPUT", message, 422)


def timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            invalid("日時は timezone 付き ISO 8601 で指定してください。")
        return parsed.timestamp()
    except (ValueError, OverflowError):
        invalid("日時は timezone 付き ISO 8601 で指定してください。")


@dataclass(frozen=True)
class Filters:
    start: str | None = None
    end: str | None = None
    actor: str = ""
    action: str = ""
    outcome: str = ""

    def conditions(self):
        clauses, values = [], []
        start, end = timestamp(self.start), timestamp(self.end)
        if start is not None and end is not None and start >= end:
            invalid("終了日時は開始日時より後にしてください。")
        for field, op, value in (("a.at", ">=", start), ("a.at", "<", end)):
            if value is not None:
                clauses.append(f"{field} {op} ?")
                values.append(value)
        for name in ("actor", "action", "outcome"):
            value = getattr(self, name)
            if len(value) > 128 or any(ord(c) < 32 for c in value):
                invalid()
            if value:
                if name == "actor":
                    clauses.append(
                        "(instr(lower(coalesce(a.actor,'')),lower(?))>0 OR instr(lower(coalesce(u.username,'')),lower(?))>0)"
                    )
                    values.extend([value, value])
                elif name == "action":
                    clauses.append("instr(lower(a.action),lower(?))>0")
                    values.append(value)
                else:
                    clauses.append("a.outcome=?")
                    values.append(value)
        return clauses, values


def query(
    db,
    filters,
    *,
    limit=50,
    snapshot_id=None,
    snapshot_hash=None,
    before_id=None,
    exporting=False,
):
    maximum = MAX_EXPORT_ROWS if exporting else 200
    if type(limit) is not int or not 1 <= limit <= maximum:
        invalid()
    for value in (snapshot_id, before_id):
        if value is not None and (
            type(value) is not int or not 0 <= value <= 2**63 - 1
        ):
            invalid()
    clauses, values = filters.conditions()
    supplied = snapshot_id is not None
    if before_id is not None and not supplied:
        invalid("ページ移動には snapshot_id と snapshot_hash を指定してください。")
    if supplied != (snapshot_hash is not None):
        invalid("snapshot_id と snapshot_hash は一緒に指定してください。")
    if not supplied:
        snapshot_id = db.execute("SELECT coalesce(max(id),0) FROM audit").fetchone()[0]
    anchor = db.execute(
        "SELECT id,at,actor,action,outcome,detail FROM audit WHERE id=?", (snapshot_id,)
    ).fetchone()
    fingerprint = hashlib.sha256(
        json.dumps(list(anchor) if anchor else [], ensure_ascii=False).encode()
    ).hexdigest()
    if supplied and (snapshot_hash != fingerprint or (snapshot_id and anchor is None)):
        raise WebUIError(
            "WEBUI_AUDIT_CHANGED",
            "検索時点の記録が変化・削除されています。検索・更新からやり直してください。",
            409,
        )
    clauses.append("a.id<=?")
    values.append(snapshot_id)
    if before_id is not None:
        clauses.append("a.id<?")
        values.append(before_id)
    rows = db.execute(
        "SELECT a.id,a.at,a.actor,u.username,a.action,a.outcome,a.detail "
        "FROM audit a LEFT JOIN users u ON u.id=a.actor WHERE "
        + " AND ".join(clauses)
        + " ORDER BY a.id DESC LIMIT ?",
        [*values, limit + 1],
    ).fetchall()
    if exporting and len(rows) > limit:
        raise WebUIError(
            "WEBUI_AUDIT_LIMIT",
            "取得は 10,000 件までです。期間・検索条件を絞ってください。",
            422,
        )
    items = []
    for row in rows[:limit]:
        item = dict(row)
        item["at"] = datetime.fromtimestamp(item["at"], timezone.utc).isoformat()
        items.append(item)
    if len(json.dumps(items, ensure_ascii=False).encode()) > MAX_EXPORT_BYTES:
        raise WebUIError(
            "WEBUI_AUDIT_LIMIT",
            "取得は 8 MiB までです。期間・検索条件を絞ってください。",
            422,
        )
    return {
        "items": items,
        "snapshot_id": snapshot_id,
        "snapshot_hash": fingerprint,
        "next_before_id": items[-1]["id"] if len(rows) > limit else None,
    }


def serialize(items, format):
    if format == "jsonl":
        content = "".join(
            json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
            for item in items
        ).encode()
    elif format == "csv":
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(COLUMNS)

        def cell(value):
            if isinstance(value, str) and value.lstrip().startswith(
                ("=", "+", "-", "@")
            ):
                return "'" + value
            if isinstance(value, str) and value.startswith(("\t", "\r", "\n")):
                return "'" + value
            return value

        for item in items:
            writer.writerow([cell(item[k]) for k in COLUMNS])
        content = stream.getvalue().encode("utf-8-sig")
    else:
        invalid("csv または jsonl を指定してください。")
    if len(content) > MAX_EXPORT_BYTES:
        raise WebUIError(
            "WEBUI_AUDIT_LIMIT",
            "取得は 8 MiB までです。期間・検索条件を絞ってください。",
            422,
        )
    return content


def read(db, filters, *, exporting=False, format="csv", **paging):
    result = query(
        db,
        filters,
        exporting=exporting,
        limit=MAX_EXPORT_ROWS if exporting else paging.pop("limit", 50),
        **paging,
    )
    if not exporting:
        return result
    content = serialize(result["items"], format)
    return {
        "filename": "audit." + format,
        "content_base64": base64.b64encode(content).decode(),
        "count": len(result["items"]),
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "snapshot_id": result["snapshot_id"],
        "snapshot_hash": result["snapshot_hash"],
    }


def web_read(store, token, filters, *, exporting=False, **options):
    result = None
    action = "audit.export.prepare" if exporting else "audit.read"
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, action)
        if not failure:
            result = read(db, filters, exporting=exporting, **options)
            result["source"] = str(store.path) + " / audit table"
            if not exporting:
                commands = {}
                for format in ("csv", "jsonl"):
                    command = [
                        "alred",
                        "webui",
                        "audit",
                        "export",
                        "--state-dir",
                        str(store.state),
                        "--format",
                        format,
                        "--output",
                        "audit." + format,
                        "--snapshot-id",
                        str(result["snapshot_id"]),
                        "--snapshot-hash",
                        result["snapshot_hash"],
                    ]
                    for name in ("start", "end", "actor", "action", "outcome"):
                        if getattr(filters, name):
                            command += ["--" + name, getattr(filters, name)]
                    commands[format] = shlex.join(command)
                result["cli"] = commands
            store.audit(
                db,
                actor["user_id"],
                action,
                "success",
                json.dumps(
                    {
                        "snapshot_id": result["snapshot_id"],
                        "count": result.get("count", len(result.get("items", []))),
                        "sha256": result.get("sha256"),
                    }
                ),
            )
    if failure:
        raise failure
    return result


def local_db(state):
    """Open existing private state only; never create or migrate a database."""
    root = Path(state).expanduser().absolute()
    path = root / "accounts.sqlite3"
    for target in (
        root,
        path,
        root / "initialized.json",
        *[
            p
            for p in (
                Path(str(path) + "-wal"),
                Path(str(path) + "-shm"),
                Path(str(path) + "-journal"),
            )
            if p.exists() or p.is_symlink()
        ],
    ):
        info = target.lstat()
        if target.is_symlink() or (
            not stat.S_ISDIR(info.st_mode)
            if target == root
            else not stat.S_ISREG(info.st_mode)
        ):
            raise WebUIError(
                "WEBUI_AUDIT_STATE",
                "既存の通常の管理 directory／DB を指定してください。",
            )
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise WebUIError(
                "WEBUI_PERMISSIONS",
                "管理データは実行 user 所有で group／other 権限なしにしてください。",
            )
    marker = json.loads(read_private(root / "initialized.json"))
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        metadata = dict(db.execute("SELECT key,value FROM metadata"))
        if metadata.get("schema_version") != "13" or marker != {
            "schema_version": 13,
            "database_id": metadata.get("database_id"),
        }:
            raise WebUIError(
                "WEBUI_AUDIT_STATE",
                "対応する初期化済み schema 13 の管理データを指定してください。",
            )
        return db
    except BaseException:
        db.close()
        raise


def run_cli(args):
    from ..inventory_export import write_export
    from ..project import ProjectError

    try:
        reject_startup_options(args)
        exporting = args.audit_command == "export"
        db = local_db(args.state_dir)
        try:
            db.execute("BEGIN IMMEDIATE")
            result = read(
                db,
                Filters(args.start, args.end, args.actor, args.action, args.outcome),
                exporting=exporting,
                snapshot_id=args.snapshot_id,
                snapshot_hash=args.snapshot_hash,
                **(
                    {"format": args.format}
                    if exporting
                    else {"limit": args.limit, "before_id": args.before_id}
                ),
            )
            from types import SimpleNamespace
            from .audit_usage import guard_audit

            guard_audit(SimpleNamespace(state=Path(args.state_dir)), db, "")
            recorded = db.execute(
                "INSERT INTO audit(at,actor,action,outcome,detail) VALUES(?,?,?,?,?)",
                (
                    time.time(),
                    f"cli:uid:{os.getuid()}" if hasattr(os, "getuid") else "cli:local",
                    "audit.export.prepare" if exporting else "audit.read",
                    "success",
                    json.dumps(
                        {
                            "snapshot_id": result["snapshot_id"],
                            "count": result.get("count", len(result.get("items", []))),
                            "sha256": result.get("sha256"),
                        }
                    ),
                ),
            )
            from .syslog import enqueue

            enqueue(db, recorded.lastrowid)
            db.commit()
        finally:
            db.close()
        if exporting:
            write_export(args.output, base64.b64decode(result.pop("content_base64")))
            result["output"] = str(Path(args.output).absolute())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WebUIError, ProjectError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, ValueError):
        print(
            "WEBUI_AUDIT_STORAGE: 管理データの存在・形式・権限・容量を確認してください。",
            file=sys.stderr,
        )
        return 2


def reject_startup_options(args):
    startup = (
        "host",
        "port",
        "open_browser",
        "mode",
        "config",
        "workspace",
        "public_url",
        "tls_mode",
        "tls_cert",
        "tls_key",
        "tls_dns_name",
        "tls_ip_address",
        "initial_admin_password_file",
        "roles",
        "sites",
        "fabrics",
        "mappings",
        "description_rules",
    )
    if any(getattr(args, name, None) is not None for name in startup):
        invalid(
            "管理 CLI と WebUI 起動 option は併用できません。--state-dir を指定してください。"
        )
