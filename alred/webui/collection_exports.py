"""Fixed authorized catalog exports using the common CLI exporter and job worker."""

import json
import math
import secrets
import shlex
from pathlib import Path

from ..collection_catalog import encoded, sha
from ..collection_export import prepare, create
from ..project_collections import ProjectCollections
from .config import WebUIError, read_private, atomic_private
from .audit_usage import require_capacity
from .iam import roles_for
from .preview_publication import previewed, receipt_key
from .reference_access import authorized


def failure(message, status=409):
    raise WebUIError("WEBUI_COLLECTION_EXPORT", message, status)


def read_confirmation(path):
    try:
        value = json.loads(read_private(path, maximum=4 * 1024**2))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise WebUIError(
            "WEBUI_COLLECTION_EXPORT",
            "取得確認の保存データが破損しています。管理者に確認してください。",
            409,
        ) from exc
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("actor"), str)
        or not isinstance(value.get("project"), str)
        or type(value.get("expires")) not in (int, float)
        or not isinstance(value.get("payload"), dict)
        or not {"revision", "scope"} <= value.keys()
    ):
        failure("取得確認の形式が不正です。管理者に確認してください。")
    payload = value["payload"]
    if (
        not math.isfinite(value["expires"])
        or payload.get("kind")
        not in {"location-plan", "topology-generate", "collection-export", "saved-logging", "overlay-diagnostics", "evidence-create", "support-create", "overlay-plan"}
        or payload.get("project") != value["project"]
        or not isinstance(payload.get("project_root"), str)
        or not isinstance(payload.get("plan"), dict)
        or not isinstance(payload.get("state"), dict)
        or not payload["state"].get("current")
        or not isinstance(payload.get("rows"), list)
        or type(payload.get("source_bytes")) is not int
        or payload["source_bytes"] < 0
        or not isinstance(payload.get("required_scopes"), list)
        or not payload["required_scopes"]
        or any(
            not isinstance(g, list) or not g or any(not isinstance(s, str) for s in g)
            for g in payload["required_scopes"]
        )
    ):
        failure("取得確認の対象情報が不正です。管理者に確認してください。")
    return value


