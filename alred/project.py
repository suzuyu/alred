"""Offline Project inventory service shared by CLI and WebUI.

Project SQLite owns revision/pending state; Web accounts and grants stay separate.
No device transports are used here.
"""

from __future__ import annotations

from contextlib import contextmanager
from collections import OrderedDict
from copy import deepcopy
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import threading

import yaml

from .constants import DEFAULT_ROLES
from .inventory import parse_hosts_txt, build_inventory, apply_device_inventory_defaults
from .topology import detect_node_by_rules

MAX_INPUT = 2 * 1024 * 1024
MAX_HOSTS = 10000
VERSION = "project-inventory-1"

# Pure rendered strings only. Never cache files, inventory validity or IAM.
_OUTPUT_CACHE = OrderedDict()
_OUTPUT_CACHE_LOCK = threading.Lock()


class ProjectError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def fail(message, code="PROJECT_INPUT_INVALID"):
    raise ProjectError(code, message)


def require_operational(meta):
    if meta.get("purpose") == "reference":
        fail("参照専用 Project では機器操作と台帳公開はできません。ラボ用 Project を選択してください。", "PROJECT_REFERENCE_ONLY")


def digest(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def yml(data):
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=True)


def key(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,63}", value
    ):
        fail("ID は小文字の英数字で始まる英数字・-・_ の 1〜64 文字にしてください。")
    return value


def title(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 128
        or any(ord(c) < 32 for c in value)
    ):
        fail("表示名・環境は制御文字を含まない 1〜128 文字にしてください。")
    return value.strip()


class StrictLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            fail("YAML alias は使用できません。")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for k, v in node.value:
            name = self.construct_object(k, deep=deep)
            if not isinstance(name, str) or name in result:
                fail("YAML の key は重複のない文字列にしてください。")
            result[name] = self.construct_object(v, deep=deep)
        return result


def load_text(text, *, max_bytes=MAX_INPUT):
    if not isinstance(text, str) or len(text.encode()) > max_bytes:
        fail(f"各入力は UTF-8 で {max_bytes // 1024**2} MiB 以下にしてください。")
    if re.search(r"(?im)\b(password|passwd|secret|token|private[_-]key)\s*[:=]", text):
        fail("認証情報を含む入力は保存できません。秘密値を除いて再提出してください。")
    try:
        value = yaml.load(text, Loader=StrictLoader)
    except (yaml.YAMLError, RecursionError):
        fail("YAML の構文を確認してください。入力値はエラーへ表示しません。")
    if not isinstance(value, dict):
        fail("YAML のトップレベルには mapping が必要です。")

    def simple(item, depth=0):
        if depth > 32:
            fail("YAML の階層が深すぎます。")
        if isinstance(item, dict):
            for v in item.values():
                simple(v, depth + 1)
        elif isinstance(item, list):
            for v in item:
                simple(v, depth + 1)
        elif (
            not isinstance(item, (str, int, float, bool, type(None)))
            or isinstance(item, float)
            and not math.isfinite(item)
        ):
            fail("YAML の値は通常の文字列・数値・真偽値にしてください。")

    simple(value)
    return value


def fields(data, allowed):
    if not isinstance(data, dict) or set(data) - set(allowed):
        fail(
            "未対応の属性、または認証情報を含む属性があります。対応する非秘密属性だけを指定してください。"
        )


def rules(data):
    if not isinstance(data, dict) or len(data) > 256:
        fail("分類定義は 256 件以下の mapping にしてください。")
    for name, rule in data.items():
        key(name)
        fields(
            rule,
            {
                "display_name",
                "priority",
                "functions",
                "position_matches",
                "startswith",
                "endswith",
                "contains",
            },
        )
        if "display_name" in rule:
            title(rule["display_name"])
        for kind in ("position_matches", "startswith", "endswith", "contains"):
            entries = rule.get(kind, [])
            if not isinstance(entries, list) or len(entries) > 256:
                fail("各 matcher は 256 件以下の list にしてください。")
            for item in entries:
                if kind == "position_matches":
                    fields(item, {"pos", "value"})
                    if type(item.get("pos")) is not int or not 0 <= item["pos"] <= 253:
                        fail("position_matches.pos は 0〜253 にしてください。")
                    item = item.get("value")
                if not isinstance(item, str) or not item or len(item) > 253:
                    fail("matcher の値は 1〜253 文字にしてください。")
    return data


