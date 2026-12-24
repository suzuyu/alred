"""Private receipt journal. All changes require the shared backup maintenance lock."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import shutil
import sqlite3

from ..backup_barrier import maintenance
from ..backup_crypto import BackupCryptoError, capacity
from ..backup_snapshot import BackupSnapshotError
from ..collection_catalog import CatalogError
from ..project import ProjectError
from ..runtime_locks import LockError
from ..ssh_bastion import BastionError
from .backup_maintenance import administrator
from .config import WebUIError, atomic_private, private_directory, read_private
from .recovery_models import History, Record

UPLOAD = 1024**3
EXPAND = 4 * UPLOAD
LIFETIME = 900
SAFE_ID = re.compile("[0-9a-f]{32}")
EXPECTED = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    OverflowError,
    RecursionError,
    sqlite3.Error,
    ProjectError,
    CatalogError,
    LockError,
    BastionError,
    WebUIError,
    BackupSnapshotError,
    BackupCryptoError,
)


def denied():
    raise WebUIError(
        "BACKUP_REFERENCE", "操作対象が見つからないか、権限が変更されました。", 409
    )


def busy():
    raise WebUIError(
        "BACKUP_BUSY",
        "別のバックアップ・復元処理が実行中です。履歴を確認してください。",
        409,
    )


def public(row):
    return Record.model_validate(
        {k: v for k, v in row.items() if not k.startswith("_")}
    ).model_dump(by_alias=True, exclude_none=True)


def control(store):
    return store.state / "backup-plans" / "recovery"


def recovery_root(store):
    return store.state.parent / "recoveries"


def destination(store, ident):
    if not SAFE_ID.fullmatch(ident):
        denied()
    root = recovery_root(store)
    from .backups import policy

    with store.read_snapshot() as db:
        other = [store.state, Path(policy(store, db)["directory"])]
        other.extend(
            Path(r[0]) for r in db.execute("SELECT root FROM project_registry")
        )
    if root.resolve() != root or any(
        p.resolve().is_relative_to(root) or root.is_relative_to(p.resolve())
        for p in other
    ):
        raise WebUIError(
            "BACKUP_LOCATION",
            "復元領域が管理対象と重なっています。保存先を確認してください。",
            409,
        )
    private_directory(root)
    return root / ident


def log(store, actor, row, outcome):
    with store.transaction() as db:
        store.audit(
            db,
            actor["user_id"],
            "backup." + row["kind"],
            outcome,
            json.dumps(
                {
                    k: row[k]
                    for k in (
                        "id",
                        "source",
                        "source_id",
                        "restore_id",
                        "status",
                        "code",
                    )
                    if k in row
                }
            ),
        )


def write(store, row):
    public(row)
    atomic_private(
        control(store) / (row["id"] + ".json"),
        json.dumps(row, allow_nan=False).encode(),
    )


def read(store, ident):
    if not SAFE_ID.fullmatch(ident):
        denied()
    p = control(store) / (ident + ".json")
    if p.resolve() != p:
        denied()
    try:
        row = json.loads(read_private(p, maximum=32768, single_link=True))
    except FileNotFoundError:
        denied()
    if not isinstance(row, dict) or row.get("id") != ident:
        denied()
    public(row)
    return row


def owned(row, actor):
    return (
        row.get("_owner") == actor["user_id"]
        and row.get("_version") == actor["account_version"]
    )


def get(store, actor, ident, kind=None, status=None):
    row = read(store, ident)
    if not owned(row, actor) or kind and row["kind"] != kind:
        denied()
    if status and (
        row["status"] != status or row.get("expires", float("inf")) <= store.clock()
    ):
        raise WebUIError(
            "BACKUP_EXPIRED",
            "期限切れ、または処理済みです。実行履歴を確認し、必要なら再検証してください。",
            409,
        )
    return row


def new(store, actor, kind, **fields):
    return dict(
        id=secrets.token_hex(16),
        at=float(store.clock()),
        actor=actor["username"],
        _owner=actor["user_id"],
        _version=actor["account_version"],
        kind=kind,
        status="running",
        **fields,
    )


def upload_file(store, ident):
    if not SAFE_ID.fullmatch(ident):
        denied()
    return control(store) / (ident + ".upload")


def end_upload(store, ident, status):
    upload = read(store, ident)
    if upload["kind"] != "upload":
        denied()
    upload_file(store, ident).unlink(missing_ok=True)
    upload.update(status=status)
    write(store, upload)


def cleanup_locked(store):
    folder = control(store)
    now = store.clock()
    for path in folder.glob("*.json"):
        row = read(store, path.stem)
        if row["status"] == "running":
            # No active writer can own this record while we hold the exclusive lock.
            row.update(
                status="unknown",
                code="BACKUP_INTERRUPTED",
                message="処理が中断しました。結果を照合してください。",
            )
            if row["kind"] == "upload":
                upload_file(store, row["id"]).unlink(missing_ok=True)
            write(store, row)
        if row.get("expires", now + 1) <= now and row["status"] in {
            "verified",
            "uploaded",
        }:
            if row["kind"] == "upload":
                upload_file(store, row["id"]).unlink(missing_ok=True)
            row.update(status="expired")
            write(store, row)
    # Remove only private scratch created by this recovery service after interruption.
    for path in folder.glob("work-*"):
        if (
            re.fullmatch(r"work-[a-f0-9]{32}-[a-z0-9_]{8}", path.name)
            and not path.is_symlink()
        ):
            private_directory(path)
            shutil.rmtree(path)


@contextmanager
def exclusive(store):
    try:
        with maintenance(store.state):
            folder = control(store)
            if folder.resolve() != folder:
                denied()
            private_directory(folder)
            cleanup_locked(store)
            yield
    except BlockingIOError:
        busy()


def cleanup(store):
    if not control(store).exists():
        return
    try:
        with exclusive(store):
            pass
    except WebUIError as exc:
        if exc.code != "BACKUP_BUSY":
            raise


def ensure_space(folder, n):
    try:
        capacity(folder, n)
    except BackupCryptoError as exc:
        raise WebUIError(
            "BACKUP_CAPACITY",
            "空き容量と保護領域を確保してから再実行してください。",
            409,
        ) from exc


def seal_hash(folder):
    from .large_files import opened, digest_file

    with opened(folder / "restore-seal.json") as f:
        return digest_file(f)


def activation_state(store, row):
    """Resolve a durable receipt against the marker, even after an interrupted response."""
    target = recovery_root(store) / row["restore_id"] / "restored"
    marker = target / "web/restore-required.json"
    receipt = target / "restore-activation.json"
    if (
        target.resolve() != target
        or marker.is_symlink()
        or (target / "web").is_symlink()
    ):
        return "unknown"
    if marker.is_file():
        return "prepared"
    try:
        doc = json.loads(read_private(receipt, maximum=65536, single_link=True))
        if (
            isinstance(doc, dict)
            and doc.get("phase") == "authorized"
            and doc.get("folder") == str(target)
            and doc.get("seal_sha256") == row["seal"] == seal_hash(target)
        ):
            return "authorized"
    except (OSError, WebUIError, ValueError):
        pass
    return "unknown"


def reconcile(store, row):
    if (
        row["kind"] == "restore"
        and row.get("code") != "BACKUP_AUDIT"
        and row.get("seal")
        and row["status"] in ("prepared", "authorized")
    ):
        row = dict(row, status=activation_state(store, row))
        if row["status"] == "authorized":
            row["config"] = str(
                recovery_root(store) / row["id"] / "restored/recovery/webui.yaml"
            )
    return public(row)


def history(store, token):
    actor = administrator(store, token)
    cleanup(store)
    rows = []
    for path in control(store).glob("*.json"):
        row = read(store, path.stem)
        if owned(row, actor):
            rows.append(row)
    rows.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    from .. import __version__

    result = History(
        current_version=__version__,
        items=[reconcile(store, row) for row in rows[:100]],
        upload_limit=UPLOAD,
        expansion_limit=EXPAND,
        lifetime=LIFETIME,
        available=shutil.disk_usage(store.state.parent).free,
        directory=str(recovery_root(store)),
    )
    administrator(store, token)
    return result
