"""Owner/admin-only, offline retirement of lab plans with a checked undo."""

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from ipaddress import IPv4Address
import json
import secrets
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .. import (
    clab_sharing,
    lab_archive as archive,
    lab_management as networks,
    lab_policy,
    lab_runtime_bindings,
)
from ..clab_servers import ServerError
from ..lab_project_inventory import verify_fixed_plan
from ..project import ProjectError, digest, encoded
from ..project_readback import readback
from .config import WebUIError
from .lab_management import check_pending
from .lab_projects import fail
from .virtual_lab import generation_origin

Action = Literal["delete", "reset", "restore"]


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1, max_length=500)
    current_password: str = Field(min_length=1, max_length=1024, repr=False)


class Confirm(Resume):
    action: Action
    lab: str = Field(max_length=64)
    revision: int = Field(ge=1)
    confirmation: str = Field(pattern="^[0-9a-f]{64}$")
    confirmed: Literal[True]
    release_confirmed: bool = False


@contextmanager
def checked():
    try:
        yield
    except (ServerError, ProjectError) as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc


def _guard(service, db, project, backend, identity):
    if db.execute(
        """SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested','unknown')
        AND (project=? OR json_extract(payload,'$.project_metadata_id')=?
             OR project IN (SELECT scope_id FROM inventory_scopes WHERE project_id=?)) LIMIT 1""",
        (project, identity, project),
    ).fetchone():
        fail("処理中または状態不明のジョブがあります。実行履歴を確認してください。")
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if (
        lab_runtime_bindings.active(backend)
        or any(
            v.get("project_id") == identity or v.get("scope") == project
            for group in clab_sharing.records(service.store.path).values()
            for v in group
        )
        or (
            "lab_network_runs" in tables
            and db.execute(
                "SELECT 1 FROM lab_network_runs WHERE project=?", (identity,)
            ).fetchone()
        )
    ):
        fail("稼働記録が残っています。実行先でラボを撤去し、状態を確認してください。")
    return (
        [
            dict(r)
            for r in db.execute(
                "SELECT lab,server,ip,hostname,network,domain FROM lab_addresses WHERE project=? ORDER BY lab,server,ip",
                (identity,),
            )
        ]
        if "lab_addresses" in tables
        else []
    )


def _network_check(db, profile, project, now, check):
    server = profile["server"]
    view, info = networks.observation(db, server)
    registered = view["server"]
    networks.require(
        set(registered["allowed_projects"]) & {"*", project},
        "この Project の実行サーバー利用許可を確認してください。",
    )
    check_pending(db, server)
    check["refresh"] = True
    networks.require(
        view["environment_confirmed"]
        and registered["revision"] == profile["server_revision"]
        and info.get("status") == "ready",
        "管理網の診断結果を確認できません。",
    )
    probe = view["latest"]
    at = networks.recent_probe(db, probe, now)
    networks.require(at, "10 分以内の診断結果が必要です。")
    check.update(at=at, probe=probe["id"], revision=registered["revision"])
    network = networks.release_network(db, profile, info)
    networks.require(
        isinstance(network.get("used"), list) and isinstance(info.get("hosts"), list),
        "サーバーまたは Docker の使用中 IP を取得できません。状態を再取得してください。",
    )
    try:
        observed = {str(IPv4Address(ip)) for ip in network["used"] + info["hosts"]}
    except ValueError as exc:
        raise ServerError("診断した IP を確認できません。") from exc
    networks.require(
        networks.addresses_clear(profile, [], info),
        "管理網の動的範囲と実行先の IP が重複しています。",
    )
    check.update(
        profile_revision=profile["revision"],
        docker_id=network["docker_id"],
        registered_id=profile["docker_id"],
    )
    return observed, set(networks.addresses(profile))


def _review_addresses(db, rows, project, now):
    """Check each shared segment once. Never return peer addresses or leases."""
    if not rows:
        return []
    domains = {r["domain"] for r in rows}
    used = defaultdict(set)
    pools = {}
    checks = []
    unknown = set()
    for profile in networks.profiles(db):
        domain = profile["domain"]
        if domain not in domains:
            continue
        key = (domain, profile["server"], profile["network"])
        check = dict(domain=domain, server=key[1], network=key[2], refresh=False)
        checks.append(check)
        try:
            observed, pools[key] = _network_check(db, profile, project, now, check)
            used[domain].update(observed)
        except ServerError as exc:
            unknown.add(domain)
            check["reason"] = str(exc)
    locations = defaultdict(set)
    for r in rows:
        locations[r["lab"]].add((r["domain"], r["server"], r["network"]))
    for r in rows:
        domain = r["domain"]
        key = domain, r["server"], r["network"]
        if r["ip"] in used[domain]:
            r["observed"] = "used"
        elif (
            domain in unknown
            or r["ip"] not in pools.get(key, ())
            or len(locations[r["lab"]]) != 1
            or not r["hostname"]
        ):
            r["observed"] = "unknown"
        else:
            r["observed"] = "absent"
    return checks


