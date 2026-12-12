"""Atomic cooperative reservations. No Web accounts, sessions or job database."""

import hashlib
import math
import os
import secrets
import tempfile
import time

from .runtime_locks import content, fail, resource_name

MAX_BYTES = 4 * 1024**2


class Reservations:
    def __init__(self, root, *, clock=time.time):
        self.root, self.clock = root, clock
        self.path = root.root / "reservations.json"

    def _read(self):
        row = self.root.read(self.path, maximum=MAX_BYTES, schema_versions=(1, 2))
        if row is None:
            return []
        document = row["document"]
        items = document.get("items")
        if (
            set(document) != {"schema_version", "items"}
            or not isinstance(items, list)
            or len(items) > 128
        ):
            fail("予約管理データが不正です。", "RUNTIME_RESERVATION_INVALID")
        seen, all_resources = set(), set()
        for item in items:
            if (
                not isinstance(item, dict)
                or set(item) - {"work_ref", "lease_schema", "mutation_at", "mutation_ref"}
                != {
                    "id",
                    "capability_hash",
                    "owner",
                    "resources",
                    "mode",
                    "created_at",
                    "expires_at",
                    "last_activity",
                    "version",
                    "released",
                }
                or not isinstance(item["id"], str)
                or len(item["id"]) != 32
                or item["id"] in seen
                or not isinstance(item["capability_hash"], str)
                or len(item["capability_hash"]) != 64
                or not isinstance(item["owner"], str)
                or type(item["version"]) is not int
                or item["version"] < 1
                or type(item["released"]) is not bool
                or not isinstance(item["mode"], str)
                or item["mode"] not in {"write", "all"}
                or any(
                    type(item[k]) not in (int, float) or not math.isfinite(item[k])
                    for k in ("created_at", "expires_at", "last_activity")
                )
            ):
                fail("予約管理データが不正です。", "RUNTIME_RESERVATION_INVALID")
            if item.get("work_ref") is not None and (not isinstance(item["work_ref"], str) or not item["work_ref"].startswith("/")):
                fail("作業排他の参照が不正です。", "RUNTIME_RESERVATION_INVALID")
            if (('mutation_at' in item) != ('mutation_ref' in item)):
                fail("変更開始の記録が不完全です。", "RUNTIME_RESERVATION_INVALID")
            if (item.get("lease_schema") not in {None, 2}
                or item.get("mutation_at") is not None and (type(item["mutation_at"]) not in (int, float) or not math.isfinite(item["mutation_at"]))
                or item.get("mutation_ref") is not None and not isinstance(item["mutation_ref"], str)):
                fail("変更開始証跡の形式が不正です。", "RUNTIME_RESERVATION_INVALID")
            resources = self._resources(item["resources"])
            if resources != item["resources"] or all_resources.intersection(resources):
                fail(
                    "予約管理データの対象が重複しています。",
                    "RUNTIME_RESERVATION_INVALID",
                )
            all_resources.update(resources)
            seen.add(item["id"])
        return items

    @staticmethod
    def _resources(resources):
        if not isinstance(resources, (list, tuple)) or not 1 <= len(resources) <= 2000:
            fail(
                "予約対象は 1～2000 件の資源を指定してください。",
                "RUNTIME_RESERVATION_INPUT",
            )
        for resource in resources:
            resource_name(resource)
            if not resource.startswith("device:"):
                fail("機器資源だけを予約してください。", "RUNTIME_RESERVATION_INPUT")
        return sorted(set(resources))

    def _write(self, items):
        # Old readers must reject the new expiry/dispatch contract, not bypass it.
        data = content(dict(schema_version=2, items=items))
        if len(data) > MAX_BYTES:
            fail("予約管理データの上限を超えています。", "RUNTIME_RESERVATION_INPUT")
        fd, temporary = tempfile.mkstemp(prefix=".reservation-", dir=self.root.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.root.sync()
        finally:
            if os.path.lexists(temporary):
                os.unlink(temporary)

    def _active(self, item):
        now = self.clock()
        if self._protected(item):
            return not item["released"]
        return not item["released"] and item["created_at"] <= now < min(
            item["expires_at"], item["last_activity"] + 600
        )

    @staticmethod
    def _protected(item):
        # Legacy work records have no proof that nothing was sent.
        return item.get("mutation_at") is not None or bool(item.get("work_ref") and item.get("lease_schema") != 2)

    def _busy(self, item):
        if any(self.root.read(self.root.path(r,suffix)) is not None
               for r in item['resources'] for suffix in ('lock','hold')):
            return True
        if not item['released'] and self._protected(item) and item.get('work_ref'):
            from .operation import load_operation_metadata,OperationError
            try:
                return load_operation_metadata(item['work_ref'])['spec']['workflow_state'] not in {'completed','rollback_closed'}
            except (OperationError,OSError,ValueError):
                return True
        return False

    def _public(self, item):
        return {
            **{k: v for k, v in item.items() if k not in {"capability_hash", "work_ref", "mutation_ref"}},
            "active": self._active(item),
            "work_active": bool(item.get("work_ref")) and self._active(item),
            "protection": "mutation_pending" if self._protected(item) else "preflight",
            "generation": item["id"],
            "busy": self._busy(item),
        }

    def listing(self):
        # Reading never renews idle time or grants access.
        with self.root.guard():
            return [self._public(item) for item in self._read()]

    def reserve(self, resources, *, owner, minutes=30, mode="write"):
        resources = self._resources(resources)
        if (
            type(minutes) is not int
            or minutes not in {15, 30, 60, 120}
            or mode not in {"write", "all"}
        ):
            fail(
                "予約時間・排他 mode を確認してください。", "RUNTIME_RESERVATION_INPUT"
            )
        resource_name(owner)
        with self.root.guard():
            items = [i for i in self._read() if self._active(i) or self._busy(i)]
            if len(items) >= 128 or any(
                set(resources).intersection(i["resources"]) for i in items
            ):
                fail("対象の変更予約が競合しています。", "RUNTIME_RESERVATION_CONFLICT")
            for resource in resources:
                state = self.root._inspect(resource)
                if state["lock"] or state["hold"]:
                    fail(
                        "対象機器は実行中または復旧確認待ちです。",
                        "RUNTIME_RESERVATION_CONFLICT",
                    )
            capability = secrets.token_hex(32)
            now = self.clock()
            item = dict(
                id=secrets.token_hex(16),
                capability_hash=hashlib.sha256(capability.encode()).hexdigest(),
                owner=owner,
                resources=resources,
                mode=mode,
                created_at=now,
                expires_at=now + minutes * 60,
                last_activity=now,
                version=1,
                released=False,
                lease_schema=2,
            )
            self._write([*items, item])
            return dict(self._public(item), capability=capability)

    def check(self, capability, *, activity=False):
        """Fence a queued/running reader at every safe dispatch boundary."""
        with self.root.guard():
            items = self._read()
            item = next((i for i in items if self._owns(i, capability)), None)
            if item is None or not self._active(item):
                fail("予約期限が切れました。予約を再取得して Before から再実行してください。", "RUNTIME_RESERVATION_EXPIRED")
            if activity:
                item["last_activity"] = self.clock()
                self._write(items)
            return self._public(item)

    def begin_mutation(self, capability, *, operation_ref, resources):
        """Durable intent under the same guard as expiry, before transport."""
        with self.root.guard():
            items = self._read()
            item = next((i for i in items if self._owns(i, capability)), None)
            if item is None or not self._active(item):
                fail("変更送信前に予約が失効しました。再取得して Before を再収集してください。", "RUNTIME_RESERVATION_EXPIRED")
            if not set(resources) <= set(item["resources"]) or item.get("work_ref") not in {None, operation_ref}:
                fail("変更送信の対象・作業と予約が一致しません。", "RUNTIME_RESERVATION_CONFLICT")
            if item.get("mutation_ref") not in {None, operation_ref}:
                fail("予約を別の作業へ流用できません。", "RUNTIME_RESERVATION_CONFLICT")
            if item.get("mutation_at") is None:
                item.update(mutation_at=self.clock(), mutation_ref=operation_ref)
                self._write(items)
            return self._public(item)

    @staticmethod
    def _owns(item, capability):
        return isinstance(capability, str) and secrets.compare_digest(
            item["capability_hash"], hashlib.sha256(capability.encode()).hexdigest()
        )

    def update(self, ident, capability, version, *, action, minutes=30, expected_work_ref=None):
        if (
            action not in {"activity", "extend", "release"}
            or type(minutes) is not int
            or minutes not in {15, 30, 60, 120}
        ):
            fail("予約操作が不正です。", "RUNTIME_RESERVATION_INPUT")
        with self.root.guard():
            items = self._read()
            item = next((i for i in items if i["id"] == ident), None)
            if (
                item is None
                or not self._owns(item, capability)
                or item["version"] != version
            ):
                fail(
                    "予約の所有者・版を再確認してください。",
                    "RUNTIME_RESERVATION_CONFLICT",
                )
            if action == "release":
                if expected_work_ref is not None and item.get("work_ref") != expected_work_ref:
                    fail("終了する作業と返却対象の変更予約が一致しません。", "RUNTIME_RESERVATION_CONFLICT")
                if any(self.root._inspect(r)[k] for r in item['resources'] for k in ('lock','hold')):
                    fail("実行中・状態確認待ちの機器があります。排他は保持します。", "RUNTIME_RESERVATION_CONFLICT")
                if item.get("work_ref"):
                    from .operation import load_operation_metadata
                    metadata = load_operation_metadata(item["work_ref"])
                    if item.get("mutation_at") is not None and metadata["spec"]["workflow_state"] not in {"completed", "rollback_closed"}:
                        fail("変更送信開始後の排他は作業終了または切り戻し確認まで保持します。", "RUNTIME_RESERVATION_CONFLICT")
                    # Before sending, explicit cancellation invalidates the work lease.
                    if metadata["spec"]["workflow_state"] == "rollback_closed":
                        from .rollback_review import validate_closure
                        from .operation import OperationError
                        try:
                            validate_closure(item["work_ref"])
                        except (OperationError, OSError, ValueError, KeyError):
                            fail("切り戻し終了の証跡を検証できません。排他は保持します。", "RUNTIME_RESERVATION_CONFLICT")
                    if metadata["spec"]["workflow_state"] not in {None, "planned", "plan_ready", "approved", "completed", "rollback_closed"} or any(self.root._inspect(r)[k] for r in item["resources"] for k in ("lock", "hold")):
                        fail("投入中・復旧確認中の作業排他は解放できません。Operation と機器を照合してください。", "RUNTIME_RESERVATION_CONFLICT")
                    item.pop("work_ref", None)
                item["released"] = True
            else:
                if not self._active(item):
                    fail(
                        "予約が失効しています。再取得してください。",
                        "RUNTIME_RESERVATION_EXPIRED",
                    )
                item["last_activity"] = self.clock()
                if action == "extend":
                    item["expires_at"] = self.clock() + minutes * 60
            item["version"] += 1
            self._write(items)
            return self._public(item)

    def require_mutation_owner(self, ident, capability, owner, operation_ref):
        """Verify the protected reservation of an already dispatched operation."""
        with self.root.guard():
            item = next((i for i in self._read() if i["id"] == ident), None)
            if (
                not item
                or not self._owns(item, capability)
                or not self._active(item)
                or item["owner"] != owner
                or item.get("mutation_at") is None
                or item.get("mutation_ref") != operation_ref
                or item.get("work_ref") not in {None, operation_ref}
                or self._busy(item)
            ):
                fail(
                    "元の作業の投入記録と有効な変更予約を確認してください。",
                    "RUNTIME_RESERVATION_CONFLICT",
                )

    def work_reference(self, ident, capability):
        with self.root.guard():
            item = next((i for i in self._read() if i["id"] == ident), None)
            if not item or not self._owns(item, capability) or not self._active(item):
                fail("有効な作業予約がありません。", "RUNTIME_RESERVATION_EXPIRED")
            return item.get("work_ref")

    def pin_work(self, ident, capability, operation_ref, *, previous_ref=None):
        """Retain the cooperative reservation across worker/phase boundaries."""
        from pathlib import Path
        from .operation import load_operation_metadata
        path = Path(operation_ref)
        if not path.is_absolute() or any(p.is_symlink() for p in [path, *path.parents]):
            fail("作業排他の参照先を確認してください。", "RUNTIME_RESERVATION_INVALID")
        load_operation_metadata(path)
        with self.root.guard():
            items = self._read()
            item = next((i for i in items if i["id"] == ident), None)
            if not item or not self._owns(item, capability) or not self._active(item):
                fail("有効な変更予約を取得してください。", "RUNTIME_RESERVATION_EXPIRED")
            if item.get("work_ref") not in {None, previous_ref, str(path)}:
                fail("別の作業で変更予約を使用しています。", "RUNTIME_RESERVATION_CONFLICT")
            if item.get("mutation_ref") not in {None, str(path)}:
                fail("変更送信開始後の予約は別工程に引き継げません。", "RUNTIME_RESERVATION_CONFLICT")
            if any(self.root._inspect(r)[k] for r in item["resources"] for k in ("lock", "hold")):
                fail("機器操作の終了・状態確認後に作業を開始してください。", "RUNTIME_RESERVATION_CONFLICT")
            item["work_ref"] = str(path)
            self._write(items)

    def check_locked(self, resources, operation, capability=None):
        """Caller holds root.guard until device locks are published atomically."""
        if operation not in {
            "device-read",
            "device-write",
            "ssh-key-scan",
            "ssh-key-enroll",
        }:
            return None
        related = []
        for item in self._read():
            if not set(resources).intersection(item["resources"]):
                continue
            active = self._active(item)
            if not active and not self._busy(item):
                continue
            owns = self._owns(item, capability)
            if owns and not active:
                fail(
                    "予約が失効しています。新規実行は開始できません。",
                    "RUNTIME_RESERVATION_EXPIRED",
                )
            if not owns and (operation == "device-write" or item["mode"] == "all"):
                fail(
                    "別の変更予約または安全保持と競合しています。",
                    "RUNTIME_RESERVATION_CONFLICT",
                )
            if owns:
                related.append(item["id"])
        if capability is not None and (
            len(related) != 1
            or not any(
                self._owns(i, capability) and set(resources) <= set(i["resources"])
                for i in self._read()
            )
        ):
            fail("実行対象が予約範囲と一致しません。", "RUNTIME_RESERVATION_CONFLICT")
        return related[0] if related else None
