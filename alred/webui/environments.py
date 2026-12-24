"""W24 environment selection. Paths are derived from local recovery IDs only."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import Field

from .. import backup_restore_finalize as seal
from ..backup_barrier import runtime_blocker
from . import recovery_state as state
from .backup_maintenance import reader
from .cli import StateLock
from .config import (
    Settings,
    WebUIError,
    atomic_private,
    load_settings,
    private_directory,
    read_private,
    require_restoration_ready,
)
from .large_files import opened, digest_file
from .recovery_models import ID, Hash, Input, Summary
from .store import Store

Target = ID | Literal["original"]
Action = Literal["adopt", "rollback", "cancel"]


class Reservation(Input):
    action: Literal["adopt", "rollback"]
    target: Target
    digest: Hash
    request: ID
    user: int | str | None
    version: int | None


class Selection(Input):
    schema_version: Literal[1] = 1
    revision: int = Field(ge=0)
    chain: list[ID] = Field(max_length=32)
    pending: Reservation | None = None
    outcome: Literal[
        "initial", "pending", "cancelled", "interrupted", "adopted", "reverted"
    ] = "initial"

    @property
    def current(self):
        return self.chain[-1] if self.chain else "original"

    @property
    def previous(self):
        if self.chain:
            return self.chain[-2] if len(self.chain) > 1 else "original"


class Candidate(Input):
    id: ID
    status: Literal["prepared", "authorized", "unknown"]
    summary: Summary


class Listing(Input):
    revision: int
    current: Target
    previous: Target | None
    pending: Target | None
    outcome: str
    isolated: bool
    candidates: list[Candidate]


def error(
    message="環境の記録または復元先が変更されています。状態を再確認してください。",
):
    raise WebUIError("WEBUI_ENVIRONMENT", message, 409)


@contextmanager
def checked():
    try:
        yield
    except WebUIError:
        raise
    except state.EXPECTED as exc:
        raise WebUIError(
            "WEBUI_ENVIRONMENT",
            "環境の検証に失敗しました。保存先、権限、復元記録を確認してください。",
            409,
        ) from exc


def journal(base):
    path = base.state / "backup-plans/environment.json"
    if path.resolve() != path:
        error()
    return path


def read(base):
    with checked():
        try:
            data = read_private(journal(base), maximum=32768, single_link=True)
        except FileNotFoundError:
            return Selection(revision=0, chain=[])
        selection = Selection.model_validate_json(data)
        if (selection.pending is not None) != (selection.outcome == "pending"):
            error()
        if selection.pending:
            destination(selection, selection.pending.action, selection.pending.target)
        return selection


def save(base, selection, **changes):
    path = journal(base)
    private_directory(path.parent)
    if read(base) != selection:
        error()
    updated = Selection.model_validate(
        dict(selection.model_dump(), revision=selection.revision + 1, **changes)
    )
    atomic_private(path, updated.model_dump_json().encode())
    return updated


def location(base, chain):
    path = base.state
    for ident in chain:
        path = path.parent / "recoveries" / ident / "restored/web"
    if path.resolve() != path:
        error()
    return path


def isolated(settings):
    return (
        settings.environment_base is None
        and (settings.state.parent / "restore-activation.json").exists()
    )


def local(settings, store):
    base = settings.environment_base or settings
    selection = read(base)
    if location(base, selection.chain) != store.state:
        error()
    return base, selection


def candidates(store):
    rows = [state.read(store, p.stem) for p in state.control(store).glob("*.json")]
    authorized = {
        (r["restore_id"], r["seal"])
        for r in rows
        if r["kind"] == "activate" and r["status"] == "authorized" and not r.get("code")
    }
    for r in sorted(rows, key=lambda r: r["at"], reverse=True):
        if r["kind"] != "restore" or r["status"] != "prepared" or r.get("code"):
            continue
        status = state.activation_state(store, r)
        if status == "authorized" and (r["id"], r["seal"]) not in authorized:
            status = "unknown"
        yield Candidate(
            id=r["id"], status=status, summary=Summary.model_validate(r["summary"])
        )


def listing(settings, store):
    with checked():
        _, s = local(settings, store)
        return Listing(
            revision=s.revision,
            current=s.current,
            previous=s.previous,
            pending=s.pending.target if s.pending else None,
            outcome=s.outcome,
            isolated=isolated(settings),
            candidates=list(candidates(store)),
        )


def selected(base, chain):
    if not chain:
        return base
    path = location(base, chain)
    folder = seal.root_path(path.parent)
    parent = Store(location(base, chain[:-1]))
    row = state.read(parent, chain[-1])
    if (
        row["kind"] != "restore"
        or row.get("code")
        or row.get("restore_id") != chain[-1]
        or state.activation_state(parent, row) != "authorized"
    ):
        error()
    config = folder / "recovery/webui.yaml"
    entries = seal.document(folder / "restore-seal.json")["entries"]
    with opened(config) as stream:
        digest = digest_file(stream)
    if not any(
        v["path"] == "recovery/webui.yaml" and v.get("sha256") == digest
        for v in entries
    ):
        error()
    # Validate before load_settings creates any implicit runtime directory.
    from ..project import load_text
    from ..runtime_config import load_runtime_config

    runtime = load_runtime_config(
        load_text(config.read_text()).get("runtime_config"), cwd=config.parent
    )
    if runtime and any(
        p.resolve() != p or not p.is_relative_to(folder)
        for p in (runtime.root, runtime.source)
    ):
        error()
    data = load_settings(SimpleNamespace(config=str(config)), cwd=config.parent)
    paths = [data.workspace, *data.definitions.values()]
    if data.runtime:
        paths.extend([data.runtime.root, data.runtime.source])
    if data.state != path or any(
        p.resolve() != p or not p.is_relative_to(folder) for p in paths
    ):
        error()
    return replace(
        base,
        state=path,
        workspace=data.workspace,
        definitions=data.definitions,
        runtime=data.runtime,
        source_config=config,
        lab_route_profile=None,
        environment_base=base,
    )


def idle(settings, store, actor=None, *, adopting=False):
    from ..runtime_config import load_runtime_config

    seal.private(store.path)
    marker = json.loads(
        read_private(store.state / "initialized.json", single_link=True)
    )
    roots = [store.state / "runtime-locks"]
    if settings.runtime:
        roots.append(settings.runtime.root)
    with reader(store) as db:
        meta = dict(db.execute("SELECT key,value FROM metadata"))
        if (
            marker
            != dict(
                database_id=meta["database_id"],
                schema_version=int(meta["schema_version"]),
            )
            or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()
            or not db.execute(
                "SELECT 1 FROM users WHERE enabled AND system_admin"
            ).fetchone()
        ):
            error()
        if actor and actor.user is not None:
            user = db.execute(
                "SELECT * FROM users WHERE id=?", (actor.user,)
            ).fetchone()
            if (
                not user
                or not user["system_admin"]
                or not store._available(user)
                or user["version"] != actor.version
            ):
                error("予約した管理者の権限が変わりました。")
        # Terminal jobs retain their claim and process identities as evidence.
        from .temporary_analysis import worker_stopped

        if db.execute(
            "SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested')"
        ).fetchone() or any(
            not worker_stopped(job)
            for job in db.execute(
                "SELECT DISTINCT worker FROM jobs WHERE worker IS NOT NULL"
            )
        ):
            error("未完了の Job があります。完了と停止を確認してください。")
        projects = dict(db.execute("SELECT scope_id,root FROM project_registry"))
        if adopting:
            validate_adoption(db, store.state.parent, projects)
        for directory in projects.values():
            runtime = load_runtime_config(cwd=Path(directory))
            if runtime:
                roots.append(runtime.root)
    if runtime_blocker(roots):
        error(
            "実行 lock または hold が残っています。実行・ロック管理を確認してください。"
        )
    return marker


def validate_adoption(db, folder, projects):
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if (
        db.execute("SELECT 1 FROM syslog_destinations WHERE enabled").fetchone()
        or db.execute("SELECT 1 FROM syslog_outbox").fetchone()
        or (
            "ai_settings" in tables
            and db.execute("SELECT 1 FROM ai_settings WHERE chat OR mcp").fetchone()
        )
        or (
            "clab_servers" in tables
            and db.execute(
                "SELECT 1 FROM clab_servers WHERE json_extract(config,'$.enabled')"
            ).fetchone()
        )
    ):
        error("隔離先の外部接続設定を無効にしてください。")
    ssh = folder / "web/ssh-bastion-profiles.yaml"
    if ssh.exists():
        from ..ssh_bastion import load

        value, _ = load(ssh)
        if any(
            v["enabled"]
            for group in ("ssh_profiles", "ssh_routes")
            for v in value[group].values()
        ):
            error("隔離先の SSH 設定を無効にしてください。")
    expected = seal.document(folder / "restore-management.json")["projects"]
    identities = dict(db.execute("SELECT scope_id,metadata_id FROM project_identities"))
    if len(projects) != len(expected):
        error()
    for row in expected:
        ident = row["metadata_id"]
        path = folder / "projects" / ident
        if (
            not state.SAFE_ID.fullmatch(ident)
            or path.resolve() != path
            or projects.get(row["scope_id"]) != str(path)
            or identities.get(row["scope_id"]) != ident
        ):
            error()
        import sqlite3
        from contextlib import closing
        from ..project import load_text

        project = path / ".alred/project.sqlite3"
        seal._integrity(project)
        with closing(
            sqlite3.connect(project.as_uri() + "?mode=ro", uri=True)
        ) as db_project:
            metadata = db_project.execute(
                "SELECT value FROM metadata WHERE key='project'"
            ).fetchone()
            status = db_project.execute(
                "SELECT pending FROM state WHERE id=1"
            ).fetchone()
            if not metadata or not status or status[0]:
                error()
            value = json.loads(metadata[0])
            if (
                value != load_text((path / "project.yaml").read_text())
                or value["id"] != ident
            ):
                error()


def destination(s, action, target):
    if action == "rollback" and s.previous == target:
        return s.chain[:-1]
    if action == "adopt" and target != "original" and state.SAFE_ID.fullmatch(target):
        return [*s.chain, target]
    error()


def validate(base, settings, store, s, action, target, actor=None):
    chain = destination(s, action, target)
    adopting = action == "adopt"
    if adopting and not any(
        c.id == target and c.status == "authorized" for c in candidates(store)
    ):
        error()
    if adopting:
        folder = location(base, chain).parent
        files = seal.inventory(folder, seal.aliases_for(folder), check=lambda: None)
        current = {entry["path"]: entry for entry in files}
        for entry in seal.document(folder / "restore-seal.json")["entries"]:
            # A trial login can migrate the DB. Fixed reports and launch material must stay intact.
            if (
                entry["path"].startswith(("restore-", "recovery/"))
                and current.get(entry["path"]) != entry
            ):
                error()
    data = selected(base, chain)
    require_restoration_ready(data.state)
    idle(settings, store, actor)
    marker = idle(data, Store(data.state), adopting=adopting)
    if adopting:
        # Match the original identity even when a trial upgraded initialized.json.
        schema = state.read(store, target)["summary"]["schema"]
        original = files
        if marker["schema_version"] != schema:
            if marker["schema_version"] != 13 or schema not in {9, 10, 11, 12}:
                error()
            raw = json.dumps(
                dict(schema_version=schema, database_id=marker["database_id"])
            ).encode()
            original = [
                dict(e, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
                if e["path"] == "web/initialized.json"
                else e
                for e in files
            ]
        seal.original_files(
            folder, seal.document(folder / "restore-manifest.json"), original
        )
        marker["files"] = files
    else:
        with opened(Store(data.state).path) as stream:
            marker["database_sha256"] = digest_file(stream)
    return chain, data, hashlib.sha256(seal.encoded(marker)).hexdigest()


def change(settings, store, action, target, revision, key, authorize):
    """Caller holds the running server's locks or their offline equivalents."""
    with checked(), state.exclusive(store), ExitStack() as locks:
        base, s = local(settings, store)
        if isolated(settings):
            error("元の環境から操作してください。")
        if revision != s.revision:
            error("予約状態が変わりました。再読み込みしてください。")
        if action == "cancel":
            if not s.pending or s.pending.target != target:
                error()
            digest = None
        else:
            if s.pending:
                error("すでに予約があります。")
            chain = destination(s, action, target)
            if action == "adopt":
                if len(chain) > 32:
                    error("世代数の上限です。")
                if not (location(base, chain) / "accounts.sqlite3").is_file():
                    error()
                lock(locks, location(base, chain))
            _, _, digest = validate(base, settings, store, s, action, target)
        token, user, version = authorize(
            dict(request=key, target=target, revision=revision)
        )
        pending = (
            None
            if digest is None
            else Reservation(
                action=action,
                target=target,
                digest=digest,
                request=key,
                user=user,
                version=version,
            )
        )
        save(base, s, pending=pending, outcome="pending" if pending else "cancelled")
        return token, listing(settings, store)


