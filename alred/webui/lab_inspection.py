"""Short-lived, session-local projections of verified digital-twin inputs."""

from collections import OrderedDict
from hashlib import sha256
import json
from threading import Lock
import time

from .. import lab_ports
from .topology_package import package_hashes
from ..project import ProjectError, load_text
from .config import WebUIError


def scope(token, project, job, acknowledged, root, verification):
    return (
        sha256(token.encode()).digest(),
        project,
        job,
        acknowledged,
        str(root),
        verification["archive_sha256"],
        verification["external_checksum_verified"],
        lab_ports.PARSER_VERSION,
    )


def check_files(root, expected):
    if package_hashes(root) != expected:
        raise WebUIError(
            "WEBUI_LAB_PLAN",
            "取込済み資料が変更されました。生成条件を読み直してください。",
            409,
        )


class InspectionCache:
    """Never cache permissions, candidate decisions, Config text or verbatim packages."""

    def __init__(self):
        self.lock = Lock()
        self.entries = OrderedDict()

    def get(self, key):
        with self.lock:
            now = time.monotonic()
            while self.entries and next(iter(self.entries.values())).expires <= now:
                self.entries.popitem(last=False)
            return self.entries.get(key)

    def prepare(self, key, entry):
        # Run after the diagram response. Compile the strict mapping once, without
        # opening project files, capturing a session token or holding a DB lock.
        try:
            entry.prepare_mappings()
        except ProjectError:
            # The interactive lookup reports invalid mappings through its normal API.
            return
        self.put(key, entry)

    def put(self, key, entry):
        if not entry.cacheable:
            return
        with self.lock:
            self.entries.pop(key, None)
            entry.expires = time.monotonic() + 300
            self.entries[key] = entry
            while len(self.entries) > 4:
                self.entries.popitem(last=False)


class Inspection:
    def __init__(self, package, resolved):
        self.files = {
            v["path"]: dict(size=v["size"], sha256=v["sha256"])
            for v in package["files"]
        }
        self.configs = resolved["configs"]
        self.raw_mappings = package["definitions"]["mappings"]
        self.mappings = None
        self.cacheable = (
            not package["sensitive"]
            and resolved["manifest"]["spec"]["config_content"] == "sanitized"
            and len(self.files) <= 10000
            and len(self.raw_mappings) <= 1024**2
        )
        self.lock = Lock()
        self.rows = {}
        self.remaining = 8 * 1024**2
        self.expires = 0

    def prepare_mappings(self):
        if self.mappings is None:
            self.mappings = load_text(self.raw_mappings)
        return self.mappings

    def remember(self, host, observation):
        if not self.cacheable or self.remaining <= 0:
            return
        data = json.dumps(
            observation, ensure_ascii=False, separators=(",", ":")
        ).encode()
        with self.lock:
            if host not in self.rows and len(data) <= self.remaining:
                self.rows[host] = data
                self.remaining -= len(data)

    def observation(self, host, text):
        with self.lock:
            data = self.rows.get(host)
        if data:
            row = json.loads(data)
            if row["source_sha256"] == sha256(text.encode()).hexdigest():
                return row
        row = lab_ports.parse(text)
        self.remember(host, row)
        return row
