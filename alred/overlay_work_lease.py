"""Optional filesystem work leases for standalone CLI, without Web sessions."""

import json
import os
from pathlib import Path
import stat

from .runtime_locks import LockRoot, LockError
from .runtime_reservations import Reservations


def read(path):
    candidate = Path(path).absolute()
    if any(p.is_symlink() for p in [candidate, *candidate.parents]):
        raise LockError(
            "RUNTIME_RESERVATION_INVALID",
            "作業排他ファイルに symlink は使用できません。",
        )
    fd = os.open(candidate, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or info.st_size > 65536
            or info.st_uid != os.getuid()
        ):
            raise LockError(
                "RUNTIME_RESERVATION_INVALID",
                "作業排他ファイルは本人所有・権限 0600 にしてください。",
            )
        value = json.load(stream)
    if (
        not isinstance(value, dict)
        or set(value)
        != {"schema_version", "root", "id", "capability", "operation_ref", "started_at"}
        or value["schema_version"] != 1
    ):
        raise LockError(
            "RUNTIME_RESERVATION_INVALID", "作業排他ファイルの形式を確認してください。"
        )
    root = Reservations(LockRoot(value["root"]))
    root.work_reference(value["id"], value["capability"])
    return root, value


def start(workspace, runtime, hosts, path):
    from .operation import now_in_timezone
    import getpass

    operation_ref = Path(workspace.operation_root).absolute()
    if any(p.is_symlink() for p in (operation_ref, *operation_ref.parents)):
        raise LockError("RUNTIME_RESERVATION_INVALID", "作業排他の参照先を確認してください。")
    root = Reservations(LockRoot(runtime.root))
    candidate = Path(path).absolute()
    if any(p.is_symlink() for p in candidate.parents):
        raise LockError(
            "RUNTIME_RESERVATION_INVALID", "保存先に symlink は使用できません。"
        )
    # Claim the output name before reserving resources; never overwrite a token.
    fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as output:
        value = root.reserve(
            runtime.resources(hosts), owner="cli:" + getpass.getuser(), mode="write"
        )
        saved = dict(
            schema_version=1,
            root=str(Path(runtime.root).absolute()),
            id=value["id"],
            capability=value["capability"],
            operation_ref=str(operation_ref),
            started_at=now_in_timezone(workspace.timezone).isoformat(),
        )
        json.dump(saved, output)
        output.flush()
        os.fsync(output.fileno())
    root.pin_work(value["id"], value["capability"], str(operation_ref))
    return candidate


def bound_lease(path, workspace):
    root, value = read(path)
    reference = str(workspace.operation_root.resolve())
    if root.work_reference(value["id"], value["capability"]) != reference:
        raise LockError("RUNTIME_RESERVATION_CONFLICT", "対象の作業と変更予約が一致しません。")
    return root, value


def release(root, value, *, expected_work_ref=None):
    item = root.check(value["capability"])
    return root.update(value["id"], value["capability"], item["version"],
                       action="release", expected_work_ref=expected_work_ref)


def finish(path):
    return release(*read(path))


def transfer(path, workspace, targets):
    """Move a retained work reservation to a newly reviewed fresh-before plan."""
    from .overlay_preparation_baseline import require_fresh_before

    root, value = read(path)
    snapshot = json.loads(
        (workspace.operation_root / "health/before/snapshot.json").read_bytes()
    )
    require_fresh_before({"created_at": value["started_at"]}, snapshot, targets)
    root.pin_work(
        value["id"],
        value["capability"],
        str(Path(workspace.operation_root).absolute()),
        previous_ref=value["operation_ref"],
    )