def _release(db, view, identity, actor):
    by_lab = defaultdict(dict)
    revisions = {v["server"]: v["revision"] for v in view["checks"]}
    for r in view["reservations"]:
        by_lab[r["server"], r["lab"]][r["hostname"]] = r["ip"]
    for (server, lab), assignments in by_lab.items():
        data = dict(project=identity, lab=lab, assignments=assignments, confirmed=True)
        networks.release(db, server, data, revisions[server], actor)


def _inspect(service, db, token, project, action, lab, stack, *, write=False):
    actor, scope, backend = service._project_access(
        db, token, project, readonly=not write
    )
    conn = stack.enter_context(backend.locked(readonly=not write))
    state = backend._inspect(conn)
    service._require_project(db, project, state)
    if state["drift"]:
        fail("公開中の台帳に差異があります。機器台帳を確認してください。")
    lab_policy.allow_update(conn)
    identity = state["project"]["id"]
    leases = _guard(service, db, project, backend, identity)
    rows = archive.plans(backend, conn, state)
    extra = archive.extra(conn)
    latest = archive.latest(conn)
    if (action == "delete") != bool(lab):
        fail("削除対象の Lab ID を確認してください。", 422)

    def belongs(row):
        return not lab or json.loads(row[1])["lab"]["lab_id"] == lab

    if action == "restore":
        if not latest:
            fail("復元できる退避がありません。")
        snapshot = archive.load(conn, latest)
        if snapshot["remaining"] != digest(encoded([rows, extra, state["current"]])):
            fail(
                "退避後に計画や下書きが変わりました。上書きせず、現在の状態を確認してください。"
            )
    else:
        selected = [r for r in rows if belongs(r)]
        if lab and not selected:
            fail("指定したラボの計画がありません。一覧を更新してください。")
        ids = {r[0] for r in selected}
        remaining = [r for r in rows if r[0] not in ids]
        if any(json.loads(r[1])["base"] in ids for r in remaining) or any(
            json.loads(r[1])["base"] and json.loads(r[1])["base"] not in ids
            for r in selected
        ):
            fail(
                "他のラボと基準台帳を共有しています。Project 全体の初期化を検討してください。"
            )
        current = state["current"] if state["current"] in ids else None
        saved = {k: v for k, v in extra.items() if not lab or k == "lab.claims." + lab}
        if not selected and not saved and latest:
            fail(
                "公開台帳と構成はすでに空です。直前の退避を復元するか、新しいラボを作成してください。"
            )
        snapshot = dict(
            project=identity,
            plans=selected,
            extra=saved,
            current=current,
            policy=state["lab_policy"],
            remaining=digest(
                encoded(
                    [
                        remaining,
                        {k: v for k, v in extra.items() if k not in saved},
                        None if current else state["current"],
                    ]
                )
            ),
        )
    files = archive.files(backend, state["project"], snapshot)
    if action == "restore" and any(backend.path(k).exists() for k in files):
        fail("復元先にファイルがあります。上書きせず、台帳を確認してください。")
    labs = set()
    with readback(backend, conn):
        for ident, doc, h in snapshot["plans"]:
            plan = json.loads(doc)
            if (
                digest(doc) != h
                or ident != plan["id"]
                or plan["project_id"] != identity
            ):
                fail("退避した計画を照合できません。")
            entry = plan["lab"]
            labs.add(entry["lab_id"])
            generation_origin(
                service,
                db,
                actor,
                project,
                backend,
                entry["lab_id"],
                entry["generation_id"],
            )
            if action == "restore":
                verify_fixed_plan(backend, conn, entry)
    result = dict(
        action=action,
        lab=lab,
        project=project,
        name=scope["name"],
        revision=scope["revision"],
        labs=sorted(labs),
        count=len(snapshot["plans"]),
        published=bool(snapshot["current"]),
        drafts=sum(k.startswith("lab.composition.") for k in snapshot["extra"]),
        reservations=[v for v in leases if not lab or v["lab"] == lab],
    )
    reserved = result["reservations"]
    result["checks"] = _review_addresses(db, reserved, project, service.store.clock())
    result["can_release"] = (
        bool(reserved)
        and action != "restore"
        and all(r["observed"] == "absent" for r in reserved)
    )
    result["confirmation"] = digest(
        encoded([actor["user_id"], result, latest, snapshot, state["lab_policy"]])
    )
    return result, snapshot, backend, conn, state


