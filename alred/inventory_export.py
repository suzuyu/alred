"""Deterministic, credential-free inventory export shared by CLI and Web."""

from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
import zipfile

from .inventory import build_terraform_provider_lines
from .project import digest, encoded, fail, yml

FORMATS = {"txt", "yaml", "tf", "zip"}
MAX_EXPORT = 32 * 1024 * 1024
VERSION = "inventory-export-1"
README = """alred 機器台帳 export
公開済み台帳の選択範囲から生成した派生データです。Project の backup ではありません。
認証情報、任意 metadata、分類定義の原本は含みません。
hosts.tf は NX-OS のみが対象です。認証情報は Terraform variable へ実行側で指定してください。
Terraform の init/plan/apply や機器接続は実行していません。
manifest.json に公開版、対象、対象外理由、各 hosts ファイルの SHA-256 を記録しています。
"""


def select_rows(state, infrastructure=None, fabric=None, targets=None, match_mode=None):
    if state["pending"]:
        fail("公開途中です。公開を完了してから取得してください。", "PROJECT_PENDING")
    if not state["current"]:
        fail("公開済みの台帳がありません。", "PROJECT_EXPORT_EMPTY")
    if infrastructure and infrastructure not in {
        r["infrastructure"] for r in state["rows"]
    }:
        fail("指定した基盤が公開台帳にありません。")
    if fabric and fabric not in {f["id"] for f in state["fabrics"]}:
        fail("指定した Fabric が公開台帳にありません。")
    rows = [
        r
        for r in state["rows"]
        if (not infrastructure or r["infrastructure"] == infrastructure)
        and (not fabric or fabric in r["fabric_ids"])
    ]
    if match_mode not in {None, "exact", "contains"}:
        fail("対象の一致方法は exact／contains で指定してください。")
    if match_mode == "contains":
        tokens = [t.strip() for t in (targets or [])]
        if not tokens or any(not t for t in tokens):
            fail("contains には空でない対象文字列が必要です。")
        if any(not any(t in r["hostname"] for r in rows) for t in tokens):
            fail("指定した文字列に一致するホストが選択範囲にありません。")
        rows = [r for r in rows if any(t in r["hostname"] for t in tokens)]
    elif targets is not None:
        if not targets or set(targets) - {r["hostname"] for r in rows}:
            fail("指定したホストが選択範囲にありません。")
        rows = [r for r in rows if r["hostname"] in targets]
    if not rows:
        fail("対象機器が 0 台のため取得できません。", "PROJECT_EXPORT_EMPTY")
    return sorted(rows, key=lambda r: r["hostname"])


