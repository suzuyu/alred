"""Cooperative local-process locks, independent of Web accounts and job storage."""

from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import time


class LockError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(message, code="RUNTIME_LOCK_CONFLICT"):
    raise LockError(code, message)


def identity(pid=None):
    pid = os.getpid() if pid is None else pid
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        start = fields[19]
    except (OSError, IndexError):
        boot, start = None, None
    uid = os.getuid() if hasattr(os, "getuid") else None
    try:
        os_user = getpass.getuser()
    except (KeyError, OSError):
        if uid is None:
            raise
        # An unprivileged container UID may have no passwd entry.
        os_user = str(uid)
    return {
        "hostname": socket.gethostname(),
        "uid": uid,
        "os_user": os_user,
        "boot_id": boot,
        "pid": pid,
        "start": start,
    }


def alive(owner):
    """True/False/None: PID alone is never sufficient to declare an owner stopped."""
    if (
        not isinstance(owner, dict)
        or type(owner.get("pid")) is not int
        or owner["pid"] <= 0
    ):
        return None
    local = identity()
    if (
        owner.get("hostname") != local["hostname"]
        or not owner.get("boot_id")
        or not owner.get("start")
        or not local["boot_id"]
    ):
        return None
    if owner["boot_id"] != local["boot_id"]:
        return False
    now = identity(owner["pid"])
    if now["start"] is not None:
        return now["start"] == owner["start"]
    try:
        os.kill(owner["pid"], 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    return None


def content(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def fingerprint(value):
    return hashlib.sha256(content(value)).hexdigest()


def resource_name(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 256
        or any(ord(c) < 32 for c in value)
    ):
        fail("資源名が不正です。", "RUNTIME_LOCK_INPUT")
    return hashlib.sha256(value.encode()).hexdigest()


class LockRoot:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if os.name != "posix":
            fail(
                "共通 lock は検証済み POSIX local filesystem で使用してください。",
                "RUNTIME_LOCK_UNSUPPORTED",
            )
        if any(p.is_symlink() for p in [self.root, *self.root.parents]):
            fail("lock root の symlink は使用できません。", "RUNTIME_LOCK_PATH")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            fail(
                "lock root の所有者・書込権限を確認してください。", "RUNTIME_LOCK_PATH"
            )

    def sync(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @contextmanager
    def guard(self):
        import fcntl

        fd = os.open(self.root / "guard", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
            ):
                fail("guard file が不正です。", "RUNTIME_LOCK_PATH")
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        fail(
                            "別の lock 管理処理が進行中です。再確認してください。",
                            "RUNTIME_LOCK_BUSY",
                        )
                    time.sleep(0.01)
            yield
        finally:
            os.close(fd)

    def path(self, resource, suffix="lock"):
        return self.root / f"{resource_name(resource)}.{suffix}"

    def read(self, path, *, maximum=65536, schema_versions=(1,)):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            fail("lock 記録を読み取れません。", "RUNTIME_LOCK_INVALID")
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > maximum
            ):
                fail("lock 記録の形式が不正です。", "RUNTIME_LOCK_INVALID")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                try:
                    value = json.loads(stream.read(maximum + 1))
                    if not isinstance(value, dict) or value.get("schema_version") not in schema_versions:
                        raise ValueError()
                except (ValueError, UnicodeError):
                    fail(
                        "lock 記録が不完全です。OS 管理者による確認が必要です。",
                        "RUNTIME_LOCK_INVALID",
                    )
            return {
                "document": value,
                "identity": [info.st_dev, info.st_ino],
                "hash": fingerprint(value),
            }
        finally:
            os.close(fd)

    def create(self, path, value):
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(content(value))
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        self.sync()
        return self.read(path)

    def inspect(self, resource):
        with self.guard():
            return self._inspect(resource)

    def _inspect(self, resource):
        lock = self.read(self.path(resource))
        hold = self.read(self.path(resource, "hold"))
        if any(
            row and row["document"].get("resource") != resource for row in (lock, hold)
        ):
            fail("資源名と lock 記録が一致しません。", "RUNTIME_LOCK_INVALID")
        value = {"resource": resource, "lock": lock, "hold": hold}
        return {
            **value,
            "confirmation": fingerprint(value),
            "owner_alive": alive(lock["document"].get("owner", {})) if lock else None,
        }

    def listing(self):
        with self.guard():
            names = set()
            invalid = []
            for p in sorted(self.root.iterdir()):
                if p.suffix in {".lock", ".hold"}:
                    try:
                        row = self.read(p)
                        name = row["document"]["resource"]
                        if p.stem != resource_name(name):
                            raise KeyError()
                        names.add(name)
                    except (LockError, KeyError):
                        invalid.append(p.name)
            from .runtime_reservations import Reservations
            reservations = Reservations(self)
            try:
                reserved = [reservations._public(item) for item in reservations._read()]
            except LockError:
                invalid.append("reservations.json")
                reserved = []
            return {
                "reservations": reserved,
                "items": [self._inspect(n) for n in sorted(names)],
                "invalid_files": invalid,
                "root": str(self.root),
            }

    def recover(
        self,
        resource,
        confirmation,
        confirm_resource,
        reason,
        *,
        resolve=False,
        requested_by=None,
    ):
        if resource != confirm_resource or not reason.strip() or len(reason) > 500:
            fail(
                "対象資源を再入力し、停止・状態確認の理由を記載してください。",
                "RUNTIME_LOCK_INPUT",
            )
        with self.guard():
            current = self._inspect(resource)
            if not secrets.compare_digest(current["confirmation"], confirmation):
                fail("lock の状態が変わりました。再診断してください。")
            if resolve:
                if current["lock"] or not current["hold"]:
                    fail("lock が残る状態または保留のない状態は解除できません。")
            elif not current["lock"] or current["owner_alive"] is not False:
                fail(
                    "owner の停止が確認できません。稼働中・確認不能の lock は解除できません。"
                )
            return self._recover_current(current, resource, reason, resolve, requested_by)

    def _recover_current(self, current, resource, reason, resolve, requested_by):
        record = {
            "schema_version": 1,
            "resource": resource,
            "action": "resolve" if resolve else "release",
            "at": time.time(),
            "actor": identity(),
            "requested_by": requested_by,
            "reason": reason.strip(),
            "previous": current,
        }
        self.create(self.root / (secrets.token_hex(16) + ".recovery"), record)
        if resolve:
            self.path(resource, "hold").unlink()
        else:
            if not current["hold"]:
                self.create(
                    self.path(resource, "hold"),
                    {
                        "schema_version": 1,
                        "resource": resource,
                        "reason": "復旧確認待ち",
                        "at": time.time(),
                    },
                )
            self.path(resource).unlink()
        self.sync()
        return self._inspect(resource)

    def recover_many(self, items, reason, *, resolve=False, requested_by=None):
        """Validate the complete selection under one guard before changing any lock."""
        if not items or len(items) > 2000 or not reason.strip() or len(reason) > 500:
            fail("対象・理由を確認してください。", "RUNTIME_LOCK_INPUT")
        with self.guard():
            return self._recover_many_locked(items, reason, resolve, requested_by)

    @contextmanager
    def recovery_transaction(self, resources):
        """Keep the guard until the caller's audit commits; restore on rejection.

        Copies are written before mutation so rollback can use rename even if
        the failure was caused by capacity exhaustion. Recovery journals remain.
        """
        backups = {}
        with self.guard():
            try:
                for resource in sorted(set(resources)):
                    for suffix in ('lock', 'hold'):
                        path = self.path(resource, suffix)
                        value = self.read(path)
                        backup = None
                        if value:
                            backup = self.root / (secrets.token_hex(16) + '.rollback')
                        backups[path] = (backup, value['hash'] if value else None)
                        if backup:
                            self.create(backup, value['document'])
                try:
                    yield
                except BaseException:
                    for path, (backup, original_hash) in backups.items():
                        current = self.read(path)
                        if current and current['hash'] == original_hash:
                            continue
                        if backup:
                            os.replace(backup, path)
                        elif path.exists():
                            path.unlink()
                    self.sync()
                    raise
            finally:
                for backup, _ in backups.values():
                    if backup:
                        backup.unlink(missing_ok=True)


    def _recover_many_locked(self, items, reason, resolve, requested_by):
        if not items or len(items) > 2000 or not reason.strip() or len(reason) > 500:
            fail("対象・理由を確認してください。", "RUNTIME_LOCK_INPUT")
        resources = [item["resource"] for item in items]
        if len(resources) != len(set(resources)):
            fail("対象資源が重複しています。", "RUNTIME_LOCK_INPUT")
        fixed = []
        for item in items:
            current = self._inspect(item["resource"])
            if not secrets.compare_digest(current["confirmation"], item["confirmation"]):
                fail("lock の状態が変わりました。再診断してください。")
            if resolve:
                if current["lock"] or not current["hold"]:
                    fail("lock が残る状態または保留のない状態は解除できません。")
            elif not current["lock"] or current["owner_alive"] is not False:
                fail("owner の停止が確認できません。稼働中・確認不能の lock は解除できません。")
            fixed.append(current)
        return [self._recover_current(current, item["resource"], reason, resolve, requested_by)
                for item, current in zip(items, fixed)]

    def acquire(self, resources, operation, *, reservation_capability=None):
        resources = sorted(set(resources))
        if (
            not resources
            or len(resources) > 2000
            or operation
            not in {"inventory-export", "offline-analysis", "device-read", "device-write", "download-policy", "definition-editor", "ssh-key-scan", "ssh-key-enroll", "zip-maintenance", "artifact-download", "image-load", "test"}
        ):
            fail("lock の対象・操作が不正です。", "RUNTIME_LOCK_INPUT")
        for r in resources:
            resource_name(r)
        held = {}
        owner_token = secrets.token_hex(32)
        with self.guard():
            from .runtime_reservations import Reservations
            reservation_id = Reservations(self).check_locked(resources, operation, reservation_capability)
            try:
                for r in resources:
                    if self.path(r, "hold").exists() or self.path(r, "hold").is_symlink():
                        fail("対象資源は復旧確認待ちです。実行・ロック管理の「復旧確認」で状態を確認し、保留を解除してください。", "RUNTIME_LOCK_RECOVERY_REQUIRED")
                    if (
                        self.path(r).exists()
                        or self.path(r).is_symlink()
                        or self.path(r, "hold").exists()
                        or self.path(r, "hold").is_symlink()
                    ):
                        fail("対象資源は使用中または復旧確認待ちです。")
                    held[r] = self.create(
                        self.path(r),
                        {
                            "schema_version": 1,
                            "resource": r,
                            "owner_token": owner_token,
                            "owner": identity(),
                            "operation": operation,
                            "reservation_id": reservation_id,
                            "at": time.time(),
                        },
                    )
            except BaseException:
                self._release(held)
                raise
        return Lease(self, held)

    def _release(self, held):
        for r, original in reversed(list(held.items())):
            if self.read(self.path(r)) != original:
                fail("取得後に lock が置換されています。解除せず確認してください。")
            self.path(r).unlink()
        self.sync()


class Lease:
    def __init__(self, root, held):
        self.root, self.held = root, held

    def release(self):
        if self.held:
            with self.root.guard():
                self.root._release(self.held)
                self.held = {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # Unknown exceptions may mean partial effects: preserve the locks for diagnosis.
        if exc_type is None:
            self.release()
