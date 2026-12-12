"""Portable, immutable per-device collection storage. No Web/session dependencies."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from .runtime_locks import LockRoot


class CatalogError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def fail(message, code="COLLECTION_INDEX_INVALID"):
    raise CatalogError(code, message)


def encoded(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def name(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,252}", value
    ):
        fail("識別子は英数字で始まる安全な名前にしてください。")
    return value


def timestamp(value):
    if value is None:
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError()
        date = date.astimezone(timezone.utc)
        if date > datetime.now(timezone.utc):
            fail("取得日時が未来です。")
        return date.isoformat(timespec="microseconds")
    except (ValueError, AttributeError) as exc:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "取得日時は timezone 付き日時にしてください。"
        ) from exc


class CollectionCatalog:
    MAX_OBJECT = 1024**3
    MAX_BYTES = 64 * 1024**2
    MAX_RECORD = 16 * 1024

    def __init__(self, root, scope_id):
        self.root = Path(root).absolute()
        self.scope_id = name(scope_id)
        if any(p.is_symlink() for p in [self.root, *self.root.parents]):
            fail("catalog root に symlink は使用できません。", "COLLECTION_INDEX_PATH")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.safe(self.root, directory=True)
        self.lock = LockRoot(self.root / ".locks")
        with self.lock.guard():
            for folder in ["records", "objects", "objects/sha256", "staging"]:
                path = self.path(folder)
                path.mkdir(mode=0o700, exist_ok=True)
                self.safe(path, directory=True)
            expected = encoded(dict(schema_version=1, scope_id=self.scope_id))
            scope = self.path("scope.json")
            if scope.exists():
                if self.read(scope, self.MAX_RECORD) != expected:
                    fail(
                        "catalog の Project identity が一致しません。",
                        "COLLECTION_INDEX_IDENTITY",
                    )
            else:
                self.atomic(scope, expected)
            with self.db() as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, device TEXT NOT NULL, kind TEXT NOT NULL, at TEXT, status TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS records_latest ON records(device,kind,at,id)"
                )

    def safe(self, path, *, directory=False):
        info = path.lstat()
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if (
            not expected(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or (not directory and info.st_nlink != 1)
        ):
            fail(
                "catalog の所有者・権限・file 種別を確認してください。",
                "COLLECTION_INDEX_PATH",
            )

    def path(self, relative):
        rel = Path(relative)
        if rel.is_absolute() or ".." in rel.parts:
            fail("catalog 外の path は使用できません。", "COLLECTION_INDEX_PATH")
        path = self.root
        self.safe(path, directory=True)
        for part in rel.parts:
            path /= part
            if path.is_symlink():
                fail("catalog の symlink は使用できません。", "COLLECTION_INDEX_PATH")
            if path.exists() and path.is_dir():
                self.safe(path, directory=True)
        return path

    def read(self, path, limit):
        self.path(path.relative_to(self.root))
        self.safe(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_size > limit
            ):
                fail(
                    "catalog file の形式・サイズが不正です。",
                    "COLLECTION_INDEX_INTEGRITY",
                )
            data = stream.read(limit + 1)
            if (
                len(data) > limit
                or os.fstat(stream.fileno()).st_size != info.st_size
                or len(data) != info.st_size
            ):
                fail(
                    "読み取り中に catalog file が変更されました。",
                    "COLLECTION_INDEX_INTEGRITY",
                )
            return data

    def capacity(self, size):
        usage = shutil.disk_usage(self.root)
        if usage.free - size <= max(1024**3, int(usage.total * 0.02)):
            fail(
                "保護空き容量（1 GiB または 2%）を確保できません。",
                "COLLECTION_INDEX_CAPACITY",
            )

    def atomic(self, path, data):
        self.capacity(len(data) * 2)
        self.path(path.relative_to(self.root))
        fd, temporary = tempfile.mkstemp(
            prefix="write-",
            dir=self.path("staging") if self.path("staging").exists() else self.root,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @contextmanager
    def db(self):
        path = self.path("index.sqlite3")
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        self.safe(path)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.path("index.sqlite3" + suffix)
            if sidecar.exists():
                self.safe(sidecar)
        db = sqlite3.connect(path, timeout=5)
        try:
            with db:
                yield db
        except sqlite3.Error as exc:
            raise CatalogError(
                "COLLECTION_INDEX_STORAGE",
                "catalog 索引の読み書きに失敗しました。整合性・容量を確認してください。",
            ) from exc
        finally:
            db.close()

    def object_path(self, digest):
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            fail("object hash が不正です。")
        return self.path(f"objects/sha256/{digest[:2]}/{digest}")

    def validate(self, record, *, verify_content=True):
        keys = {
            "schema_version",
            "scope_id",
            "id",
            "device_id",
            "hostname",
            "source_id",
            "kind",
            "collected_at",
            "status",
            "object",
        }
        if (
            not isinstance(record, dict)
            or set(record) not in (keys, keys | {"provenance"})
            or type(record["schema_version"]) is not int
            or record["schema_version"] != 1
            or record["scope_id"] != self.scope_id
        ):
            fail("record の schema・scope が不正です。", "COLLECTION_INDEX_INTEGRITY")
        provenance = record.get("provenance", {})
        if (
            not isinstance(provenance, dict)
            or set(provenance)
            - {
                "source_store_id",
                "collection_id",
                "phase",
                "manifest_sha256",
                "source_file",
                "source_sha256",
                "job_id",
            }
            or any(
                not isinstance(v, str) or len(v) > 4096 or any(ord(c) < 32 for c in v)
                for v in provenance.values()
            )
        ):
            fail("source provenance の形式が不正です。")
        for k in ["device_id", "hostname", "source_id"]:
            name(record[k])
        if (
            not isinstance(record["kind"], str)
            or not isinstance(record["status"], str)
            or record["kind"] not in {"config", "log"}
            or record["status"]
            not in {
                "success",
                "failed",
                "cancelled",
                "unknown",
            }
        ):
            fail("成果物の種別・取得状態が不正です。")
        if timestamp(record["collected_at"]) != record["collected_at"]:
            fail("record の取得日時が正規化されていません。")
        ident = sha(
            encoded(
                [
                    self.scope_id,
                    record["device_id"],
                    record["source_id"],
                    record["kind"],
                ]
            )
        )
        if record["id"] != ident:
            fail("record ID が一致しません。", "COLLECTION_INDEX_INTEGRITY")
        obj = record["object"]
        if record["status"] == "success" and obj is None:
            fail("成功 record に成果物がありません。")
        if obj is not None:
            if (
                not isinstance(obj, dict)
                or set(obj) != {"sha256", "size"}
                or type(obj["size"]) is not int
                or not 0 <= obj["size"] <= self.MAX_OBJECT
            ):
                fail("object metadata が不正です。")
            self.object_path(obj["sha256"])
            if not verify_content:
                return record
            actual, size = self.verify_object(obj["sha256"])
            if actual != obj["sha256"] or size != obj["size"]:
                fail(
                    "保存済み成果物の hash が一致しません。",
                    "COLLECTION_INDEX_INTEGRITY",
                )
        return record

    def register(
        self,
        *,
        device_id,
        hostname,
        source_id,
        kind,
        collected_at,
        status="success",
        data=None,
        _object=None,
        provenance=None,
    ):
        for value in (device_id, hostname, source_id):
            name(value)
        if data is not None and (
            not isinstance(data, bytes)
            or len(data) > min(self.MAX_OBJECT, self.MAX_BYTES)
        ):
            fail("成果物は 64 MiB 以下の byte 列にしてください。")
        if (
            kind not in {"config", "log"}
            or status not in {"success", "failed", "cancelled", "unknown"}
            or (status == "success" and data is None and _object is None)
        ):
            fail("成果物種別・状態・本文を確認してください。")
        stamp = timestamp(collected_at)
        record = dict(
            schema_version=1,
            scope_id=self.scope_id,
            device_id=device_id,
            hostname=hostname,
            source_id=source_id,
            kind=kind,
            collected_at=stamp,
            status=status,
            id=sha(encoded([self.scope_id, device_id, source_id, kind])),
            object=_object if data is None else dict(sha256=sha(data), size=len(data)),
        )
        if provenance is not None:
            record["provenance"] = provenance
        with self.lock.guard():
            target = self.path("records/" + record["id"] + ".json")
            raw = encoded(record)
            if target.exists() and self.read(target, self.MAX_RECORD) != raw:
                fail(
                    "同じ収集識別子の内容が変わっています。",
                    "COLLECTION_INDEX_CONFLICT",
                )
            if data is not None:
                obj = self.object_path(sha(data))
                obj.parent.mkdir(mode=0o700, exist_ok=True)
                self.safe(obj.parent, directory=True)
                if not obj.exists():
                    self.atomic(obj, data)
            self.validate(record)
            if not target.exists():
                self.atomic(target, raw)
            with self.db() as db:
                self.index(db, record)
        return record

    def verify_object(self, digest):
        path = self.object_path(digest)
        self.safe(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        hasher, size = hashlib.sha256(), 0
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > self.MAX_OBJECT:
                fail("object の形式・サイズが不正です。", "COLLECTION_INDEX_INTEGRITY")
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > self.MAX_OBJECT:
                    fail("object の上限を超えています。", "COLLECTION_INDEX_INTEGRITY")
                hasher.update(chunk)
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ) or size != before.st_size:
                fail(
                    "読み取り中に object が変更されました。",
                    "COLLECTION_INDEX_INTEGRITY",
                )
        return hasher.hexdigest(), size

    def register_file(self, source_path, *, expected_sha256, **metadata):
        """Copy a caller-authorized immutable source without loading it into RAM."""
        self.object_path(expected_sha256)  # Validate digest before copying.
        source = Path(source_path).absolute()
        if any(path.is_symlink() for path in [source, *source.parents]):
            fail("source の symlink は使用できません。", "COLLECTION_INDEX_PATH")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        temporary = None
        try:
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_uid != os.getuid()
                    or before.st_size > self.MAX_OBJECT
                ):
                    fail(
                        "source の所有者・形式・サイズを確認してください。",
                        "COLLECTION_INDEX_PATH",
                    )
                self.capacity(before.st_size * 2 + self.MAX_RECORD)
                target_fd, temporary = tempfile.mkstemp(
                    prefix="source-", dir=self.path("staging")
                )
                hasher, size = hashlib.sha256(), 0
                with os.fdopen(target_fd, "wb") as output:
                    while chunk := stream.read(1024 * 1024):
                        size += len(chunk)
                        if size > self.MAX_OBJECT:
                            fail("source の上限を超えています。")
                        self.capacity(len(chunk) + self.MAX_RECORD)
                        output.write(chunk)
                        hasher.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                after = os.fstat(stream.fileno())
                if (
                    (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                    or size != before.st_size
                    or hasher.hexdigest() != expected_sha256
                ):
                    fail(
                        "source の hash・サイズが一致しません。",
                        "COLLECTION_INDEX_INTEGRITY",
                    )
            with self.lock.guard():
                obj = self.object_path(expected_sha256)
                obj.parent.mkdir(mode=0o700, exist_ok=True)
                self.safe(obj.parent, directory=True)
                if not obj.exists():
                    os.replace(temporary, obj)
                    folder_fd = os.open(obj.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(folder_fd)
                    finally:
                        os.close(folder_fd)
            return self.register(
                **metadata, _object=dict(sha256=expected_sha256, size=size)
            )
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def index(self, db, record):
        db.execute(
            "INSERT INTO records VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET device=excluded.device,kind=excluded.kind,at=excluded.at,status=excluded.status",
            (
                record["id"],
                record["device_id"],
                record["kind"],
                record["collected_at"],
                record["status"],
            ),
        )

    def load(self, ident, *, verify_content=True):
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{64}", ident):
            fail("record ID が不正です。")
        try:
            record = json.loads(
                self.read(self.path("records/" + ident + ".json"), self.MAX_RECORD)
            )
        except (ValueError, OSError) as exc:
            raise CatalogError(
                "COLLECTION_INDEX_INTEGRITY", "record を読み取れません。"
            ) from exc
        if not isinstance(record, dict) or record.get("id") != ident:
            fail("record の ID が一致しません。", "COLLECTION_INDEX_INTEGRITY")
        return self.validate(record, verify_content=verify_content)

    def latest(self, device_id, kind="config", *, success_only=True, at_or_before=None):
        name(device_id)
        if kind not in {"config", "log"}:
            fail("成果物種別が不正です。")
        cutoff = timestamp(at_or_before)
        with self.lock.guard(), self.db() as db:
            return self._latest(db, device_id, kind, success_only, cutoff)

    def _latest(
        self, db, device_id, kind, success_only, cutoff, *, verify_content=True
    ):
        query = "SELECT id,at,status FROM records WHERE device=? AND kind=? AND at IS NOT NULL"
        params = [device_id, kind]
        if cutoff is not None:
            query += " AND at<=?"
            params.append(cutoff)
        if success_only:
            query += " AND status='success'"
        row = db.execute(query + " ORDER BY at DESC,id DESC LIMIT 1", params).fetchone()
        if not row:
            return None
        record = self.load(row[0], verify_content=verify_content)
        if (
            record["device_id"] != device_id
            or record["collected_at"] != row[1]
            or record["status"] != row[2]
            or record["kind"] != kind
            or (success_only and record["status"] != "success")
            or record["collected_at"] is None
            or (cutoff is not None and record["collected_at"] > cutoff)
        ):
            fail(
                "索引と record が一致しません。再構築してください。",
                "COLLECTION_INDEX_INTEGRITY",
            )
        return record

    def snapshot(self, device_ids, *, kinds=("config", "log"), at_or_before=None):
        """Freeze explicit authorized identities under one lock; no implicit scope."""
        if not isinstance(device_ids, (list, tuple, set)):
            fail("snapshot の対象 device ID は一覧で指定してください。")
        identities = sorted(set(name(value) for value in device_ids))
        if not kinds or any(kind not in {"config", "log"} for kind in kinds):
            fail("snapshot の成果物種別が不正です。")
        cutoff = timestamp(at_or_before)
        entries = []
        with self.lock.guard(), self.db() as db:
            for device in identities:
                for kind in sorted(set(kinds)):
                    record = self._latest(db, device, kind, True, cutoff)
                    entries.append(
                        dict(
                            device_id=device,
                            kind=kind,
                            record_id=record["id"] if record else None,
                            collected_at=record["collected_at"] if record else None,
                        )
                    )
        snapshot = dict(
            schema_version=1,
            scope_id=self.scope_id,
            at_or_before=cutoff,
            entries=entries,
        )
        return dict(snapshot, id=sha(encoded(snapshot)))

    def content(self, ident):
        with self.lock.guard():
            record = self.load(ident)
            if record["object"] is None:
                return None
            data = self.read(
                self.object_path(record["object"]["sha256"]), self.MAX_BYTES
            )
            if (
                sha(data) != record["object"]["sha256"]
                or len(data) != record["object"]["size"]
            ):
                fail("保存済み成果物が変更されています。", "COLLECTION_INDEX_INTEGRITY")
            return data

    def rebuild(self):
        with self.lock.guard(), self.db() as db:
            # Transactional replacement preserves the previous index on any failure.
            db.execute("DELETE FROM records")
            count = 0
            for path in sorted(self.path("records").iterdir()):
                if path.suffix != ".json" or not path.is_file():
                    fail(
                        "records に未対応の file があります。",
                        "COLLECTION_INDEX_INTEGRITY",
                    )
                record = self.load(path.stem)
                self.index(db, record)
                count += 1
            return count
