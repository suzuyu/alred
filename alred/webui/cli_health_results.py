"""Authorized fixed-copy import of standalone CLI Health results."""

from datetime import datetime
import json
import os
from pathlib import Path
import secrets

from ..collection_catalog import encoded, sha
from ..project_collections import ProjectCollections
from ..health_result_source import inspect, fingerprint
from ..inventory_export import write_export
from .config import WebUIError, private_directory
from .audit_usage import require_capacity
from .iam import roles_for
from .role_policy import permits


def fail(message, status=409):
    raise WebUIError("WEBUI_CLI_RESULT", message, status)


class CLIResults:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def prepare(self, token, project, body):
        visible = self.inventory.read(token, project, body.scope_id)
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
            bindings = self.inventory.bindings(db, project)
            fabric = next(
                (
                    fid
                    for (kind, fid), sid in bindings.items()
                    if kind == "fabric" and sid == body.scope_id
                ),
                None,
            )
            if not fabric:
                fail("取込元の Fabric をヘッダーで一つ選択してください。", 422)
            if not permits(
                db, project, roles_for(scopes, grants, body.scope_id), "secret_read"
            ):
                fail(
                    "CLI 原本の取込には対象 Fabric の機密情報閲覧権限が必要です。", 403
                )
            _, registered = self.inventory.registered(db, project)
            service = ProjectCollections(registered.root)
            if (
                visible.get("identity_link")
                or service.state["current"] != visible["current"]
            ):
                fail("公開台帳が変更されています。再取得してください。")
            actor_id = actor["user_id"]
        source = inspect(service, fabric, body.change_id, body.phase)
        if not {r["hostname"] for r in source["rows"]} <= {
            r["hostname"] for r in visible["rows"]
        }:
            fail("取込対象に参照範囲外の機器があります。", 403)
        connection = source["context"]["spec"]["collection"]
        payload = dict(
            kind="health-snapshot",
            input_source="cli",
            project=project,
            scope_id=body.scope_id,
            owner=actor_id,
            state={"current": service.state["current"]},
            rows=source["rows"],
            profiles=source["profiles"],
            profile_hashes=source["profile_hashes"],
            purpose=source["purpose"],
            required_scopes=[[body.scope_id]],
            before_prefix="none",
            after_prefix="none",
            files=[],
            source_started=datetime.fromisoformat(source["started_at"]).timestamp(),
            source_completed=datetime.fromisoformat(source["completed_at"]).timestamp(),
            workers=connection["workers"],
            ssh_port=connection.get("ssh_port", 22),
            before_ref=None,
            cli_import=source,
            control_root=str(self.store.state),
        )
        confirmation = sha(
            encoded(
                dict(
                    actor=actor_id,
                    project=project,
                    scope=body.scope_id,
                    source=source["fingerprint"],
                )
            )
        )
        return payload, confirmation

    def preview(self, token, project, body):
        payload, confirmation = self.prepare(token, project, body)
        source = payload["cli_import"]
        size = sum(f["size"] for f in source["files"])
        require_capacity(self.store, additional_bytes=size * 2 + len(encoded(payload)) * 4 + 8 * 1024**2)
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            self.store.audit(
                db, actor["user_id"], "collection.cli.preview", "success", project
            )
        return dict(
            confirmation=confirmation,
            hosts=[r["hostname"] for r in source["rows"]],
            profiles=source["profiles"],
            purpose=source["purpose"],
            assessment=source["assessment"],
            source_bytes=size,
            source_path=source["operation"],
            completed_at=source["completed_at"],
            reusable_before=source["reusable_before"],
        )

    def submit(self, token, project, body):
        # Replays remain valid if the original CLI directory has since been archived.
        request_hash = sha(
            encoded(
                [project, body.scope_id, body.change_id, body.phase, body.confirmation]
            )
        )
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND request_key=?",
                (actor["user_id"], body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    fail("同じ受付キーで取込条件が変更されています。")
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
        payload, confirmation = self.prepare(token, project, body)
        if confirmation != body.confirmation:
            fail("CLI 結果・台帳が変更されています。再確認してください。")
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            if not self.jobs.permitted(db, actor["user_id"], payload):
                fail("取込権限が変更されています。", 403)
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND request_key=?",
                (actor["user_id"], body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    fail("同じ受付キーで取込条件が変更されています。")
                return self.jobs.public(old)
            if (
                db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[
                    0
                ]
                >= 100
                or db.execute(
                    "SELECT count(*) FROM jobs WHERE state='queued' AND actor=?",
                    (actor["user_id"],),
                ).fetchone()[0]
                >= 10
            ):
                fail("待機 job の上限です。", 429)
            size = sum(f["size"] for f in payload["cli_import"]["files"])
            require_capacity(self.store, additional_bytes=size * 2 + len(encoded(payload)) * 4 + 8 * 1024**2)
            ident, now = secrets.token_hex(16), self.store.clock()
            db.execute(
                "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (
                    ident,
                    actor["user_id"],
                    project,
                    body.request_key,
                    request_hash,
                    json.dumps(payload),
                    now,
                    now,
                ),
            )
            self.store.audit(
                db, actor["user_id"], "collection.cli.accept", "success", ident
            )
            return self.jobs.public(
                db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            )


def execute(folder, payload, check):
    source = payload["cli_import"]
    service = ProjectCollections(source["project_root"])
    fresh = inspect(service, source["fabric_id"], source["change_id"], source["phase"])
    if fresh != source:
        fail("受付後に CLI 結果・台帳が変更されました。再確認してください。")
    prefix = Path("operations") / source["relative_operation"]

    def prepare_directory(path):
        parent = folder
        for part in path.relative_to(folder).parts:
            parent = parent / part
            private_directory(parent)

    for item in source["files"]:
        check()
        target = folder / prefix / item["path"]
        prepare_directory(target.parent)
        with os.fdopen(
            os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as output:
            actual = fingerprint(
                Path(source["operation"]) / item["path"], check, output
            )
            output.flush()
            os.fsync(output.fileno())
        if actual != {k: item[k] for k in ("sha256", "size")}:
            fail("取込中に CLI 原本が変更されました。")
    for key, text in source["definitions"].items():
        prepare_directory(folder / prefix / "health/web-import-definitions")
        write_export(
            folder / prefix / "health/web-import-definitions" / (key + ".yaml"),
            text.encode(),
        )
    prepare_directory(folder / "operations/.index")
    from ..project import yml

    write_export(
        folder / "operations/.index" / (source["change_id"] + ".yaml"),
        yml(source["location"]).encode(),
    )
    write_export(folder / "cli-source.json", encoded(source))
    from .offline_analysis import publish

    result, data = publish(
        folder,
        payload,
        check,
        (prefix / source["result_relative"]).as_posix(),
        "",
        dict(
            assessment=source["assessment"],
            counts=source["counts"],
            origin="cli",
            phase="compare" if source["phase"] == "after" else "before",
            source_completed_at=source["completed_at"],
            reusable_before=source["reusable_before"],
        ),
    )
    return result, data
