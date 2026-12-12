"""Scope-authorized changes use the same filesystem reservations as the CLI."""

import json

from .config import WebUIError
from .device_access import reference
from .iam import roles_for
from .role_policy import permits
from ..collection_catalog import encoded, sha
from ..runtime_config import load_runtime_config, address
from ..runtime_locks import LockRoot, LockError
from ..runtime_reservations import Reservations


def fail(message, status=409):
    raise WebUIError("WEBUI_CHANGE_RESERVATION", message, status)


class ChangeReservations:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def snapshot(self, db, actor, project, scope):
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        bindings = self.inventory.bindings(db, project)
        fabrics = [
            key
            for (kind, key), value in bindings.items()
            if kind == "fabric" and value == scope
        ]
        if len(fabrics) != 1 or not permits(
            db, project, roles_for(scopes, grants, scope), "configure"
        ):
            fail("変更予約には、変更を許可された単一 Fabric を選択してください。", 403)
        _, service = self.inventory.registered(db, project)
        state = service.inspect()
        self.inventory.require_identity(db, project, state)
        if not state["current"] or state["pending"]:
            fail("台帳の公開を完了してから予約してください。")
        rows = [r for r in state["rows"] if fabrics[0] in r["fabric_ids"]]
        if not rows:
            fail("予約する Fabric に機器がありません。")
        runtime = getattr(self.jobs, "runtime", None)
        if runtime:
            runtime = load_runtime_config(str(runtime.source))
            resources = runtime.resources(rows)
            root = runtime.root
            runtime_sha = runtime.sha256
        else:
            root = self.jobs.lock_path
            resources = sorted(
                "device:"
                + state["project"]["id"]
                + "-"
                + (
                    r["hostname"]
                    if len(r["hostname"]) <= 160
                    else sha(r["hostname"].encode())
                )
                for r in rows
            )
            runtime_sha = None
        for row in rows:
            address(row["ip"])
        from ..lab_access import reservation_context, runtime_config as lab_config
        lab=reservation_context(service,rows)
        if lab:
            expected=lab_config(lab,rows)
            if root!=expected.root or resources!=expected.resources(rows):
                fail('Lab binding と Web の共通 lock root／機器 resource が一致しません。runtime 設定を確認してください。')
        value = dict(
            project=project,
            scope=scope,
            inventory_revision=state["current"],
            resources=resources,
            root=str(root),
            runtime_sha256=runtime_sha,
        )
        return dict(
            value,
            confirmation=sha(encoded(value)),
            hostnames=[r["hostname"] for r in rows],
        )

    def preview(self, token, project, scope):
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            fixed = self.snapshot(db, actor, project, scope)
            reserved = Reservations(LockRoot(fixed["root"])).listing()
            conflicts = [
                dict(
                    id=i["id"],
                    active=i["active"],
                    busy=i["busy"],
                    expires_at=i["expires_at"],
                )
                for i in reserved
                if (i["active"] or i["busy"])
                and set(i["resources"]).intersection(fixed["resources"])
            ]
            self.store.audit(
                db, actor["user_id"], "change.reservation.preview", "success", project
            )
            key = "change-reservation:" + reference(db, actor, project)
            saved = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,)
            ).fetchone()
            saved = json.loads(saved[0]) if saved else None
            owned_items = (
                Reservations(LockRoot(saved["root"])).listing()
                if saved and saved["scope"] == scope
                else []
            )
            own = next((i for i in owned_items if i["id"] == saved["id"]), None)
            for conflict in conflicts:
                item = next(i for i in reserved if i["id"] == conflict["id"])
                owner = item["owner"]
                user = (
                    db.execute(
                        "SELECT username FROM users WHERE id=?",
                        (owner.removeprefix("web:"),),
                    ).fetchone()
                    if owner.startswith("web:")
                    else None
                )
                conflict["owner_name"] = user[0] if user else "別の実行者"
                conflict["same_user"] = owner == "web:" + actor["user_id"]
                conflict["work_active"] = item["work_active"]
                conflict["work_job_id"] = None
                conflict["work_change_id"] = None
                if conflict["same_user"] and item["work_active"]:
                    for entry in db.execute(
                        "SELECT key,value FROM metadata WHERE key LIKE 'overlay-work:%'"
                    ):
                        work = json.loads(entry["value"])
                        if work.get("id") != item["id"] or work.get("actor") != actor["user_id"] or work.get("scope") != scope:
                            continue
                        ident = entry["key"].removeprefix("overlay-work:")
                        job = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
                        if job and job["project"] == project and job["state"] == "succeeded" and self.jobs.readable(db, actor["user_id"], json.loads(job["payload"])):
                            conflict["work_job_id"] = ident
                            conflict["work_change_id"] = json.loads(job["result"]).get("overlay_plan", {}).get("change_id")
                        break
            # OS root, capabilities and unrelated reservations are not returned.
            return dict(
                scope=scope,
                confirmation=fixed["confirmation"],
                hostnames=fixed["hostnames"],
                count=len(fixed["hostnames"]),
                conflicts=conflicts,
                own=dict(
                    {k: v for k, v in own.items() if k not in {"resources", "owner"}},
                    lease_schema=own.get("lease_schema"),
                    mutation_at=own.get("mutation_at"),
                    confirmation=saved["confirmation"],
                    scope_changed=saved["confirmation"] != fixed["confirmation"],
                )
                if own
                else None,
            )

    def mutate(self, token, project, body, ip):
        created = []

        def authorize(db, token, action):
            return self.store._session(db, token)

        def operation(db, actor):
            key = "change-reservation:" + reference(db, actor, project)
            previous = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,)
            ).fetchone()
            previous = json.loads(previous[0]) if previous else None
            if body.action == "release":
                if not previous or previous["scope"] != body.scope_id:
                    fail("操作対象の予約がありません。")
                fixed = previous
            else:
                fixed = self.snapshot(db, actor, project, body.scope_id)
            if fixed["confirmation"] != body.confirmation:
                fail("台帳・接続先・予約範囲が変わりました。再確認してください。")
            root = Reservations(LockRoot(fixed["root"]))
            if body.action == "acquire":
                if previous:
                    previous_root = Reservations(LockRoot(previous["root"]))
                    for item in previous_root.listing():
                        if item["id"] == previous["id"] and (
                            item["active"] or item["busy"]
                        ):
                            fail(
                                "現在の変更予約を返却してから別の予約を取得してください。"
                            )
                self.store.audit(
                    db,
                    actor["user_id"],
                    "change.reservation.acquire.prepare",
                    "success",
                    json.dumps(dict(project=project, scope=body.scope_id)),
                )
                item = root.reserve(
                    fixed["resources"],
                    owner="web:" + actor["user_id"],
                    minutes=body.minutes,
                    mode=body.exclusion,
                )
                created.append((root, item))
                access = reference(db, actor, project)
                db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES (?,?)", (access, "write")
                )
                saved = dict(
                    id=item["id"],
                    capability=item["capability"],
                    root=fixed["root"],
                    scope=body.scope_id,
                    confirmation=fixed["confirmation"],
                )
                db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                    (key, json.dumps(saved)),
                )
            else:
                if (
                    not previous
                    or previous["scope"] != body.scope_id
                    or previous["confirmation"] != fixed["confirmation"]
                ):
                    fail("操作対象の予約がありません。")
                item = root.update(
                    previous["id"],
                    previous["capability"],
                    body.version,
                    action=body.action,
                    minutes=body.minutes,
                )
            public = {
                k: v
                for k, v in item.items()
                if k not in {"capability", "resources", "owner"}
            }
            return public, dict(
                project=project,
                scope=body.scope_id,
                reservation=item["id"],
                action=body.action,
            )

        try:
            return self.store._admin_mutation(
                token,
                body.current_password.get_secret_value(),
                body.reason,
                ip,
                "change.reservation." + body.action,
                operation,
                authorize=authorize,
            )
        except BaseException:
            # Nothing can dispatch until the DB transaction commits. Compensate a
            # newly acquired capability if DB/audit publication fails.
            for root, item in created:
                try:
                    root.update(
                        item["id"],
                        item["capability"],
                        item["version"],
                        action="release",
                    )
                except (LockError, OSError):
                    # Preserve the original error. The reservation expires and
                    # cannot release a running device lock or recovery hold.
                    pass
            raise