def parse_inventory(text, fmt):
    if len(text.encode()) > MAX_INPUT:
        fail("hosts 入力は 2 MiB 以下にしてください。")
    if fmt == "hosts-txt":
        for line in text.splitlines():
            data = line.split("#", 1)[0].strip()
            if data and len(data.split()) != 2:
                fail("hosts.txt のデータ部分は IP とホスト名の 2 列にしてください。")
        if re.search(r"(?im)\b(password|passwd|secret|token)\s*[:=]", text):
            fail("認証情報を含む入力は保存できません。")
        with tempfile.TemporaryDirectory(prefix="alred-project-input-") as folder:
            path = Path(folder) / "hosts.txt"
            path.write_text(text, encoding="utf-8")
            path.chmod(0o600)
            try:
                inventory = build_inventory(parse_hosts_txt(str(path)))
            except ValueError:
                fail("hosts.txt の行形式・ホスト名・IP の重複を確認してください。")
        for line in text.splitlines():
            parts = line.split("#", 1)
            data = parts[0].split()
            if data and (len(parts) == 1 or not parts[1].strip()):
                attrs = inventory["all"]["hosts"][data[1]]
                attrs.pop("device_type", None)
                attrs.pop("os_type", None)
    elif fmt == "hosts-yaml":
        inventory = load_text(text)
    else:
        fail("hosts-txt または hosts-yaml を指定してください。")
    fields(inventory, {"all"})
    fields(inventory.get("all"), {"hosts"})
    hosts = inventory["all"].get("hosts")
    if not isinstance(hosts, dict) or not 1 <= len(hosts) <= MAX_HOSTS:
        fail("台帳は 1〜10,000 台にしてください。")
    seen_hosts, seen_ips = set(), set()
    for hostname, attrs in hosts.items():
        if (
            not isinstance(hostname, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", hostname)
            or hostname.endswith(".")
        ):
            fail("ホスト名は英数字で始まる英数字・.・_・- にしてください。")
        if hostname.casefold() in seen_hosts:
            fail("大文字小文字を含めたホスト名の重複があります。")
        seen_hosts.add(hostname.casefold())
        fields(
            attrs,
            {
                "ansible_host",
                "device_type",
                "os_type",
                "ansible_connection",
                "netmiko_device_type",
                "ansible_network_os",
                "metadata",
                "site",
            },
        )
        try:
            ip = str(ipaddress.ip_address(attrs.get("ansible_host", "")))
        except ValueError:
            fail("ansible_host は有効な IPv4／IPv6 アドレスにしてください。")
        if ip in seen_ips:
            fail("IP アドレスが重複しています。")
        seen_ips.add(ip)
        attrs["ansible_host"] = ip
        for k, value in attrs.items():
            if k != "metadata" and (
                not isinstance(value, str)
                or len(value) > 253
                or any(ord(c) < 32 for c in value)
            ):
                fail("台帳属性は 253 文字以下の非秘密文字列にしてください。")
        metadata = attrs.get("metadata", {})
        fields(
            metadata,
            {
                "site",
                "role",
                "fabric_type",
                "infrastructure",
                "environment",
                "profile",
                "vlan",
                "ipv4",
                "ipv4_gw",
                "ipv6",
                "ipv6_gw",
                "default_route",
                "flags",
            },
        )
        if any(
            not isinstance(v, (str, int)) or isinstance(v, bool) or len(str(v)) > 253
            for v in metadata.values()
        ):
            fail("metadata は対応する scalar 値にしてください。")
    return hosts


def normalize_definitions(texts, previous):
    result = deepcopy(
        previous
        or {
            "roles": DEFAULT_ROLES,
            "sites": {"site_detection": {}},
            "fabrics": {"schema_version": 1, "fabric_instances": {}},
        }
    )
    fields(texts, {"roles", "sites", "fabrics", "device-groups", "dci"})
    for name, text in texts.items():
        result[name] = load_text(text)
    fields(
        result["roles"],
        {"schema_version", "role_detection", "function_expectation_rules"},
    )
    fields(result["sites"], {"schema_version", "site_detection"})
    fabric = result["fabrics"]
    fields(
        fabric,
        {
            "schema_version",
            "infrastructure_detection",
            "fabric_detection",
            "host_overrides",
            "fabric_instances",
        },
    )
    if fabric.get("schema_version", 1) != 1:
        fail("fabrics schema_version は 1 にしてください。")
    for document, axis in [
        (result["roles"], "role_detection"),
        (result["sites"], "site_detection"),
        (fabric, "infrastructure_detection"),
        (fabric, "fabric_detection"),
    ]:
        rules(document.get(axis, {}))
    for name, versions in [("roles", {1, 2}), ("sites", {1}), ("fabrics", {1})]:
        version = result[name].get("schema_version", 1)
        if type(version) is not int or version not in versions:
            fail("分類定義の schema_version が未対応です。")
    from .health.roles import load_role_config, RoleResolutionError

    with tempfile.TemporaryDirectory(prefix="alred-project-roles-") as folder:
        path = Path(folder) / "roles.yaml"
        path.write_text(yml(result["roles"]), encoding="utf-8")
        try:
            load_role_config(path)
        except RoleResolutionError:
            fail("roles.yaml の role／function 定義を確認してください。")
    return result


def classify(hosts, definitions, *, allow_empty=False):
    fabric = definitions["fabrics"]
    overrides = fabric.get("host_overrides", {})
    if not isinstance(overrides, dict) or set(overrides) - hosts.keys():
        fail("host_overrides に未登録ホストがあります。")
    rows = []
    for hostname, attrs in sorted(hosts.items()):
        override = overrides.get(hostname, {})
        fields(override, {"infrastructure", "fabric_type", "server_trunks"})
        for axis in ("infrastructure", "fabric_type"):
            if axis in override:
                key(override[axis])
        server_trunks = override.get("server_trunks", [])
        if (not isinstance(server_trunks, list) or len(server_trunks) > 512
                or any(not isinstance(port, str) or not re.fullmatch(
                    r"(?:Ethernet[1-9][0-9]*/[1-9][0-9]*(?:/[1-9][0-9]*)?|port-channel[1-9][0-9]*)", port
                ) for port in server_trunks) or len(set(server_trunks)) != len(server_trunks)):
            fail("server_trunks は重複のない Ethernet または port-channel 名のリストにしてください。")
        explicit = {**attrs.get("metadata", {}), **override}
        row = {
            "hostname": hostname,
            "ip": attrs["ansible_host"],
            "device_type": attrs.get("device_type", "unknown"),
            "fabric_ids": [],
            "evidence": {},
        }
        if server_trunks:
            row["server_trunks"] = sorted(server_trunks)
        for axis, rs, default in [
            ("role", definitions["roles"].get("role_detection", {}), "other"),
            ("site", definitions["sites"].get("site_detection", {}), ""),
            ("infrastructure", fabric.get("infrastructure_detection", {}), ""),
            ("fabric_type", fabric.get("fabric_detection", {}), ""),
        ]:
            chosen = explicit.get(axis) or (
                attrs.get("site") if axis == "site" else None
            )
            if chosen:
                if chosen not in rs:
                    fail("明示した分類値が定義にありません。")
                row[axis], row["evidence"][axis] = chosen, "explicit"
            else:
                if axis in {"infrastructure", "fabric_type"}:
                    matches = [
                        k
                        for k, rule in rs.items()
                        if detect_node_by_rules(hostname, {k: rule}, "")
                    ]
                    if len(matches) > 1:
                        fail("基盤または Fabric 種別の分類が競合しています。")
                row[axis] = detect_node_by_rules(hostname, rs, default)
                row["evidence"][axis] = (
                    "hostname-rule" if row[axis] != default else "unclassified"
                )
        rows.append(row)
    instances = fabric.get("fabric_instances", {})
    if not isinstance(instances, dict) or len(instances) > 256:
        fail("fabric_instances は 256 件以下にしてください。")
    fabrics = []
    for ident, spec in sorted(instances.items()):
        key(ident)
        fields(
            spec,
            {"display_name", "fabric_type", "infrastructure", "selector", "members"},
        )
        title(spec.get("display_name", ident))
        for attribute in ("infrastructure", "fabric_type"):
            if attribute in spec:
                key(spec[attribute])
        if "selector" in spec and "members" in spec:
            fail("Fabric は selector または members のどちらかで指定してください。")
        selection = spec.get("selector", {})
        fields(selection, {"infrastructures", "sites", "fabric_types", "roles"})
        for values in selection.values():
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(v, str) for v in values)
            ):
                fail("selector は空でない文字列 list にしてください。")
        members = spec.get("members")
        if members is not None and (
            not isinstance(members, list)
            or not all(isinstance(m, str) for m in members)
            or len(set(members)) != len(members)
            or set(members) - hosts.keys()
        ):
            fail("members の未知ホスト・重複・形式を確認してください。")
        if members is None and not selection:
            fail("Fabric の対象を明示してください。")
        axes = {
            "infrastructures": "infrastructure",
            "sites": "site",
            "fabric_types": "fabric_type",
            "roles": "role",
        }
        selected = [
            r
            for r in rows
            if (
                r["hostname"] in members
                if members is not None
                else all(r[axes[k]] in v for k, v in selection.items())
            )
        ]
        if not selected:
            if allow_empty:
                continue
            fail("空の Fabric は公開できません。定義または台帳を修正してください。")
        infras = {r["infrastructure"] for r in selected if r["infrastructure"]}
        infra = spec.get("infrastructure") or (
            next(iter(infras)) if len(infras) == 1 else ""
        )
        if (
            not infra
            or infra not in fabric.get("infrastructure_detection", {})
            or infras - {infra}
        ):
            fail(
                "Fabric の基盤を一意に指定してください。固定 members では infrastructure を明示できます。"
            )
        kind = spec.get("fabric_type", "")
        if kind and kind not in fabric.get("fabric_detection", {}):
            fail("Fabric 種別が定義にありません。")
        for row in selected:
            if row["fabric_ids"]:
                fail(
                    "機器の所有 Fabric は 1 つにしてください。DCI への参加は dci.yaml で別に定義できます。"
                )
            if kind and row["fabric_type"] and row["fabric_type"] != kind:
                fail("Fabric の種別と機器の分類が一致しません。")
            if not row["infrastructure"]:
                row["infrastructure"] = infra
                row["evidence"]["infrastructure"] = "fabric-members"
            if kind and not row["fabric_type"]:
                row["fabric_type"] = kind
                row["evidence"]["fabric_type"] = "fabric-members"
            row["fabric_ids"].append(ident)
        fabrics.append(
            {
                "id": ident,
                "name": spec.get("display_name", ident),
                "infrastructure": infra,
                "infrastructure_name": fabric["infrastructure_detection"][infra].get(
                    "display_name", infra
                ),
                "fabric_type": kind,
                "members": [r["hostname"] for r in selected],
            }
        )
    return rows, fabrics