def preview(service, token, project, action, lab):
    with (
        checked(),
        service.store.administrator_snapshot(token, "lab.reset.preview") as (db, _),
        ExitStack() as stack,
    ):
        result = _inspect(service, db, token, project, action, lab, stack)[0]
        # Keep the identity checks bound to the confirmation, not in the UI.
        result["checks"] = [
            {
                k: v
                for k, v in item.items()
                if k in ("server", "network", "at", "reason", "refresh")
            }
            for item in result["checks"]
        ]
        return result


def apply(service, token, project, body, ip):
    with ExitStack() as stack:
        pending = []

        def operation(db, actor):
            with checked():
                view, snapshot, backend, conn, state = _inspect(
                    service,
                    db,
                    token,
                    project,
                    body.action,
                    body.lab,
                    stack,
                    write=True,
                )
                if (
                    body.revision != view["revision"]
                    or body.confirmation != view["confirmation"]
                ):
                    fail("確認後に対象が変更されました。もう一度確認してください。")
                if view["reservations"] and not view["can_release"]:
                    fail("使用中または未確認の予約、復元時の予約は解放できません。")
                if body.release_confirmed != view["can_release"]:
                    fail("管理 IP の解放対象を再確認してください。")
                if body.action != "restore":
                    snapshot["nonce"] = secrets.token_hex(16)
                backend.capacity(len(encoded(snapshot).encode()) * 4)
                db.execute(
                    "ATTACH DATABASE ? AS labdb",
                    (str(backend.path(".alred/project.sqlite3")),),
                )
                for schema in ("main", "labdb"):
                    if (
                        db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0]
                        not in ("delete", "truncate", "persist")
                        or db.execute(f"PRAGMA {schema}.synchronous").fetchone()[0] < 2
                    ):
                        fail("台帳と管理 DB の一括保存条件を満たしていません。")
                if view["can_release"]:
                    _release(db, view, state["project"]["id"], actor["user_id"])
                ident = archive.change(
                    db, body.action, snapshot, actor["user_id"], state["lab_policy"]
                )
                db.execute(
                    "UPDATE main.scopes SET revision=revision+1 WHERE id=?", (project,)
                )
                if body.action == "reset":
                    db.execute(
                        "INSERT OR REPLACE INTO main.metadata(key,value) VALUES(?,?)",
                        ("lab-draft-reset:" + project, str(body.revision)),
                    )
                if snapshot["current"]:
                    pending.append((backend, conn, ident + "/" + body.action))
                detail = dict(
                    project=project,
                    archive=ident,
                    count=view["count"],
                    lab=body.lab,
                    released=len(view["reservations"]),
                )
                return detail, detail

        result = service.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "lab." + body.action,
            operation,
        )
        return _complete(result, pending)


def _complete(result, pending):
    # The session and the reset are committed. Deliver the rotated session even
    # when projection failed so that the admin can recover without resubmission.
    for backend, conn, marker in pending:
        try:
            archive.finish(backend, conn, marker)
        except (ProjectError, OSError, sqlite3.Error):
            result[1]["pending"] = True
    return result


def resume(service, token, project, body, ip):
    with ExitStack() as stack:
        pending = []

        def operation(db, actor):
            with checked():
                _, _, backend = service._project_access(db, token, project)
                conn = stack.enter_context(backend.locked(archive_recovery=True))
                meta = backend.meta(conn)
                service.inventory.require_identity(db, project, dict(project=meta))
                marker = conn.execute(
                    "SELECT value FROM metadata WHERE key=?", (archive.PENDING,)
                ).fetchone()
                if not marker or meta.get("backend") != "containerlab":
                    fail("この Project に中断した整理はありません。")
                _guard(service, db, project, backend, meta["id"])
                pending.append((backend, conn, marker[0]))
                return dict(project=project), dict(project=project)

        result = service.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "lab.archive.resume",
            operation,
        )
        return _complete(result, pending)