def render_export(state, rows, fmt, *, definitions_hash=None):
    if fmt not in FORMATS:
        fail("取得形式は txt／yaml／tf／zip から指定してください。")
    if state["pending"] or not state["current"]:
        select_rows(state)  # Emit the common pending/unpublished error.
    if not rows:
        fail("対象機器が 0 台のため取得できません。", "PROJECT_EXPORT_EMPTY")
    rows = sorted(rows, key=lambda r: r["hostname"])
    names = [r["hostname"] for r in rows]
    hosts = {}
    for row in rows:
        metadata = {
            axis: row[axis]
            for axis in ("role", "site", "infrastructure", "fabric_type")
            if row[axis]
        }
        metadata["environment"] = state["project"]["environment"]
        hosts[row["hostname"]] = {
            "ansible_host": row["ip"],
            "device_type": row["device_type"],
            "metadata": metadata,
        }
    files = {}
    if fmt in {"txt", "zip"}:
        lines = []
        for hostname, host in hosts.items():
            values = [host["device_type"], *map(str, host["metadata"].values())]
            if any(
                not value
                or value != value.strip()
                or re.search(r"[,#=\r\n\x00-\x1f\x7f]", value)
                for value in values
            ):
                fail(
                    "TXT の区切り文字を含む分類値があります。YAML で取得するか定義を修正してください。"
                )
            comment = ", ".join(
                [
                    host["device_type"],
                    *[f"{k}={v}" for k, v in host["metadata"].items()],
                ]
            )
            lines.append(f"{host['ansible_host']} {hostname} # {comment}")
        files["hosts.txt"] = ("\n".join(lines) + "\n").encode()
    if fmt in {"yaml", "zip"}:
        files["hosts.yaml"] = yml({"all": {"hosts": hosts}}).encode()
    excluded = []
    if fmt in {"tf", "zip"}:
        excluded = [
            {"hostname": r["hostname"], "reason": "NX-OS 以外"}
            for r in rows
            if r["device_type"] != "nxos"
        ]
        inventory = {
            r["hostname"]: {"ip": r["ip"], "device_type": r["device_type"]}
            for r in rows
        }
        roles = {r["hostname"]: r["role"] for r in rows}
        try:
            lines = build_terraform_provider_lines(
                inventory, {}, lambda name, _: roles[name], credential_mode="variables"
            )
        except ValueError:
            fail("Terraform の role identifier または接続先が不正・重複しています。")
        files["hosts.tf"] = ("\n".join(lines) + "\n").encode()
    manifest = {
        "schema_version": 1,
        "generator_version": VERSION,
        "project_id": state["project"]["id"],
        "inventory_revision": state["current"],
        "definitions_hash": definitions_hash
        or digest(encoded(state["plan"]["definitions"])),
        "scope": {"hostnames": names},
        "devices": [
            {
                k: r[k]
                for k in (
                    "hostname",
                    "ip",
                    "device_type",
                    "role",
                    "site",
                    "infrastructure",
                    "fabric_type",
                    "fabric_ids",
                )
            }
            for r in rows
        ],
        "format": fmt,
        "tf_excluded": excluded,
        "files": [
            {"name": name, "size": len(content), "sha256": digest(content)}
            for name, content in sorted(files.items())
        ],
    }
    if fmt == "zip":
        files["manifest.json"] = (
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode()
        files["README.txt"] = README.encode()
    if sum(map(len, files.values())) > MAX_EXPORT:
        fail(
            "生成サイズが 32 MiB を超えています。範囲を絞ってください。",
            "PROJECT_EXPORT_LIMIT",
        )
    if fmt == "zip":
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in sorted(files.items()):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o100600 << 16
                archive.writestr(info, content)
        payload = buffer.getvalue()
        filename = "hosts.zip"
    else:
        filename = f"hosts.{fmt}"
        payload = files[filename]
    return {
        "manifest": manifest,
        "filename": filename,
        "size": len(payload),
        "sha256": digest(payload),
    }, payload


def export_project(
    project,
    fmt,
    infrastructure=None,
    fabric=None,
    targets=None,
    expected_revision=None,
    *,
    match_mode=None,
):
    state = project.inspect()
    if expected_revision is not None and expected_revision != state["current"]:
        fail(
            "公開版が変更されています。対象を確認し直してください。", "PROJECT_CONFLICT"
        )
    return render_export(
        state, select_rows(state, infrastructure, fabric, targets, match_mode), fmt
    )


def write_export(path, payload):
    """Publish complete bytes without replacing an existing file, including races."""
    target = Path(path)
    parent = target.parent.resolve(strict=True)
    target = parent / target.name
    if target.exists() or target.is_symlink():
        fail(
            "出力先が既に存在します。別のファイル名を指定してください。",
            "PROJECT_FILE_CONFLICT",
        )
    from .runtime_capacity import inspect_capacity

    if inspect_capacity(parent, len(payload))["status"] not in {"ok", "warning"}:
        fail(
            "出力先の空き容量・inode が保護下限を下回るか検査できません。",
            "PROJECT_CAPACITY",
        )
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".alred-inventory-export-", dir=parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp, target)
        except FileExistsError:
            fail(
                "出力先が作成されています。別のファイル名を指定してください。",
                "PROJECT_FILE_CONFLICT",
            )
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)