def lock(stack, path):
    if path.resolve() != path or not path.is_dir():
        error()
    stack.enter_context(StateLock(path / "server.lock"))


@dataclass
class Launch:
    settings: Settings
    prior: Selection | None = None
    chain: list | None = None
    committed: bool = False

    def commit(self):
        if self.prior:
            base = self.settings.environment_base or self.settings
            save(
                base,
                self.prior,
                chain=self.chain,
                outcome="adopted"
                if len(self.chain) > len(self.prior.chain)
                else "reverted",
            )
        self.committed = True


@contextmanager
def startup(base, *, offline=False):
    """Consume once before application. The old chain stays authoritative until ready."""
    with ExitStack() as locks:
        lock(locks, base.state)
        with checked():
            s = read(base)
            request = None if offline else s.pending
            if request:
                s = save(base, s, pending=None, outcome="interrupted")
            for i in range(len(s.chain)):
                lock(locks, location(base, s.chain[: i + 1]))
            settings = selected(base, s.chain)
            if s.chain:
                require_restoration_ready(settings.state)
                if not (settings.state / "accounts.sqlite3").is_file():
                    error()
            launch = Launch(settings)
            if request:
                store = Store(settings.state)
                if request.action == "adopt":
                    lock(locks, location(base, [*s.chain, request.target]))
                with state.exclusive(store):
                    chain, data, digest = validate(
                        base,
                        settings,
                        store,
                        s,
                        request.action,
                        request.target,
                        request,
                    )
                    if digest != request.digest:
                        error("予約後に対象が変更されました。前環境を維持します。")
                    for side in (store, Store(data.state)):
                        with side.transaction() as db:
                            db.execute("DELETE FROM sessions")
                            side.audit(
                                db,
                                None,
                                "backup.environment." + request.action,
                                "prepared",
                                request.request,
                            )
                    launch = Launch(data, s, chain)
        yield launch