def merge_hosts(previous, incoming):
    result = deepcopy(previous)
    for hostname, attrs in incoming.items():
        result[hostname] = {
            **result.get(hostname, {}),
            **attrs,
            "metadata": {
                **result.get(hostname, {}).get("metadata", {}),
                **attrs.get("metadata", {}),
            },
        }
    return result


def host_differences(before, after):
    changes = []
    for hostname in sorted(after):
        old, new = before.get(hostname, {}), after[hostname]
        for field in sorted(old.keys() | new.keys()):
            if field == "metadata":
                old_meta, new_meta = old.get(field, {}), new.get(field, {})
                for name in sorted(old_meta.keys() | new_meta.keys()):
                    if old_meta.get(name) != new_meta.get(name):
                        changes.append(
                            {
                                "hostname": hostname,
                                "field": "metadata." + name,
                                "before": old_meta.get(name),
                                "after": new_meta.get(name),
                            }
                        )
            elif old.get(field) != new.get(field):
                changes.append(
                    {
                        "hostname": hostname,
                        "field": field,
                        "before": old.get(field),
                        "after": new.get(field),
                    }
                )
    return changes


def corrected_inventory(previous, edit):
    """Copy the entire published source; a filtered browser list is never a replacement."""
    from .constants import DEVICE_MAP

    original, hostname = edit["original"], edit["hostname"]
    hosts = deepcopy(previous["hosts"])
    if not edit["same_device"] or original not in hosts:
        fail("公開済みの同じ機器の訂正であることを確認してください。")
    attrs = hosts.pop(original)
    if hostname in hosts:
        fail("変更先のホスト名は既に登録されています。")
    if "%" in edit["ip"]:
        fail("管理 IP にゾーン ID は指定できません。")
    if (original == hostname and attrs["ansible_host"] == edit["ip"]
            and attrs["device_type"] == edit["device_type"] and not edit.get("new_device_id")):
        fail("訂正内容を入力してください。")
    attrs["ansible_host"] = edit["ip"]
    if attrs["device_type"] != edit["device_type"]:
        defaults = DEVICE_MAP.get(attrs["device_type"], {})
        if edit["device_type"] not in DEVICE_MAP:
            fail("対応する接続方式を選択してください。")
        for name in ("ansible_connection", "netmiko_device_type", "ansible_network_os"):
            if attrs.pop(name, None) != defaults.get(name):
                fail("個別の接続属性があるため、通常の YAML 取込で確認してください。")
        if attrs.get("os_type", attrs["device_type"]) != attrs["device_type"]:
            fail("個別の OS 指定があるため、通常の YAML 取込で確認してください。")
        attrs["os_type"] = attrs["device_type"] = edit["device_type"]
    hosts[hostname] = attrs
    definitions = {}
    if hostname != original:
        fabric = deepcopy(previous["definitions"]["fabrics"])
        overrides = fabric.get("host_overrides", {})
        if original in overrides:
            overrides[hostname] = overrides.pop(original)
        for instance in fabric.get("fabric_instances", {}).values():
            if original in instance.get("members", []):
                members = instance["members"]
                members[members.index(original)] = hostname
        if fabric != previous["definitions"]["fabrics"]:
            definitions["fabrics"] = yml(fabric)
        groups = previous["definitions"].get("device-groups", {}).get("spec", {}).get("device_groups", {})
        if any(original in group.get("devices", []) for group in groups.values()):
            fail("Device Group が旧名を参照しています。通常の台帳取込で関連定義も更新してください。")
    return yml({"all": {"hosts": hosts}}), definitions


