"""Durable, sanitized, bounded console events; never a terminal input channel."""

import json
import os
from pathlib import Path
import re
import threading
import time

from .config import WebUIError
from .large_files import opened
from ..collection_control import CollectionStopped
from ..secret_scan import sanitize_text

MAX_LINE = 512 * 1024
MAX_JOURNAL = 128 * 1024**2
BODY_BUDGET = 32 * 1024**2


def fail():
    raise WebUIError(
        "WEBUI_CONSOLE_JOURNAL",
        "コンソールの記録を確認できません。完全な収集成果物と実行状態を確認してください。",
        409,
    )


def safe_text(value, secrets=()):
    text = str(value or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 32 and ord(c) != 127)
    if not text:
        return ""
    return sanitize_text(
        text,
        artifact_id="console",
        path="console",
        platform="nxos",
        content_type="cli-output",
    )[0]


def next_mode(command, mode):
    command = command.strip().lower()
    if command in {"configure terminal", "conf t"}:
        return "(config)"
    if command == "end":
        return ""
    if command == "exit":
        return {"(config)": "", "(config-router-af)": "(config-router)"}.get(
            mode, "(config)"
        )
    for prefix, target in (
        ("interface ", "(config-if)"),
        ("vlan ", "(config-vlan)"),
        ("vrf context ", "(config-vrf)"),
        ("router bgp ", "(config-router)"),
        ("address-family ", "(config-router-af)"),
    ):
        if command.startswith(prefix):
            return target
    return mode


class ConsoleJournal:
    def __init__(self, folder, ident, hosts, *, secrets=(), capacity=lambda: None):
        self.path = Path(folder) / "events.jsonl"
        self.ident, self.hosts, self.secrets, self.capacity = (
            ident,
            set(hosts),
            tuple(secrets),
            capacity,
        )
        self.sequence, self.size, self.bodies = 0, 0, 0
        self.modes = {}
        self.mutex = threading.Lock()
        self.failed = False
        self.stream = os.fdopen(
            os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            ),
            "wb",
        )

    def append(
        self,
        host,
        kind,
        *,
        command=None,
        response=None,
        status=None,
        index=None,
        total=None,
        transport=None,
    ):
        if host not in self.hosts or kind not in {
            "command_started",
            "command_completed",
            "save_started",
            "save_completed",
        }:
            raise CollectionStopped("WEBUI_CONSOLE_SCOPE")
        # Redact before applying a display limit: truncation must not turn a
        # credential-bearing line into an unrecognized prefix.
        command = safe_text(command, self.secrets).rstrip("\n")
        response = safe_text(response, self.secrets)
        with self.mutex:
            if self.failed or self.stream.closed:
                raise CollectionStopped("WEBUI_CONSOLE_STORAGE")
            try:
                self.capacity()
                body = response[:65536] if self.bodies < BODY_BUDGET else ""
                self.bodies += len(body.encode())
                mode = self.modes.get(host, "")
                if kind.endswith("started"):
                    if kind.startswith("save") or command.lower().startswith("show "):
                        mode = ""
                    elif index == 1 and command.lower() not in {
                        "configure terminal",
                        "conf t",
                    }:
                        mode = "(config)"
                    self.modes[host] = mode
                prompt = host + mode + "#"
                if kind.endswith("completed"):
                    if status == "SUCCESS":
                        self.modes[host] = next_mode(command, mode)
                    elif status == "UNKNOWN":
                        self.modes[host] = "(mode-unknown)"
                item = dict(
                    prompt=prompt,
                    prompt_after=(host + self.modes.get(host, mode) + "#")
                    if status == "SUCCESS"
                    else None,
                    synthetic_prompt=True,
                    version=1,
                    job_id=self.ident,
                    sequence=self.sequence + 1,
                    recorded_at=time.time(),
                    host=host,
                    type=kind,
                    command=command[:4096],
                    response=body,
                    status=status,
                    command_index=index,
                    command_total=total,
                    transport=transport,
                    truncated=len(body) != len(response) or len(command) > 4096,
                )
                data = (
                    json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode()
                    + b"\n"
                )
                if len(data) > MAX_LINE or self.size + len(data) > MAX_JOURNAL:
                    raise CollectionStopped("WEBUI_CONSOLE_LIMIT")
                self.stream.write(data)
                self.stream.flush()
                os.fsync(self.stream.fileno())
                self.sequence += 1
                self.size += len(data)
            except BaseException:
                self.failed = True
                raise

    def close(self):
        with self.mutex:
            self.stream.close()
            self.secrets = ()


def page(jobs, token, ident, offset=0):
    with jobs.store.transaction() as db:
        _, row = jobs.access(db, token, ident)
        payload = json.loads(row["payload"])
        folder = jobs.folder(ident, payload)
    path = folder / "events.jsonl"
    records = []
    size = 0
    try:
        with opened(path) as stream:
            size = os.fstat(stream.fileno()).st_size
            size = os.fstat(stream.fileno()).st_size
            if offset < 0 or offset > size or size > MAX_JOURNAL:
                fail()
            if offset:
                stream.seek(offset - 1)
                if stream.read(1) != b"\n":
                    fail()
            stream.seek(offset)
            scanned = 0
            for _ in range(32):
                line = stream.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    fail()
                if not line.endswith(b"\n"):
                    break  # Producer may be between write and fsync.
                try:
                    item = json.loads(line)
                except (ValueError, UnicodeError):
                    fail()
                if (
                    not isinstance(item, dict)
                    or item.get("version") != 1
                    or item.get("job_id") != ident
                    or not isinstance(item.get("host"), str)
                    or item.get("host") not in {r["hostname"] for r in payload["rows"]}
                ):
                    fail()
                if (
                    type(item.get("sequence")) is not int
                    or item["sequence"] < 1
                    or not isinstance(item.get("type"), str)
                    or item.get("type")
                    not in {
                        "command_started",
                        "command_completed",
                        "save_started",
                        "save_completed",
                    }
                    or not isinstance(item.get("command"), str)
                    or not isinstance(item.get("response"), str)
                    or records
                    and item["sequence"] <= records[-1]["sequence"]
                ):
                    fail()
                records.append(item)
                offset += len(line)
                scanned += len(line)
                if scanned >= 2 * 1024**2:
                    break
    except WebUIError:
        if path.exists() or path.is_symlink():
            raise
        # Not dispatched or a legacy job; absence is not invented output.
        records = []
    with jobs.store.transaction() as db:
        jobs.access(db, token, ident)
    from .collection_progress import read

    progress = read(jobs.store, ident)
    if path.exists():
        with opened(path) as stream:
            size = os.fstat(stream.fileno()).st_size
    return dict(
        items=records,
        next_offset=offset,
        available=path.exists(),
        caught_up=offset >= size,
        state=row["state"],
        progress=progress,
    )
