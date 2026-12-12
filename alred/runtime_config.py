"""Explicit cooperative device identity and lock routing; independent of Web DB."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import stat

import yaml

from .runtime_locks import LockRoot, LockError


def invalid(message):
    raise LockError("RUNTIME_CONFIG_INVALID", message)


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            invalid("runtime 設定の mapping 形式が不正です。")
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                invalid("runtime 設定の key が重複、または文字列ではありません。")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def read_document(path):
    if os.name != "posix":
        raise LockError(
            "RUNTIME_LOCK_UNSUPPORTED",
            "共通 runtime 設定は POSIX local filesystem が必要です。",
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 1024**2
                or info.st_mode & 0o022
                or info.st_uid not in {0, os.getuid()}
            ):
                invalid("runtime 設定の形式・所有者・権限・サイズを確認してください。")
            data = stream.read(1024**2 + 1)
        if len(data) > 1024**2:
            invalid("runtime 設定が上限を超えています。")
        if any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(data)):
            invalid("runtime 設定に YAML alias は使用できません。")
        value = yaml.load(data, Loader=UniqueLoader)
    except (OSError, yaml.YAMLError, UnicodeError, RecursionError, ValueError) as exc:
        raise LockError(
            "RUNTIME_CONFIG_INVALID", "runtime 設定を読み取れません。"
        ) from exc
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
    ):
        invalid("runtime 設定の schema_version は 1 が必要です。")
    return value, hashlib.sha256(data).hexdigest()


def relative_path(value, base):
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(c) < 32 for c in value)
    ):
        invalid("runtime 設定の path が不正です。")
    path = Path(value)
    # Normalize '..' without resolving symlinks; LockRoot rejects aliased roots.
    return Path(os.path.abspath(base / path))


def address(value):
    if not isinstance(value, str) or not value:
        invalid("機器の接続先が不正です。")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", value):
            invalid("機器の接続先は IP または DNS 名にしてください。")
        return value.lower().rstrip(".")


@dataclass(frozen=True)
class RuntimeConfig:
    source: Path
    sha256: str
    root: Path
    devices: dict

    def resources(self, hosts):
        result = []
        for host in hosts:
            definition = self.devices.get(host.get("hostname"))
            if not definition or address(host.get("ip")) not in definition["addresses"]:
                raise LockError(
                    "RUNTIME_DEVICE_UNMAPPED",
                    "対象機器・接続先が runtime 設定と一致しません。接続せず定義を確認してください。",
                )
            result.append("device:" + definition["resource_id"])
        if len(set(result)) != len(result):
            raise LockError(
                "RUNTIME_DEVICE_DUPLICATE",
                "同じ機器 ID の alias が複数選択されています。対象を一本化してください。",
            )
        return sorted(result)


def load_runtime_config(explicit=None, *, cwd=None):
    cwd = Path(cwd or Path.cwd())
    if explicit is not None:
        source = relative_path(explicit, cwd)
    else:
        marker = cwd / ".lock"
        if not os.path.lexists(marker):
            return None
        value, _ = read_document(marker)
        if set(value) != {"schema_version", "runtime_config"}:
            invalid(".lock は schema_version と runtime_config を指定してください。")
        source = relative_path(value["runtime_config"], marker.parent)
    value, digest = read_document(source)
    if set(value) != {"schema_version", "locks", "devices"}:
        invalid("runtime 設定は schema_version・locks・devices のみ対応しています。")
    locks, devices = value["locks"], value["devices"]
    if not isinstance(locks, dict) or set(locks) != {"root"}:
        invalid("locks.root を指定してください。")
    root = relative_path(locks["root"], source.parent)
    if not isinstance(devices, dict) or len(devices) > 10000:
        invalid("devices は最大 10000 件の hostname mapping にしてください。")
    endpoints, normalized = {}, {}
    for host, definition in devices.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", host):
            invalid("devices の hostname が不正です。")
        if not isinstance(definition, dict) or set(definition) != {
            "resource_id",
            "addresses",
        }:
            invalid("機器定義は resource_id と addresses が必要です。")
        ident, addresses = definition["resource_id"], definition["addresses"]
        if not isinstance(ident, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", ident
        ):
            invalid("resource_id が不正です。")
        if not isinstance(addresses, list) or not 1 <= len(addresses) <= 32:
            invalid("addresses は 1〜32 件のリストにしてください。")
        addresses = tuple(address(a) for a in addresses)
        for endpoint in addresses:
            if endpoint in endpoints and endpoints[endpoint] != ident:
                invalid("同じ接続先に異なる resource_id が割り当てられています。")
            endpoints[endpoint] = ident
        normalized[host] = {"resource_id": ident, "addresses": addresses}
    return RuntimeConfig(source, digest, root, normalized)


class DeviceGuard:
    def __init__(self):
        self.uncertain = False
        self.release_on_error = False
        self.lease = None

    def begin(self):
        self.uncertain = True

    def complete(self, successful):
        self.uncertain = not successful


@contextmanager
def device_guard(args, hosts, operation, logger):
    from .lab_access import require_working_directory_access
    from .utils import get_ssh_options
    route=getattr(args,'_ssh_bastion_session',None)
    options=dict(hosts=hosts,ssh_port=getattr(args,'ssh_port',get_ssh_options()['port']),
                 route=route,route_record=getattr(args,'_ssh_bastion_record',None),
                 expected_id=getattr(args,'_lab_runtime_binding_id',None))
    if getattr(args,'_lab_project_root',None):
        from .lab_access import require_project_device_access
        from .project import Project
        lab=require_project_device_access(Project(args._lab_project_root),**options)
    else:
        lab=require_working_directory_access(**options)
    if lab and getattr(args,'transport','ssh')!='ssh':
        from .project import fail
        fail('初期 Lab binding では --transport ssh を指定してください。','PROJECT_LAB_RUNTIME_UNCONFIRMED')
    config = (
        args._resolved_runtime_config
        if hasattr(args, "_resolved_runtime_config")
        else load_runtime_config(getattr(args, "runtime_config", None))
    )
    work_path = getattr(args, "work_lease", None)
    if work_path:
        from .overlay_work_lease import read as read_work
        _, work = read_work(work_path)
        if config is None or str(config.root) != work["root"]:
            invalid("作業排他と共通 runtime 設定の保存先が一致しません。")
        args._reservation_capability = work["capability"]
    guard = DeviceGuard()
    if lab:
        from .lab_access import runtime_config as lab_config
        fixed=lab_config(lab,hosts)
        if config is not None and (config.root!=fixed.root or config.resources(hosts)!=fixed.resources(hosts)):
            invalid('Lab binding と共通 lock root／機器 resource が一致しません。')
        config=fixed
    if config is None or not hosts:
        yield guard
        return
    resources = config.resources(hosts)
    try:
        root = LockRoot(config.root)
        lease = root.acquire(
            resources,
            operation,
            reservation_capability=getattr(args, "_reservation_capability", None),
        )
    except OSError as exc:
        raise LockError(
            "RUNTIME_LOCK_STORAGE",
            "共通 lock を保存できません。容量・権限を確認してください。",
        ) from exc
    logger.info(
        "RUNTIME LOCK root=%s config=%s sha256=%s targets=%d",
        config.root,
        config.source,
        config.sha256,
        len(resources),
    )
    guard.lease = lease
    previous_checkpoint = getattr(args, "_collection_checkpoint", None)
    installed_checkpoint = bool(work_path and operation == "device-read")
    if installed_checkpoint:
        from .collection_control import ReservationCheckpoint
        from .runtime_reservations import Reservations
        args._collection_checkpoint = ReservationCheckpoint(
            Reservations(root), work["capability"], previous_checkpoint
        )
    try:
        from .runtime_dispatch import execution
        capability = getattr(args, "_reservation_capability", None)
        operation_ref = "runtime:" + str(config.root)
        if work_path:
            from .runtime_reservations import Reservations
            try:
                operation_ref = Reservations(root).work_reference(work["id"], capability)
            except LockError as exc:
                if installed_checkpoint:
                    from .collection_control import ReservationCollectionStopped
                    raise ReservationCollectionStopped(exc) from exc
                raise
        with execution(root, capability, resources, operation_ref):
            yield guard
    except BaseException as exc:
        from .collection_control import CollectionStopped, ReservationCollectionStopped
        if guard.release_on_error and not guard.uncertain or operation == "device-read" and not guard.uncertain and isinstance(exc, (CollectionStopped, KeyboardInterrupt)):
            # The collector's executor context has joined workers and closed SSH.
            lease.release()
            if isinstance(exc, ReservationCollectionStopped):
                raise exc.error from exc
            raise
        logger.warning(
            "RUNTIME_LOCK_REVIEW_REQUIRED: 中断・例外のため lock を保持しました。root=%s",
            config.root,
        )
        raise
    else:
        if guard.uncertain:
            logger.warning(
                "RUNTIME_LOCK_REVIEW_REQUIRED: 投入・保存結果が不確定です。lock を保持しました。root=%s",
                config.root,
            )
        else:
            try:
                lease.release()
            except OSError as exc:
                raise LockError(
                    "RUNTIME_LOCK_STORAGE",
                    "lock 解放を確認できません。再診断してください。",
                ) from exc
    finally:
        if installed_checkpoint:
            if previous_checkpoint is None:
                del args._collection_checkpoint
            else:
                args._collection_checkpoint = previous_checkpoint