class Project:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            fail("Project root は既存の実 directory にしてください。", "PROJECT_PATH")
        self.root = self.root.resolve()

    def path(self, relative):
        rel = Path(relative)
        if rel.is_absolute() or ".." in rel.parts:
            fail("Project 外の path は使用できません。", "PROJECT_PATH")
        result = self.root
        for part in rel.parts:
            result /= part
            if result.is_symlink():
                fail("管理対象 path の symlink は使用できません。", "PROJECT_PATH")
        return result

    def capacity(self, additional=0):
        usage = shutil.disk_usage(self.root)
        floor = max(1024**3, int(usage.total * 0.02))
        if usage.free - additional <= floor:
            fail(
                "Project 保存に必要な容量と保護空き（1 GiB または 2%）を確保できません。容量を空けて再実行してください。",
                "PROJECT_CAPACITY",
            )
        if hasattr(os, "statvfs"):
            status = os.statvfs(self.root)
            if status.f_files and status.f_favail / status.f_files <= 0.01:
                fail("空き inode が保護閾値 1% 以下です。", "PROJECT_CAPACITY")
        return usage.free <= 5 * 1024**3 or usage.free / usage.total <= 0.1

    def write(self, relative, text):
        self.capacity(len(text.encode()) * 2)
        path = self.path(relative)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path(relative)
        fd, name = tempfile.mkstemp(prefix=".alred-write-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, path)
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            Path(name).unlink(missing_ok=True)

    @contextmanager
    def locked(self, initialize=False, readonly=False, *, archive_recovery=False):
        if readonly and not initialize:
            from .project_readback import connection, readonly as borrowed_read
            owned = connection(self)
            if owned is not None:
                # Only an explicit synchronous readback may borrow this DB.
                # SQLite enforces read-only access; writers still use flock.
                with borrowed_read(owned) as db:
                    yield db
                return
        folder = self.path(".alred")
        if not initialize and not self.path(".alred/project.sqlite3").is_file():
            fail("Project の初期化が必要です。", "PROJECT_NOT_INITIALIZED")
        folder.mkdir(mode=0o700, exist_ok=True)
        path = self.path(".alred/project.lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if os.name != "posix":
                fail(
                    "Project 排他は現段階では POSIX local filesystem が必要です。",
                    "PROJECT_PLATFORM",
                )
            import fcntl

            try:
                fcntl.flock(
                    fd, (fcntl.LOCK_SH if readonly else fcntl.LOCK_EX) | fcntl.LOCK_NB
                )
            except BlockingIOError:
                fail("別の CLI／Web 操作が Project を更新中です。", "PROJECT_LOCKED")
            dbpath = self.path(".alred/project.sqlite3")
            if not dbpath.exists():
                f = os.open(dbpath, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(f)
            self.path(".alred/project.sqlite3-journal")
            db = sqlite3.connect(dbpath)
            db.row_factory = sqlite3.Row
            try:
                if not archive_recovery and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'"
                ).fetchone() and db.execute(
                    "SELECT 1 FROM metadata WHERE key='lab.archive.pending'"
                ).fetchone():
                    fail(
                        "台帳の整理が中断されました。ラボ一覧で「中断した台帳整理を再開」を選んでください。",
                        "PROJECT_CONFLICT",
                    )
                yield db
            finally:
                db.close()
        except (OSError, sqlite3.Error, UnicodeError) as exc:
            raise ProjectError(
                "PROJECT_STORAGE",
                "Project の保存・読込に失敗しました。容量・権限を確認し、inspect で公開状態を確認してください。",
            ) from exc
        finally:
            os.close(fd)

    def meta(self, db):
        try:
            value = json.loads(
                db.execute("SELECT value FROM metadata WHERE key='project'").fetchone()[
                    0
                ]
            )
            if not isinstance(value, dict) or type(value.get("schema_version")) is not int:
                fail("Project metadata が不完全です。", "PROJECT_INTEGRITY")
            if value["schema_version"] == 2:
                if value.get("purpose") != "reference" or "backend" in value:
                    fail("未対応の Project 用途です。", "PROJECT_SCHEMA")
            elif value["schema_version"] != 1 or "purpose" in value:
                fail("未対応の Project schema です。", "PROJECT_SCHEMA")
            if load_text(self.path("project.yaml").read_text()) != value:
                fail("project.yaml と Project DB が一致しません。", "PROJECT_INTEGRITY")
            return value
        except (TypeError, KeyError, json.JSONDecodeError, FileNotFoundError):
            fail("Project metadata が不完全です。", "PROJECT_INTEGRITY")

    def init(self, name, environment, ident=None, actor="cli", *, backend=None, reference_only=False):
        name, environment = title(name), title(environment)
        if type(reference_only) is not bool or (reference_only and backend is not None):
            fail("参照専用 Project に実行基盤は指定できません。", "PROJECT_BACKEND")
        if backend not in {None, "containerlab"}:
            fail("未対応の Project backend です。", "PROJECT_BACKEND")
        if backend == "containerlab" and environment.lower() != "lab":
            fail("Containerlab Project は environment=lab で作成してください。", "PROJECT_BACKEND")
        self.capacity(65536)
        existing = self.path(".alred/project.sqlite3").exists()
        if not existing and any(p.name != ".alred" for p in self.root.iterdir()):
            fail(
                "初期化先は空領域にしてください。既存成果物の adopt は未対応です。",
                "PROJECT_NOT_EMPTY",
            )
        with self.locked(initialize=True) as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,document TEXT NOT NULL,hash TEXT NOT NULL); CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,current TEXT,pending TEXT); INSERT OR IGNORE INTO state VALUES(1,NULL,NULL); CREATE TABLE IF NOT EXISTS audit(at REAL,actor TEXT,action TEXT,plan_id TEXT);"
            )
            row = db.execute(
                "SELECT value FROM metadata WHERE key='project'"
            ).fetchone()
            if row:
                meta = json.loads(row[0])
                if (
                    (ident and meta["id"] != ident)
                    or meta["name"] != name
                    or meta["environment"] != environment
                    or reference_only != (meta.get("purpose") == "reference")
                    or (backend is not None and meta.get("backend") != backend)
                ):
                    fail(
                        "既存 Project の ID・名前・環境と一致しません。",
                        "PROJECT_IDENTITY",
                    )
            else:
                meta = {
                    "schema_version": 1,
                    "id": ident or secrets.token_hex(16),
                    "name": name,
                    "environment": environment,
                    "collections_id": secrets.token_hex(16),
                }
                if reference_only:
                    meta.update(schema_version=2, purpose="reference")
                if backend is not None:
                    meta["backend"] = backend
                db.execute("INSERT INTO metadata VALUES('project',?)", (encoded(meta),))
                db.commit()
            metadata = self.path("project.yaml")
            if metadata.exists() and load_text(metadata.read_text()) != meta:
                fail("既存 project.yaml を上書きできません。", "PROJECT_INTEGRITY")
            if not metadata.exists():
                self.write("project.yaml", yml(meta))
            self.meta(db)
            if reference_only:
                db.execute("INSERT INTO audit VALUES(?,?,?,NULL)", (time.time(), actor, "initialize"))
                db.commit()
                return {"project": meta, "current": None, "pending": None}
            for folder in (
                "inventory",
                "inventories",
                "definitions",
                "settings",
                "fabrics",
                "dci",
                "collections",
            ):
                self.path(folder).mkdir(mode=0o700, exist_ok=True)
            if meta.get("backend") == "containerlab":
                self.path("labs").mkdir(mode=0o700, exist_ok=True)
            # Only newly initialized projects receive an environment preset.
            if not row and not self.path("settings/execution-policy.yaml").exists():
                self.write("settings/execution-policy.yaml", yml({"schema_version": 1, "allow_multi_fabric_collection": environment.lower() == "lab"}))
            examples = {
                "README.md": "# alred Project\n\n入力は project plan で確認し、project publish で公開します。\nFabric トップの hosts.yaml は生成物です。変更は再取込してください。\n公開途中は project inspect で確認し、同じ plan-id で再開します。\ncollections は Project 共通、operations は Fabric 単位です。\n",
                ".gitignore": "operations/\n**/operations/\n**/raw/\n**/logs/\ncollections/\n.alred/\n.env\n",
                "examples/hosts.example.txt": "192.0.2.10 x1lab-adc-svlfsw0101 # nxos\n",
                "examples/sites.example.yaml": yml(
                    {
                        "site_detection": {
                            "adc": {"position_matches": [{"pos": 6, "value": "adc"}]}
                        }
                    }
                ),
                "examples/roles.example.yaml": yml(DEFAULT_ROLES),
                "examples/fabrics.example.yaml": yml(
                    {
                        "schema_version": 1,
                        "infrastructure_detection": {
                            "x1": {"startswith": ["x1"], "display_name": "X1 基盤"}
                        },
                        "fabric_detection": {
                            "service": {
                                "position_matches": [{"pos": 10, "value": "sv"}]
                            }
                        },
                        "fabric_instances": {
                            "x1-adc-service": {
                                "fabric_type": "service",
                                "selector": {
                                    "infrastructures": ["x1"],
                                    "sites": ["adc"],
                                    "fabric_types": ["service"],
                                },
                            }
                        },
                    }
                ),
            }
            for rel, value in examples.items():
                if not self.path(rel).exists():
                    self.write(rel, value)
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,NULL)",
                (time.time(), actor, "initialize"),
            )
            db.commit()
            state = db.execute(
                "SELECT current,pending FROM state WHERE id=1"
            ).fetchone()
            return {
                "project": meta,
                "current": state["current"],
                "pending": state["pending"],
            }

    def _plan(self, db, ident):
        row = db.execute("SELECT * FROM plans WHERE id=?", (ident,)).fetchone()
        if not row or digest(row["document"]) != row["hash"]:
            fail("plan が存在しないか、hash が一致しません。", "PROJECT_PLAN_INVALID")
        return json.loads(row["document"])

    def saved_plan(self, ident):
        with self.locked(readonly=True) as db:
            meta = self.meta(db)
            result = self._plan(db, ident)
            if result["project_id"] != meta["id"]:
                fail("別の Project の plan です。", "PROJECT_PLAN_INVALID")
            return result

    @staticmethod
    def matches(path, content):
        if not path.is_file():
            return False
        expected = content.encode()
        try:
            with path.open("rb") as stream:
                return stream.read(len(expected) + 1) == expected
        except OSError:
            return False

    def _reference(self, db, source, state=None):
        state = state if state is not None else self._inspect(db)
        if state["pending"]:
            fail(
                "公開途中です。同じ plan の公開を完了してください。", "PROJECT_PENDING"
            )
        if not state["current"]:
            fail("公開済み台帳がありません。", "PROJECT_NOT_PUBLISHED")
        if source == "definitions":
            from .project_definition_reference import preview
            return preview(self, state)
        paths = {"project": ("inventory/hosts.yaml", set(state["plan"]["hosts"]))}
        paths.update(
            {
                "fabric:" + f["id"]: (
                    f"fabrics/{f['id']}/hosts.yaml",
                    set(f["members"]),
                )
                for f in state["fabrics"]
            }
        )
        if source not in paths:
            fail("登録済みの Project または Fabric の参照台帳を選択してください。")
        relative, members = paths[source]
        path = self.path(relative)
        if not path.is_file():
            fail(
                "参照台帳が存在しないか通常の file ではありません。",
                "PROJECT_REFERENCE_UNAVAILABLE",
            )
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_INPUT + 1)
            if len(raw) > MAX_INPUT:
                fail("参照台帳は 2 MiB 以下にしてください。")
            text = raw.decode("utf-8")
        except (OSError, UnicodeError):
            fail(
                "参照台帳の読み取り権限・UTF-8 形式を確認してください。",
                "PROJECT_REFERENCE_UNAVAILABLE",
            )
        incoming = parse_inventory(text, "hosts-yaml")
        previous = state["plan"]["hosts"]
        merged = merge_hosts(previous, incoming)
        merged = apply_device_inventory_defaults({"all": {"hosts": merged}})["all"][
            "hosts"
        ]
        parse_inventory(yml({"all": {"hosts": merged}}), "hosts-yaml")
        # A proposed move can leave the old Fabric empty. Show the move and block
        # adoption; normal publication still requires every Fabric to be nonempty.
        rows, _ = classify(merged, state["plan"]["definitions"], allow_empty=True)
        definition_updates = []
        if source.startswith("fabric:"):
            fid = source.removeprefix("fabric:")
            definition = state["plan"]["definitions"]["fabrics"]["fabric_instances"][
                fid
            ]
            if "members" in definition:
                fabric = next(f for f in state["fabrics"] if f["id"] == fid)
                extra = [
                    r["hostname"]
                    for r in rows
                    if r["hostname"] not in previous
                    and not r["fabric_ids"]
                    and r["infrastructure"] in {"", fabric["infrastructure"]}
                    and (
                        not r["fabric_type"]
                        or not fabric["fabric_type"]
                        or r["fabric_type"] == fabric["fabric_type"]
                    )
                ]
                if extra:
                    definitions = deepcopy(state["plan"]["definitions"])
                    definitions["fabrics"]["fabric_instances"][fid]["members"].extend(
                        extra
                    )
                    rows, _ = classify(merged, definitions, allow_empty=True)
                    definition_updates.append(
                        {"fabric_id": fid, "added_members": extra}
                    )
        added = [r for r in rows if r["hostname"] not in previous]
        changes = host_differences(
            previous, {h: a for h, a in merged.items() if h in previous}
        )
        prior_rows = {r["hostname"]: r for r in state["rows"]}

        def membership(row):
            return {
                "infrastructure": row["infrastructure"],
                "fabric_ids": row["fabric_ids"],
            }

        classification_changes = [
            {
                "hostname": r["hostname"],
                "before": membership(prior_rows[r["hostname"]]),
                "after": membership(r),
            }
            for r in rows
            if r["hostname"] in prior_rows
            and membership(r) != membership(prior_rows[r["hostname"]])
        ]
        blockers = []
        if (incoming.keys() & previous.keys()) - members:
            blockers.append(
                "選択 Fabric 外の既存機器が含まれています。対象の参照台帳を確認してください。"
            )
        if classification_changes:
            blockers.append(
                "既存機器の所属変更があります。通常の台帳取込で対象・所属を明示してください。"
            )
        if any(not r["infrastructure"] or not r["fabric_ids"] for r in added):
            blockers.append(
                "追加機器の基盤・Fabric が未分類です。公開済みの分類定義とホスト属性を確認してください。"
            )
        if source.startswith("fabric:") and any(
            r["fabric_ids"] != [source.removeprefix("fabric:")] for r in added
        ):
            blockers.append(
                "追加機器の分類先が選択 Fabric と一致しません。ファイルの配置先・分類を確認してください。"
            )
        fingerprint = digest(
            encoded(
                {
                    "policy": 2,
                    "project": state["project"]["id"],
                    "current": state["current"],
                    "source": source,
                    "hash": digest(raw),
                }
            )
        )
        preview = {
            "source": source,
            "path": relative,
            "current": state["current"],
            "changed": relative in state["drift"],
            "sha256": digest(raw),
            "confirmation": fingerprint,
            "changes": changes,
            "added": added,
            "updated": sorted({c["hostname"] for c in changes}),
            "classification_changes": classification_changes,
            "blockers": blockers,
            "definition_updates": definition_updates,
            "omitted": sorted(members - incoming.keys()),
            "count": len(incoming),
            "other_changes": [p for p in state["drift"] if p != relative],
        }
        return preview, text, state

    def reference_changes(self, source=None):
        with self.locked(readonly=True) as db:
            state = self._inspect(db)
            if source is not None:
                preview, _, _ = self._reference(db, source, state)
                return preview
            entries = []
            sources = {"inventory/hosts.yaml": "project"}
            sources.update(
                {
                    f"fabrics/{f['id']}/hosts.yaml": "fabric:" + f["id"]
                    for f in state["fabrics"]
                }
            )
            definition_paths = {f"settings/{kind}.yaml" for kind in ("roles", "sites", "fabrics")}
            if definition_paths.intersection(state["drift"]):
                try:
                    preview, _, _ = self._reference(db, "definitions", state)
                    entries.append(preview)
                except ProjectError as exc:
                    entries.append({"path": "settings/roles・sites・fabrics.yaml", "source": "definitions", "error": str(exc), "code": exc.code})
            for path in state["drift"]:
                if path in definition_paths:
                    continue
                if path not in sources:
                    entries.append(
                        {
                            "path": path,
                            "source": None,
                            "error": "hosts 以外の手編集です。通常の台帳・定義取込で確認してください。",
                        }
                    )
                    continue
                try:
                    preview, _, _ = self._reference(db, sources[path], state)
                    entries.append(preview)
                except ProjectError as exc:
                    entries.append(
                        {
                            "path": path,
                            "source": sources[path],
                            "error": str(exc),
                            "code": exc.code,
                        }
                    )
            return {
                "current": state["current"],
                "pending": state["pending"],
                "entries": entries,
            }

    def inspect(self):
        with self.locked(readonly=True) as db:
            return self._inspect(db)

    def verify_inventory_files(self, current, expected):
        canonical = self.path(f"inventories/{current['id']}/hosts.yaml")
        if not canonical.is_file() or not self.matches(
            canonical, expected["inventory/hosts.yaml"]
        ):
            fail("公開済み不変台帳が破損しています。", "PROJECT_INTEGRITY")
        if "device_registry" in current:
            frozen_devices = self.path(f"inventories/{current['id']}/devices.json")
            if not frozen_devices.is_file() or not self.matches(frozen_devices, encoded(current["device_registry"])):
                fail("公開済み機器 ID 対応表が破損しています。", "PROJECT_INTEGRITY")
        if "inventory/dci.json" in expected:
            frozen_dci = self.path(f"inventories/{current['id']}/dci.json")
            if not self.matches(frozen_dci, expected["inventory/dci.json"]):
                fail("公開済み DCI 参加関係が破損しています。", "PROJECT_INTEGRITY")
        if current.get('lab'):
            frozen_binding = self.path(f"inventories/{current['id']}/lab-binding.json")
            if not self.matches(frozen_binding, expected[f"labs/{current['lab']['lab_id']}/publication.json"]):
                fail('公開済み Lab binding が破損しています。', 'PROJECT_INTEGRITY')

    def _inspect(self, db):
        meta = self.meta(db)
        state = dict(db.execute("SELECT * FROM state WHERE id=1").fetchone())
        current = self._plan(db, state["current"]) if state["current"] else None
        drift = []
        if current and not state["pending"]:
            prior = self._plan(db, current["base"]) if current["base"] else None
            expected = self.outputs(current, meta, prior)
            self.verify_inventory_files(current, expected)
            for rel, content in expected.items():
                target = self.path(rel)
                if not self.matches(target, content):
                    drift.append(rel)
        return {
            "drift": drift,
            "project": meta,
            "current": state["current"],
            "pending": state["pending"],
            "rows": current["rows"] if current and not state["pending"] else [],
            "fabrics": current["fabrics"] if current and not state["pending"] else [],
            "dci_domains": current.get("dci_domains", []) if current and not state["pending"] else [],
            "warnings": current["warnings"] if current else [],
            "plan": current,
            **({"lab_policy": self._lab_policy(db)} if meta.get("backend")=="containerlab" else {}),
            "lab": current.get('lab') if current and not state['pending'] else None,
        }

    @staticmethod
    def _lab_policy(db):
        from .lab_policy import current
        return current(db)

    def plan_lab(self, lab_id, generation_id, *, server_id, route_id, actor='cli', expected_base=..., composition_receipt=None):
        if server_id != 'local' or route_id != 'direct':
            fail('Lab 台帳公開の初期 adapter は local／direct に対応しています。外部実行先の binding は後続実装です。', 'PROJECT_LAB_BINDING_UNSUPPORTED')
        return self.plan(None, 'hosts-yaml', 'replace', actor=actor, lab_generation=(lab_id, generation_id), lab_expected_base=expected_base, composition_receipt=composition_receipt)

    def plan(
        self,
        hosts_text,
        fmt,
        mode,
        definition_texts=None,
        actor="cli",
        *,
        from_reference=None,
        confirmation=None,
        lab_generation=None,
        lab_expected_base=...,
        composition_receipt=None,
        host_edit=None,
    ):
        lab_preview = None
        if lab_generation is not None:
            if (not isinstance(lab_generation, (tuple, list)) or len(lab_generation) != 2
                    or hosts_text is not None or fmt != 'hosts-yaml' or mode != 'replace'
                    or definition_texts or from_reference or confirmation):
                fail('Lab の生成世代は通常の台帳入力と同時指定できません。')
            from .lab_project_inventory import preview as lab_inventory_preview
            lab_preview = lab_inventory_preview(self, *lab_generation)
            hosts_text = yml({'all': {'hosts': lab_preview['hosts']}})
            definition_texts = {name: yml(value) for name, value in lab_preview['definitions'].items()}
        if mode not in {"merge", "replace"}:
            fail("取込方式 merge／replace を明示してください。")
        with self.locked() as db:
            meta = self.meta(db)
            require_operational(meta)
            if meta.get("backend") == "containerlab" and lab_preview is None:
                fail("Containerlab Project は専用の Evidence 生成・公開が必要です。通常台帳の公開はできません。", "PROJECT_LAB_GENERATION_REQUIRED")
            if lab_preview is not None:
                if meta.get('backend') != 'containerlab' or meta['id'] != lab_preview['project_id']:
                    fail('Containerlab Project の生成世代だけを指定してください。', 'PROJECT_LAB_BACKEND')
                from .lab_project_inventory import verify_fixed_plan
                verify_fixed_plan(self, db, lab_preview)
            state = db.execute("SELECT * FROM state WHERE id=1").fetchone()
            if lab_preview is not None and lab_expected_base is not Ellipsis and state['current'] != lab_expected_base:
                fail('Lab 生成中に公開版が変わりました。再計画してください。', 'PROJECT_CONFLICT')
            if state["pending"]:
                fail(
                    "公開途中です。同じ plan-id で公開を再開してください。",
                    "PROJECT_PENDING",
                )
            previous = self._plan(db, state["current"]) if state["current"] else None
            if lab_preview is not None and previous and previous.get('lab', {}).get('lab_id') != lab_preview['lab_id']:
                fail('初回実装では Project 内の公開 Lab ID を変更できません。', 'PROJECT_LAB_GENERATION')
            old = previous["hosts"] if previous else {}
            if lab_preview is not None and old.keys() - lab_preview["hosts"].keys():
                fail("公開済みの機器を除外できません。縮小は別ラボへの複製を使用してください。", "PROJECT_CONFLICT")
            prior_registry = previous.get("device_registry") if previous else None
            if host_edit is not None:
                if (hosts_text is not None or fmt != "hosts-yaml" or mode != "replace"
                        or definition_texts or from_reference or lab_generation):
                    fail("機器の訂正と他の入力は同時指定できません。")
                if not previous or state["current"] != host_edit["base"]:
                    fail("公開版が変わりました。台帳を再取得してください。", "PROJECT_CONFLICT")
                if self._inspect(db)["drift"]:
                    fail("参照コピーの変更を先に確認してください。", "PROJECT_FILE_CONFLICT")
                hosts_text, definition_texts = corrected_inventory(previous, host_edit)
                if prior_registry is not None:
                    from .device_identity import correct_binding
                    prior_registry = correct_binding(
                        prior_registry, host_edit["original"], host_edit["hostname"],
                        host_edit.get("new_device_id"), meta["environment"],
                    )
                elif host_edit.get("new_device_id"):
                    fail("先に機器 ID 対応表を含む通常の台帳を公開してください。")
            adopted = None
            if from_reference is not None:
                if (
                    hosts_text is not None
                    or definition_texts
                    or fmt != "hosts-yaml"
                    or mode != "merge"
                ):
                    fail("参照台帳取込は通常の入力・定義 option と同時指定できません。")
                preview, hosts_text, _ = self._reference(db, from_reference)
                if confirmation != preview["confirmation"]:
                    fail(
                        "確認後に台帳・公開版が変更されました。差分を再確認してください。",
                        "PROJECT_CONFLICT",
                    )
                if preview["other_changes"]:
                    fail(
                        "選択対象以外にもローカル変更があります。変更を整理して再確認してください。",
                        "PROJECT_FILE_CONFLICT",
                    )
                if preview["blockers"]:
                    fail(" ".join(preview["blockers"]))
                adopted = {
                    "path": preview["path"],
                    "sha256": preview["sha256"],
                    "source": from_reference,
                }
                if from_reference == "definitions":
                    definition_texts = hosts_text
                    hosts_text = yml({"all": {"hosts": previous["hosts"]}})
                    adopted = None
                if preview["definition_updates"]:
                    fabric_defs = deepcopy(previous["definitions"]["fabrics"])
                    for update in preview["definition_updates"]:
                        fabric_defs["fabric_instances"][update["fabric_id"]][
                            "members"
                        ].extend(update["added_members"])
                    definition_texts = {"fabrics": yml(fabric_defs)}
            hosts = parse_inventory(hosts_text, fmt)
            if mode == "merge":
                hosts = merge_hosts(old, hosts)
            hosts = apply_device_inventory_defaults({"all": {"hosts": hosts}})["all"][
                "hosts"
            ]
            if host_edit is not None:
                # Do not reapply today's transport defaults to unrelated published hosts.
                for name in old.keys() - {host_edit["original"]}:
                    hosts[name] = old[name]
            if from_reference == "definitions":
                hosts = deepcopy(previous["hosts"])
            parse_inventory(yml({"all": {"hosts": hosts}}), "hosts-yaml")
            defs = normalize_definitions(
                definition_texts or {}, previous["definitions"] if previous else None
            )
            rows, fabrics = classify(hosts, defs)
            from .project_dci import resolve_domains
            dci_domains = resolve_domains(rows, fabrics, defs)
            if adopted:
                prior_memberships = {
                    r["hostname"]: (r["infrastructure"], r["fabric_ids"])
                    for r in previous["rows"]
                }
                if any(
                    (r["infrastructure"], r["fabric_ids"])
                    != prior_memberships[r["hostname"]]
                    for r in rows
                    if r["hostname"] in prior_memberships
                ):
                    fail(
                        "所属が変更されるため、この入口では取込できません。通常の台帳 plan で確認してください。"
                    )
            old_fabrics = {f["id"]: f for f in previous["fabrics"]} if previous else {}
            for f in fabrics:
                if (
                    f["id"] in old_fabrics
                    and f["infrastructure"] != old_fabrics[f["id"]]["infrastructure"]
                ):
                    fail(
                        "既存 Fabric の基盤移動は未対応です。新しい Fabric ID を使用してください。"
                    )
            warnings = []
            if self.capacity():
                warnings.append(
                    "保存先の空き容量が警告閾値（5 GiB または 10%）以下です。"
                )
            if sum(not r["fabric_ids"] for r in rows):
                warnings.append(
                    "Fabric 未所属の機器があります。Project 台帳にのみ保持します。"
                )
            if len(hosts) >= MAX_HOSTS * 0.75:
                warnings.append("機器数が現在の取込上限の 75% 以上です。")
            changes = {
                "added": sorted(hosts.keys() - old.keys()),
                "removed": sorted(old.keys() - hosts.keys()),
                "changed": sorted(
                    h for h in hosts.keys() & old.keys() if hosts[h] != old[h]
                ),
            }
            prior_rows = (
                {r["hostname"]: r for r in previous["rows"]} if previous else {}
            )
            changes["classification"] = [
                r["hostname"]
                for r in rows
                if r["hostname"] in prior_rows and r != prior_rows[r["hostname"]]
            ]
            ident = secrets.token_hex(16)
            doc = {
                "schema_version": 1,
                "id": ident,
                "project_id": meta["id"],
                "base": state["current"],
                "version": VERSION,
                "hosts": hosts,
                "rows": rows,
                "fabrics": fabrics,
                "dci_domains": dci_domains,
                "definitions": defs,
                "changes": changes,
                "warnings": warnings,
                "source": {
                    "format": fmt,
                    "mode": mode,
                    "text": hosts_text,
                    "hash": digest(hosts_text),
                    "definitions": definition_texts or {},
                },
                "created": time.time(),
            }
            from .device_identity import plan_identities
            if lab_preview is not None:
                from .lab_policy import allow_update
                doc['lab_policy_revision'] = allow_update(db)
                if composition_receipt is not None:
                    action, policy_revision, draft = composition_receipt
                    allow_update(db, policy_revision)
                    if draft:
                        from .lab_composition import check_draft
                        check_draft(db, meta["id"], lab_preview["lab_id"], draft)
                        doc["composition_draft"] = draft
                    db.execute("INSERT INTO audit VALUES(?,?,?,?)", (time.time(), actor, action, ident))
                doc['lab'] = {name: lab_preview[name] for name in ('lab_id', 'generation_id', 'source_sha256', 'generation_sha256')}
                if lab_preview.get("lab_assignments"):
                    from .lab_composition_allocations import commit
                    commit(self,db,doc,lab_preview["lab_assignments"])
                doc['lab'].update(server_id='local', route_id='direct', runtime_state='NOT_STARTED', instance_id=None)
                doc['warnings'].extend(lab_preview.get('scope_warnings', []))
                doc['warnings'].append('台帳公開後も転送・起動・稼働先の照合と公開は別操作です。')
            doc["device_registry"] = plan_identities(
                rows, meta["environment"], prior_registry,
                clone_project=meta["id"] if lab_preview and lab_preview.get("clone_origin") else None,
            )
            if host_edit is not None:
                before = prior_rows[host_edit["original"]]
                after = next(r for r in rows if r["hostname"] == host_edit["hostname"])
                if any(before[k] != after[k] for k in ("infrastructure", "fabric_ids")):
                    fail("所属が変更されます。通常の台帳取込で分類と権限を確認してください。")
                doc["host_correction"] = dict(before=before, after=after,
                    device_id=doc["device_registry"]["bindings"].get(after["hostname"]))
                doc["warnings"].append("同一機器の訂正です。過去の収集結果は変更しません。公開後に接続先・関連定義を確認し、再収集してください。")
            if doc["device_registry"]["unresolved"]:
                doc["warnings"].append("機器 ID 未確定の機器があります。台帳公開は可能ですが、共通 Config 管理への登録は対応確認後になります。")
            if adopted:
                doc["adopted_reference"] = adopted
                doc["reference_preview"] = preview
            if from_reference == "definitions":
                doc["reference_preview"] = preview
            doc["observed"] = {}
            for rel in self.outputs(doc, meta, previous):
                path = self.path(rel)
                if path.is_file():
                    with path.open("rb") as stream:
                        doc["observed"][rel] = hashlib.file_digest(
                            stream, "sha256"
                        ).hexdigest()
                else:
                    doc["observed"][rel] = None
            if from_reference == "definitions" and any(doc["observed"].get(path) != value for path, value in preview["definition_hashes"].items()):
                fail("反映案の作成中に定義が変更されました。再確認してください。", "PROJECT_FILE_CONFLICT")
            self.capacity(len(encoded(doc).encode()) * 3)
            db.execute(
                "INSERT INTO plans VALUES(?,?,?)",
                (ident, encoded(doc), digest(encoded(doc))),
            )
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)", (time.time(), actor, "plan", ident)
            )
            db.commit()
            return doc

    def outputs(self, plan, meta, previous):
        serialized = encoded([plan, meta, previous])
        cacheable = len(serialized.encode()) <= MAX_INPUT
        if cacheable:
            with _OUTPUT_CACHE_LOCK:
                cached = _OUTPUT_CACHE.get(serialized)
                if cached is not None:
                    _OUTPUT_CACHE.move_to_end(serialized)
                    return dict(cached)
        files = self._render_outputs(plan, meta, previous)
        if cacheable and sum(len(v.encode()) for v in files.values()) <= 4 * MAX_INPUT:
            with _OUTPUT_CACHE_LOCK:
                _OUTPUT_CACHE[serialized] = tuple(files.items())
                _OUTPUT_CACHE.move_to_end(serialized)
                while len(_OUTPUT_CACHE) > 4:
                    _OUTPUT_CACHE.popitem(last=False)
        return files

    def _render_outputs(self, plan, meta, previous):
        ident = plan["id"]
        files = {"inventory/hosts.yaml": yml({"all": {"hosts": plan["hosts"]}})}
        if plan.get('lab'):
            files[f"labs/{plan['lab']['lab_id']}/publication.json"] = encoded(dict(
                schema_version=1, project_id=meta['id'], inventory_revision=ident, **plan['lab']))
        if "device_registry" in plan:
            files["inventory/devices.json"] = encoded(plan["device_registry"])
        if plan.get("dci_domains") or previous and previous.get("dci_domains"):
            files["inventory/dci.json"] = encoded(plan.get("dci_domains", []))
        for name, doc in plan["definitions"].items():
            files[f"settings/{name}.yaml"] = yml(doc)
        live = {f["id"]: f for f in plan["fabrics"]}
        prior = {f["id"]: f for f in previous["fabrics"]} if previous else {}
        for fid in sorted(live.keys() | prior.keys()):
            f = live.get(fid)
            files[f"fabrics/{fid}/hosts.yaml"] = yml(
                {
                    "all": {
                        "hosts": {h: plan["hosts"][h] for h in f["members"]}
                        if f
                        else {}
                    }
                }
            )
            files[f"fabrics/{fid}/context.yaml"] = yml(
                {
                    "schema_version": 1,
                    "project_id": meta["id"],
                    "fabric_id": fid,
                    "inventory_revision": ident,
                    "active": bool(f),
                    "project_root": "../..",
                    "collections_root": "../../collections",
                    "operations_root": "operations",
                    "operation_store_id": digest(meta["id"] + ":fabric:" + fid)[:32],
                }
            )
        from .project_dci import domain_outputs
        files.update(domain_outputs(plan, meta, previous))
        return files

    def publish(self, ident, actor="cli"):
        with self.locked() as db:
            meta = self.meta(db)
            require_operational(meta)
            state = db.execute("SELECT * FROM state WHERE id=1").fetchone()
            plan = self._plan(db, ident)
            if meta.get('backend') == 'containerlab':
                if not plan.get('lab'):
                    fail('Lab の生成世代が固定されていません。', 'PROJECT_LAB_GENERATION_REQUIRED')
                from .lab_project_inventory import verify_fixed_plan
                verify_fixed_plan(self, db, plan['lab'])
            if plan["project_id"] != meta["id"] or plan["version"] != VERSION:
                fail(
                    "plan の Project／変換 version が一致しません。",
                    "PROJECT_PLAN_INVALID",
                )
            if state["current"] == ident and not state["pending"]:
                prior = self._plan(db, plan["base"]) if plan["base"] else None
                expected = self.outputs(plan, meta, prior)
                for rel, content in expected.items():
                    path = self.path(rel)
                    if not path.is_file() or path.read_text() != content:
                        fail(
                            "参照コピーに変更があります。変更を確認してください。",
                            "PROJECT_FILE_CONFLICT",
                        )
                canonical = self.path(f"inventories/{ident}/hosts.yaml")
                if not canonical.is_file() or not self.matches(
                    canonical, expected["inventory/hosts.yaml"]
                ):
                    fail("不変台帳が破損しています。", "PROJECT_INTEGRITY")
                if "inventory/dci.json" in expected and not self.matches(
                    self.path(f"inventories/{ident}/dci.json"), expected["inventory/dci.json"]
                ):
                    fail("不変台帳の DCI 参加関係が破損しています。", "PROJECT_INTEGRITY")
                return {"revision": ident, "status": "published", "reused": True}
            if state["pending"] and state["pending"] != ident:
                fail("別の plan が公開途中です。", "PROJECT_PENDING")
            if not state["pending"] and state["current"] != plan["base"]:
                fail(
                    "基準 revision が変わりました。再 plan してください。",
                    "PROJECT_CONFLICT",
                )
            if plan.get("lab"):
                from .lab_policy import allow_update
                allow_update(db, plan.get("lab_policy_revision",0))
                from .lab_composition_allocations import verify
                verify(self,db,plan)
                if plan.get("composition_draft"):
                    from .lab_composition import check_draft
                    check_draft(db,meta["id"],plan["lab"]["lab_id"],plan["composition_draft"])
                # Binding publication takes this same exclusive lock. Check here,
                # before any writes, even for a previously reviewed candidate.
                from .lab_runtime_bindings import active
                if active(self):
                    fail(
                        "稼働先が登録されています。候補を保持し、別 Project への複製を選択してください。",
                        "PROJECT_CONFLICT",
                    )
            previous = self._plan(db, plan["base"]) if plan["base"] else None
            prior_prior = (
                self._plan(db, previous["base"])
                if previous and previous["base"]
                else None
            )
            old = self.outputs(previous, meta, prior_prior) if previous else {}
            files = self.outputs(plan, meta, previous)
            unchanged_copies = True
            for rel, value in files.items():
                path = self.path(rel)
                try:
                    actual = None
                    if path.exists():
                        limit = max(
                            MAX_INPUT,
                            len(value.encode()),
                            len(old.get(rel, "").encode()),
                        )
                        with path.open("rb") as stream:
                            raw = stream.read(limit + 1)
                        if len(raw) > limit:
                            fail(
                                "参照コピーが大きすぎます。変更を確認してください。",
                                "PROJECT_FILE_CONFLICT",
                            )
                        actual = raw.decode("utf-8")
                except (OSError, UnicodeError):
                    fail(
                        "参照コピーを読み取れません。変更・形式・権限を確認してください。",
                        "PROJECT_FILE_CONFLICT",
                    )
                unchanged_copies = unchanged_copies and actual == old.get(rel)
                permitted = [old.get(rel), value]
                if not state["pending"] and (
                    digest(actual) if actual is not None else None
                ) != plan["observed"].get(rel):
                    fail(
                        "確認後に参照コピーが変更されました。再 plan してください。",
                        "PROJECT_FILE_CONFLICT",
                    )
                adopted = plan.get("adopted_reference")
                explicitly_adopted = (
                    adopted
                    and rel == adopted["path"]
                    and actual is not None
                    and digest(actual) == adopted["sha256"]
                )
                # Explicitly supplied definition content may preserve comments/style unlike
                # our canonical reference copy. Only adopt the same validated document,
                # after the observed byte hash above has matched the reviewed plan.
                definition_name = Path(rel).stem if rel.startswith("settings/") else None
                definition_adopted = False
                if (actual is not None and definition_name in plan.get("source", {}).get("definitions", {})
                        and definition_name in plan["definitions"]):
                    try:
                        definition_adopted = load_text(actual) == plan["definitions"][definition_name]
                    except ProjectError:
                        pass
                if actual not in permitted and not explicitly_adopted and not definition_adopted:
                    fail(
                        "参照用ファイルに手編集または衝突があります。変更を確認し再取込してください。",
                        "PROJECT_FILE_CONFLICT",
                    )
            if (
                previous
                and not state["pending"]
                and unchanged_copies
                and plan.get("device_registry") == previous.get("device_registry")
                and plan.get('lab') == previous.get('lab')
                and all(
                    plan[k] == previous[k]
                    for k in ("hosts", "definitions", "rows", "fabrics")
                )
            ):
                db.execute(
                    "INSERT INTO audit VALUES(?,?,?,?)",
                    (time.time(), actor, "publish.unchanged", ident),
                )
                db.commit()
                return {
                    "revision": previous["id"],
                    "plan_id": ident,
                    "status": "published",
                    "reused": True,
                }
            immutable = {
                f"inventories/{ident}/hosts.yaml": files["inventory/hosts.yaml"],
                f"inventories/{ident}/source.{'txt' if plan['source']['format'] == 'hosts-txt' else 'yaml'}": plan[
                    "source"
                ]["text"],
            }
            if "inventory/devices.json" in files:
                immutable[f"inventories/{ident}/devices.json"] = files["inventory/devices.json"]
            if "inventory/dci.json" in files:
                immutable[f"inventories/{ident}/dci.json"] = files["inventory/dci.json"]
            if plan.get('lab'):
                immutable[f"inventories/{ident}/lab-binding.json"] = files[f"labs/{plan['lab']['lab_id']}/publication.json"]
            for rel, value in files.items():
                if rel.startswith("settings/"):
                    immutable[f"definitions/{ident}/{Path(rel).name}"] = value
                if rel.startswith(("fabrics/", "dci/")):
                    p = Path(rel)
                    immutable[f"{p.parent}/revisions/{ident}/{p.name}"] = value
            immutable[f"inventories/{ident}/manifest.json"] = encoded(
                {
                    "schema_version": 1,
                    "project_id": meta["id"],
                    "revision": ident,
                    "version": VERSION,
                    "files": {p: digest(v) for p, v in immutable.items()},
                }
            )
            self.capacity(
                sum(len(v.encode()) for v in [*immutable.values(), *files.values()]) * 2
                + 65536
            )
            for rel, value in immutable.items():
                path = self.path(rel)
                if path.exists():
                    if path.read_text() != value:
                        fail("不変成果物の hash が一致しません。", "PROJECT_INTEGRITY")
                else:
                    self.write(rel, value)
            db.execute(
                "UPDATE state SET current=?,pending=? WHERE id=1", (ident, ident)
            )
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)",
                (time.time(), actor, "publish.begin", ident),
            )
            db.commit()
            for rel, value in files.items():
                self.write(rel, value)
            for f in plan["fabrics"]:
                for name in ("operations", "raw", "output", "logs", "exports"):
                    self.path(f"fabrics/{f['id']}/{name}").mkdir(
                        mode=0o700, exist_ok=True
                    )
            for domain in plan.get("dci_domains", []):
                for name in ("operations", "raw", "output", "logs", "exports"):
                    self.path(f"dci/{domain['id']}/{name}").mkdir(mode=0o700, exist_ok=True)
            db.execute("UPDATE state SET pending=NULL WHERE id=1")
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)",
                (time.time(), actor, "publish.complete", ident),
            )
            db.commit()
            return {"revision": ident, "status": "published", "reused": False}