class CollectionExports:
    kind = "collection-export"
    permission = None
    audit_prefix = "collection.export"

    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store
        self.root = self.store.state / (self.kind + "-previews")

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "prepare" in cls.__dict__:
            cls.prepare = previewed(cls.prepare)

    @property
    def workspace_root(self):
        return getattr(self, "_published_root", self.root)

    def plan(self, service, rows, body):
        return prepare(
            service,
            rows=rows,
            include=body.include,
            config_content=body.config_content,
            with_device_summary=body.with_device_summary,
            on_missing=body.on_missing,
        )

    def fixed_input(self, token, project, body):
        """Authorize inventory and resolve the fixed catalog plan without issuing a confirmation."""
        visible = self.inventory.read(token, project, body.scope_id)
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
            _, registered = self.inventory.registered(db, project)
            rows = visible["rows"]
            if body.hostnames is not None:
                selected = set(body.hostnames)
                if not selected or not selected <= {row["hostname"] for row in rows}:
                    failure("選択範囲で参照できる機器を指定してください。", 403)
                rows = [row for row in rows if row["hostname"] in selected]
            bindings = self.inventory.bindings(db, project)
            groups = []
            from .role_policy import permits
            from .project_dci import ownership_candidates, within_selection, selection_guard

            for row in rows:
                candidates = ownership_candidates(row, project, bindings)
                groups.append(
                    sorted(
                        {
                            s
                            for s in candidates
                            if s in scopes
                            and roles_for(scopes, grants, s)
                            and (
                                self.permission is None
                                or permits(
                                    db,
                                    project,
                                    roles_for(scopes, grants, s),
                                    self.permission,
                                )
                            )
                            and (
                                within_selection(body.scope_id, s, scopes, bindings)
                            )
                        }
                    )
                )
            if not groups or any(not group for group in groups):
                failure("取得対象の参照権限がありません。", 403)
            maintenance_notice = ""
            if self.kind == "overlay-plan":
                from .inspection_maintenance import require_overlay

                maintenance_notice = require_overlay(
                    self.inventory, db,
                    dict(project=project, rows=rows, route_only=getattr(body, "route_only", False)),
                )
            if self.kind == "collection-export" and body.config_content == "verbatim":
                if not body.acknowledge_sensitive_config:
                    failure("原文 Config に秘密値が含まれることを確認してください。", 422)
                from .role_policy import permits_verbatim_export
                if not all(permits_verbatim_export(db, project, scopes, grants, group) for group in groups):
                    failure("対象全機器の原文閲覧・取得権限が必要です。", 403)
            guard = selection_guard(db, body.scope_id, project, bindings,
                                    {s["id"] for s in self.store.scopes(actor["user_id"], db=db)})
        service = ProjectCollections(registered.root)
        if service.state["current"] != visible["current"]:
            failure("公開台帳が変更されています。再取得してください。")
        plan = self.plan(service, rows, body)
        size = self.source_size(service, plan)
        require_capacity(self.store, additional_bytes=2 * size + 1024**2)
        payload = dict(
            kind=self.kind,
            project=project,
            project_root=str(registered.root),
            state=dict(current=service.state["current"]),
            rows=rows,
            plan=plan,
            required_scopes=groups,
            source_bytes=size,
        )
        if self.kind == "overlay-plan":
            from .inspection_maintenance import target_ids
            payload["maintenance_target_ids"] = target_ids(service.state, [r["hostname"] for r in rows])
        payload.update(guard)
        fixed = dict(
            actor=actor["user_id"],
            scope=body.scope_id,
            project=project,
            revision=scopes[project]["revision"],
            expires=self.store.clock() + 1200,
            payload=payload,
        )
        return fixed, maintenance_notice

    @previewed
    def prepare(self, token, project, body):
        fixed, maintenance_notice = self.fixed_input(token, project, body)
        payload = fixed["payload"]
        plan, rows, size = payload["plan"], payload["rows"], payload["source_bytes"]
        ident = self._preview_claim
        raw = encoded(fixed)
        if len(raw) > 4 * 1024**2:
            failure("確認データの上限を超えています。対象を分割してください。", 413)
        atomic_private(self.root / (ident + ".json"), raw)
        atomic_private(self.root / (ident + ".plan"), encoded(plan))
        return dict(
            confirmation=ident,
            **({"maintenance_notice": maintenance_notice} if maintenance_notice else {}),
            count=len(rows),
            included=len(plan["rows"]),
            excluded=plan["excluded"],
            source_bytes=size,
            entries=plan["snapshot"]["entries"],
            expires_at=fixed["expires"],
            cli="cd "
            + shlex.quote(payload["project_root"])
            + "\n"
            + shlex.join(
                [
                    "alred",
                    "collection-export",
                    "create",
                    "--project-dir",
                    ".",
                    "--source-snapshot",
                    str(self.root / (ident + ".plan")),
                    "--output",
                    "collections-export.zip",
                ]
            ),
        )

    def source_size(self, service, plan):
        return sum(
            service.catalog.load(entry["record_id"])["object"]["size"]
            for entry in plan["snapshot"]["entries"] if entry["record_id"]
        )

    def enqueue(self, token, project, body):
        with authorized(self.jobs, token) as auth:
            return self._enqueue_fixed(token, project, body, auth)

    def _enqueue_fixed(self, token, project, body, auth):
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            request_hash = sha(
                encoded(
                    dict(
                        kind=self.kind,
                        confirmation=body.confirmation,
                        scope=body.scope_id,
                    )
                )
            )
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                (actor["user_id"], project, body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    failure("同じ受付キーで入力が変更されています。")
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
        path = self.root / (body.confirmation + ".json")
        if not path.exists():
            failure("取得確認がありません。再確認してください。", 410)
        fixed = read_confirmation(path)
        if (
            fixed["payload"]["kind"] != self.kind
            or fixed["actor"] != actor["user_id"]
            or fixed["project"] != project
            or fixed["scope"] != body.scope_id
        ):
            failure("取得確認の利用者・範囲が一致しません。", 403)
        if fixed["expires"] <= self.store.clock():
            failure("取得確認が期限切れです。再確認してください。", 410)
        payload = fixed["payload"]
        from .preview_publication import verified_receipt
        receipt = verified_receipt(self, fixed, body.confirmation)
        if (self.kind == "evidence-create" and payload["evidence_options"]["profile"] == "digital-twin"
                and any(e["kind"] == "config" and not e["record_id"]
                        for e in payload["plan"]["snapshot"]["entries"])):
            failure("Config が不足しています。対象を確認してください。")
        from .auto_dispatch import bind
        bind(payload)
        with self.store.transaction("enqueue") as db:
            auth.check(db)
            _, registered = self.inventory.registered(db, project)
        state = registered.inspect()
        auth.project_state(registered, state)
        require_capacity(self.store, additional_bytes=payload["source_bytes"] * 2 + 1024**2)
        serialized = json.dumps(payload, ensure_ascii=False)
        auth.verify_projects()
        with self.store.transaction("enqueue") as db:
            auth.check(db)
            # Another request can win while this request verifies files.
            old = db.execute("SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                             (actor["user_id"], project, body.request_key)).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    failure("同じ受付キーで入力が変更されています。")
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
            row = db.execute("SELECT value FROM metadata WHERE key=?", (receipt_key(self.kind, body.confirmation),)).fetchone()
            if not row or row[0] != receipt or fixed["expires"] <= self.store.clock():
                failure("取得確認が変更または期限切れです。再確認してください。", 410)
            if self.kind == "overlay-plan":
                from .inspection_maintenance import require_overlay
                require_overlay(self.inventory, db, payload)
            scopes, _ = self.jobs.iam._graph(db, actor["user_id"])
            if (
                project not in scopes
                or scopes[project]["revision"] != fixed["revision"]
                or not self.jobs.permitted(db, actor["user_id"], payload)
            ):
                failure("権限が変更されています。再確認してください。", 403)
            _, registered = self.inventory.registered(db, project)
            self.inventory.require_identity(db, project, state)
            if (
                state["current"] != payload["state"]["current"]
                or str(registered.root) != payload["project_root"]
            ):
                failure("公開台帳が変更されています。再確認してください。")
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
                failure("待機 job の上限です。", 429)
            ident, now = secrets.token_hex(16), self.store.clock()
            db.execute(
                "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (
                    ident,
                    actor["user_id"],
                    project,
                    body.request_key,
                    request_hash,
                    serialized,
                    now,
                    now,
                ),
            )
            self.store.audit(
                db, actor["user_id"], self.audit_prefix + ".accept", "success", ident
            )
            return self.jobs.public(
                db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            )


def execute(folder, payload, check):
    service = ProjectCollections(payload["project_root"])
    if service.state["current"] != payload["state"]["current"]:
        failure("公開台帳が変更されています。新しい取得確認を作成してください。")
    atomic_private(Path(folder) / "export-source.json", encoded(payload["plan"]))
    result = create(service, payload["plan"], Path(folder) / "result.zip", check=check)
    return dict(
        filename="collections-export.zip",
        sha256=result["sha256"],
        size=(Path(folder) / "result.zip").stat().st_size,
        source_bytes=result["source_bytes"],
        incomplete=result["incomplete"],
        excluded=payload["plan"]["excluded"],
    ), None
