"""Durable offline jobs. Authorization uses fixed required scopes, not a session in a worker."""

import base64
import hashlib
import json
import re
import secrets

from .config import WebUIError
from .iam import roles_for, ancestors
from .store import iso
from .audit_usage import require_capacity
from ..runtime_locks import LockRoot, LockError, fingerprint

ACTIVE = {"queued", "running", "cancel_requested"}
TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}


def restored_data_available(payload):
    restoration = payload.get("restoration")
    return not restoration or restoration.get("data_state") in {"available", "partial"}


def has_published_result(row):
    """Partial change evidence is readable only after its manifest was published."""
    if row["state"] == "succeeded":
        return True
    if row["state"] != "unknown" or not row["result"]:
        return False
    payload, result = json.loads(row["payload"]), json.loads(row["result"])
    return (
        (payload.get("kind") == "direct-change" and result.get("direct", {}).get("status") == "PARTIAL"
         or payload.get("kind") == "managed-change" and result.get("managed", {}).get("status") in {"APPLY_FAILED", "DEVICE_STATE_UNKNOWN", "SAVE_FAILED", "ROLLBACK_FAILED"})
        and isinstance(result.get("artifacts_sha256"), str)
    )


def missing():
    raise WebUIError("WEBUI_JOB_NOT_FOUND", "利用可能な job がありません。", 404)


class Jobs:
    def __init__(self, store, iam, lock_path=None):
        self.store, self.iam = store, iam
        from .device_collection import CredentialVault
        from .lab_inspection import InspectionCache
        self.lab_inspections = InspectionCache()
        self.credentials = CredentialVault()
        self.runtime = None
        self.lab_route_profile = None
        self.root = store.state / "jobs"
        self.lock_path = lock_path or store.state / "runtime-locks"

    def folder(self, ident, payload):
        from pathlib import Path
        if not restored_data_available(payload):
            raise WebUIError('WEBUI_RESTORE_DATA_UNAVAILABLE', 'この履歴の成果物はバックアップに含まれていないか、復元未対応です。元の履歴は保持しています。', 410)
        if payload.get("input_source") != "device":
            return self.root / ident
        root = Path(payload['storage_root'])
        if not root.is_absolute() or any(p.is_symlink() for p in [root, *root.parents]):
            raise WebUIError('WEBUI_JOB_RESULT', '収集結果の保存先が不正です。', 409)
        return root / ident

    def permitted(self, db, actor, payload, *, execution=True):
        if execution and payload.get('restoration'):
            return False  # Restored history is never an executable job.
        from .project_dci import guard_permitted
        from .role_policy import reference_only
        from ..project_capabilities import reference_job_allowed
        if payload.get("project") and reference_only(db, payload["project"]) and not reference_job_allowed(payload):
            return False
        if payload.get('web_origin'):
            from .virtual_lab import allowed
            if not allowed(self, db, actor, payload['project'], payload['web_origin']):
                return False
        if not guard_permitted(self.store, db, actor, payload):
            return False
        if execution and payload.get("allocation"):
            from ..allocation_vlan import web_permitted
            if not web_permitted(self, db, actor, payload):
                return False
        if execution and payload.get('kind') == 'topology-generate' and payload.get('plan',{}).get('package'):
            source = db.execute('SELECT * FROM jobs WHERE id=?',(payload['plan']['package']['import_job'],)).fetchone()
            if source is None or not has_published_result(source):
                return False
            original = json.loads(source['payload'])
            if (original.get('kind') != 'evidence-import' or original.get('project') != payload['project']
                    or not self.permitted(db,actor,original,execution=False)
                    or json.loads(source['result']).get('purge')):
                return False
        if payload.get('kind') == 'lab-transfer':
            from ..clab_servers import ServerError
            from ..ssh_bastion import BastionError
            from .lab_transfers import authorized_server
            try:
                authorized_server(self, db, payload)
            except (ServerError, WebUIError, BastionError, OSError):
                return False
        if payload.get('kind') in {'clab-server-setup','clab-server-probe','clab-image-register','clab-image-load-preview','clab-image-load','clab-image-load-observe','backup-create'}:
            account = db.execute('SELECT system_admin FROM users WHERE id=?', (actor,)).fetchone()
            if payload.get("onboard"):
                return bool(account and account["system_admin"] and actor==payload["owner"] and all(self.lab_scope_allowed(db,actor,dict(project=k)) for k in payload.get("project_scopes",[payload["project_scope"]])))
            if payload.get("kind")=="clab-server-setup" and payload["setup"]["stage"]=="smoke":
                return bool(account and account["system_admin"] and actor==payload["owner"] and self.lab_scope_allowed(db,actor,dict(project=payload["smoke_project"])))
            return bool(account and account['system_admin'])
        if payload.get('kind') in {'lab-project-plan', 'lab-endpoint-generation', 'lab-transfer'}:
            return self.lab_scope_allowed(db, actor, payload)
        if payload.get("kind") == "overlay-auto":
            return self.permitted(db, actor, {**payload, "kind": "managed-change", "mutation": True}, execution=execution) and self.permitted(db, actor, {**payload, "kind": "managed-health"}, execution=execution)
        if payload.get("kind") == "managed-health":
            from .role_policy import permits
            scopes, grants = self.iam._graph(db, actor)
            return all(
                any(all(permits(db, payload["project"], roles_for(scopes, grants, s), permission)
                        for permission in ("collect", "secret_read")) for s in group if s in scopes)
                for group in payload["required_scopes"] + payload.get("observation_scopes", [])
            )
        if payload.get("kind") == "overlay-plan":
            from .role_policy import permits
            scopes, grants = self.iam._graph(db, actor)
            return all(
                all(any(permits(db, payload["project"], roles_for(scopes, grants, s), permission)
                        for s in group if s in scopes) for group in groups)
                for groups, permission in (
                    (payload["required_scopes"], "plan"),
                    (payload["observation_scopes"], "secret_read"),
                )
            )
        if payload.get("kind") == "evidence-import":
            if payload.get("lab") and not self.lab_scope_allowed(db, actor, payload):
                return False
            from .role_policy import permits
            scopes, grants = self.iam._graph(db, actor)
            permission = 'evidence_import_sensitive' if payload['sensitive'] else 'evidence_import'
            return permits(db, payload['project'], roles_for(scopes,grants,payload['project']),permission)
        if payload.get("mutation"):
            if payload.get("dependency_hosts") and not self.permitted(db, actor, {**payload, "kind": "managed-health"}, execution=execution):
                return False
            from .role_policy import permits
            scopes, grants = self.iam._graph(db, actor)
            if (payload.get("kind") == "managed-change" or payload.get("location_source")) and not all(any(permits(db, payload["project"], roles_for(scopes, grants, s), "secret_read") for s in group if s in scopes) for group in payload["required_scopes"] + payload.get("observation_scopes", [])):
                return False
            return all(any(permits(db, payload["project"], roles_for(scopes, grants, s), "configure") for s in group if s in scopes) for group in payload["required_scopes"])
        if payload.get("temporary"):
            from .temporary_analysis import permitted
            return payload.get("owner") == actor and permitted(db, actor)
        scopes, grants = self.iam._graph(db, actor)
        if payload.get("kind") in {"topology-generate", "location-plan"}:
            from .role_policy import permits
            return all(all(any(permits(db, payload["project"], roles_for(scopes, grants, s), permission)
                               for s in group if s in scopes) for group in payload["required_scopes"])
                       for permission in ("plan", "secret_read"))
        if payload.get("kind") == "collection-export" and payload.get("plan", {}).get("config_content", "sanitized") == "verbatim":
            from .role_policy import permits_verbatim_export
            return all(permits_verbatim_export(db, payload["project"], scopes, grants, group)
                       for group in payload["required_scopes"])
        if payload.get("kind") == "evidence-create" and payload.get("evidence_options", {}).get("config_content") == "verbatim":
            from .role_policy import permits
            return all(any(permits(db, payload["project"], roles_for(scopes, grants, s), "secret_export")
                           for s in group if s in scopes) for group in payload["required_scopes"])
        if payload.get("kind") in {"route-diff", "health-snapshot", "saved-logging", "overlay-diagnostics", "support-create"}:
            from .role_policy import permits
            return all(any(permits(db, payload["project"], roles_for(scopes, grants, s), "secret_read")
                           for s in group if s in scopes) for group in payload["required_scopes"])
        return all(
            any(roles_for(scopes, grants, s) for s in group if s in scopes)
            for group in payload["required_scopes"]
        )

    def eligible(self, db, row):
        account = db.execute(
            "SELECT * FROM users WHERE id=?", (row["actor"],)
        ).fetchone()
        payload = json.loads(row["payload"])
        from .role_policy import reference_only
        from ..project_capabilities import reference_job_allowed
        if row["project"] and reference_only(db, row["project"]):
            if payload.get("project") != row["project"] or not reference_job_allowed(payload):
                return False
        if payload.get("kind")=="ai-turn":
            from .ai_turns import eligible
            return eligible(self,db,row)
        from .device_collection import execution_allowed
        parent=payload.get('auto_parent')
        if parent:
            owner=db.execute('SELECT * FROM jobs WHERE id=?',(parent,)).fetchone()
            if not owner or owner['actor']!=row['actor'] or owner['state']!='running' or not self.eligible(db,owner):
                return False
        return bool(
            execution_allowed(self, db, row["actor"], payload)
            and account
            and self.store._available(account)
            and self.permitted(db, row["actor"], payload)
        )

    def existing(self, token, project, key, confirmation, selected):
        """A lost acceptance response can be replayed after the inventory changes."""
        with self.store.transaction() as db:
            actor = self.access(db, token)
            row = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                (actor["user_id"], project, key),
            ).fetchone()
            if not row:
                return None
            if row["request_hash"] != fingerprint(
                {"confirmation": confirmation, "scope": selected, "format": "zip"}
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT", "同じ受付キーで入力が変更されています。", 409
                )
            if not self.permitted(db, actor["user_id"], json.loads(row["payload"])):
                missing()
            self.store.audit(
                db, actor["user_id"], "job.accept.replay", "success", row["id"]
            )
            return self.public(row)

    def enqueue(
        self,
        db,
        actor,
        project,
        selected,
        key,
        confirmation,
        state,
        rows,
        preview,
        bindings,
        scopes,
        grants,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーが不正です。", 422)
        request_hash = fingerprint(
            {"confirmation": confirmation, "scope": selected, "format": "zip"}
        )
        old = db.execute(
            "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
            (actor["user_id"], project, key),
        ).fetchone()
        if old:
            if old["request_hash"] != request_hash:
                raise WebUIError(
                    "WEBUI_CONFLICT", "同じ受付キーで入力が変更されています。", 409
                )
            return self.public(old)
        if not rows:
            raise WebUIError("WEBUI_JOB_INPUT", "取得対象の機器がありません。", 422)
        require_capacity(self.store, additional_bytes=2 * preview["size"] + 1024**2)
        if (
            db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]
            >= 100
            or db.execute(
                "SELECT count(*) FROM jobs WHERE actor=? AND state='queued'",
                (actor["user_id"],),
            ).fetchone()[0]
            >= 10
        ):
            raise WebUIError(
                "WEBUI_JOB_LIMIT", "待機 job の上限です。完了を待ってください。", 429
            )
        groups = []
        for row in rows:
            from .project_dci import ownership_candidates
            group = ownership_candidates(row, project, bindings)
            group = [s for s in group if s and roles_for(scopes, grants, s)]
            if roles_for(scopes, grants, project):
                group.append(project)
            groups.append(sorted(set(group)))
        payload = {
            "lock_root": str(LockRoot(self.lock_path).root),
            "state": {
                "project": {
                    "id": state["project"]["id"],
                    "environment": state["project"]["environment"],
                },
                "current": state["current"],
                "pending": None,
            },
            "rows": preview["manifest"]["devices"],
            "definitions_hash": preview["manifest"]["definitions_hash"],
            "expected_sha256": preview["sha256"],
            "required_scopes": [list(g) for g in sorted(set(tuple(g) for g in groups))],
        }
        from .project_dci import selection_guard
        payload.update(selection_guard(db, selected, project, bindings,
                                       {s["id"] for s in self.store.scopes(actor["user_id"], db=db)}))
        payload["scope_id"] = selected
        ident = secrets.token_hex(16)
        now = self.store.clock()
        db.execute(
            "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
            (
                ident,
                actor["user_id"],
                project,
                key,
                request_hash,
                json.dumps(payload, ensure_ascii=False),
                now,
                now,
            ),
        )
        self.store.audit(db, actor["user_id"], "job.accept", "success", ident)
        return self.public(
            db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        )

    def public(self, row):
        payload = json.loads(row["payload"])
        result = json.loads(row["result"]) if row["result"] else None
        if payload.get("smoke_id") and not (result or {}).get("test_id"):
            result = dict(result or {}, setup_stage="smoke", pattern=payload["setup"].get("pattern","linux"), test_id=payload["smoke_id"],
                          server_id=payload["server"]["id"], smoke_project=payload["smoke_project"],
                          phase="not_started" if row["error"] == "CLAB_SMOKE_NOT_STARTED" else row["state"])
        from .temporary_analysis import expired, worker_stopped
        temporary = bool(payload.get("temporary"))
        data_expired = temporary and expired(self.store, row)
        return {
            "overlay_withdrawn": False,
            "worker_stopped": worker_stopped(row) if payload.get("kind") == "lab-transfer" and row["state"] in {"succeeded", "failed", "cancelled", "unknown"} else None,
            "temporary": temporary,
            "expires_at": iso(row["expires_at"]),
            "data_expired": data_expired,
            "restored_data_state": payload.get('restoration', {}).get('data_state'),
            "restored_archive_available": payload.get('restoration', {}).get('archive_available'),
            "id": row["id"],
            "project_id": row["project"],
            "kind": payload.get("kind", "inventory-export"),
            "input_source": payload.get("input_source", "upload"),
            "purpose": payload.get("purpose", "inspection") if payload.get("kind") in {"health-snapshot", "managed-health"} and not data_expired else None,
            "state": row["state"],
            "revision": row["revision"],
            "created_at": iso(row["created"]),
            "updated_at": iso(row["updated"]),
            "target_count": 0 if data_expired else len(payload["rows"]),
            "inventory_revision": payload["state"]["current"],
            "result": None if data_expired else result,
            "error": row["error"],
        }

    def lab_scope_allowed(self, db, actor, payload):
        from .role_policy import permits
        scopes, grants = self.iam._graph(db, actor)
        if payload['project'] not in scopes:
            return False
        roles = roles_for(scopes, grants, payload['project'])
        return 'owner' in roles and all(permits(db, payload['project'], roles, permission)
                                       for permission in ('iam_manage', 'inventory_write', 'secret_read'))

    def readable(self, db, actor, payload):
        if payload.get("kind") == "ai-turn":
            return False  # AI turns use the session-bound result endpoint.
        if payload.get('kind') == 'lab-transfer':
            # Historical evidence remains readable after route/server revisions
            # change; execution still requires the exact accepted registration.
            from .virtual_lab import allowed
            return self.lab_scope_allowed(db, actor, payload) and allowed(self, db, actor, payload['project'], payload.get('web_origin'))
        if payload.get("kind") != "overlay-plan":
            return self.permitted(db, actor, payload, execution=False)
        from .role_policy import permits
        scopes, grants = self.iam._graph(db, actor)
        groups = payload["required_scopes"] + payload.get("observation_scopes", [])
        return bool(groups) and all(any(permits(db, payload["project"], roles_for(scopes, grants, s), "secret_read") for s in group if s in scopes) for group in groups)

    @staticmethod
    def actor_can_access(actor, row, shared_plan):
        return row["actor"] == actor["user_id"] or (
            row["project"] is not None and (actor["system_admin"] or shared_plan)
        )

    def access(self, db, token, ident=None, *, stopping=False, readonly=False):
        actor, failure = self.store._session(db, token, readonly=readonly)
        if failure:
            raise failure
        if ident is None:
            return actor
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row:
            missing()
        shared_plan = not stopping and json.loads(row["payload"]).get("kind") == "overlay-plan"
        if not self.actor_can_access(actor, row, shared_plan):
            missing()
        if not stopping and not self.readable(
            db, actor["user_id"], json.loads(row["payload"])
        ):
            missing()
        return actor, row

    def overlay_withdrawn(self, db, actor, ident):
        if db.execute("SELECT 1 FROM metadata WHERE key=?", ("overlay-withdrawn:" + ident,)).fetchone():
            return True
        # Filesystem cancellation may precede a failed reservation cleanup or a
        # rolled-back Web transaction. Read the shared Operation in that case.
        from .overlay_operations import OverlayOperations
        from .project_inventory import ProjectInventory
        from ..operation import OperationError, load_operation_metadata

        service = OverlayOperations(ProjectInventory(self.iam, self), self)
        try:
            _, _, _, workspace = service.resolve(db, actor, ident)
            return load_operation_metadata(workspace.operation_root)["spec"]["lifecycle"] == "cancelled"
        except (WebUIError, OperationError):
            return False  # Missing/archived plans retain their original Job state.

    def listing(self, token, project=None, before=None, temporary_only=False, kind=None, scope=None):
        with self.store.read_snapshot() as db:
            actor, failure = self.store._session(db, token, readonly=True)
            if failure:
                raise failure
            # Bounded scan; continuation never bypasses current actor/scope authorization.
            rows = db.execute(
                "SELECT rowid AS cursor,* FROM jobs WHERE rowid<? AND (? IS NULL OR project=?) AND (?=0 OR project IS NULL) AND (actor=? OR ? OR json_extract(payload,'$.kind')='overlay-plan') ORDER BY rowid DESC LIMIT 200",
                (
                    before or 2**63 - 1,
                    project,
                    project,
                    int(temporary_only),
                    actor["user_id"],
                    bool(actor["system_admin"]),
                ),
            ).fetchall()
            scopes, _ = self.iam._graph(db, actor["user_id"])
            def selected(db, actor, scopes, row):
                payload = json.loads(row["payload"])
                groups = payload.get("required_scopes", [])
                return (self.actor_can_access(actor, row, payload.get("kind") == "overlay-plan")
                    and (not kind or payload.get("kind") == kind)
                    and (not scope or payload.get("scope_id") == scope
                         or bool(groups) and all(any(scope in ancestors(scopes, s) for s in group) for group in groups))
                    and self.readable(db, actor["user_id"], payload))
            visible = [row for row in rows if selected(db, actor, scopes, row)]
        items = [self.public(row) for row in visible]
        for item in items:
            if item["kind"] == "overlay-plan":
                from .overlay_plan_status import current
                # Also release the reader between Operations on rollback-journal databases.
                with self.store.read_snapshot() as db:
                    item["overlay_withdrawn"] = self.overlay_withdrawn(db, actor, item["id"])
                    item["overlay_work_status"] = current(self, db, actor, item["id"], withdrawn=item["overlay_withdrawn"])
        # Projecting plan state can read many Operation files. Only the audit
        # record needs a writer. Recheck the session before returning any data.
        with self.store.transaction("job-list-audit") as db:
            actor = self.access(db, token)
            scopes, _ = self.iam._graph(db, actor["user_id"])
            for row, item in zip(visible, items):
                current_row = db.execute("SELECT actor,project,payload FROM jobs WHERE id=?", (row["id"],)).fetchone()
                if (not current_row or current_row["payload"] != row["payload"]
                        or not selected(db, actor, scopes, current_row)):
                    raise WebUIError("WEBUI_CONFLICT", "参照範囲が変わりました。一覧を再取得してください。", 409)
                child = item.get("overlay_work_status", {}).get("plan_job")
                if child and child != row["id"]:
                    child_row = db.execute("SELECT payload FROM jobs WHERE id=?", (child,)).fetchone()
                    if not child_row or not self.readable(db, actor["user_id"], json.loads(child_row[0])):
                        raise WebUIError("WEBUI_CONFLICT", "参照範囲が変わりました。一覧を再取得してください。", 409)
            self.store.audit(db, actor["user_id"], "job.list", "success")
            return {
                "items": items,
                "next_before": rows[-1]["cursor"] if len(rows) == 200 else None,
            }

    def _same_job(self, db, token, user_id, original, *, readonly):
        actor, row = self.access(db, token, original["id"], readonly=readonly)
        if actor["user_id"] != user_id or any(
            row[key] != original[key] for key in ("actor", "project", "created", "payload")
        ):
            raise WebUIError("WEBUI_CONFLICT", "対象が変わりました。実行状態を再取得してください。", 409)
        return actor, row

    def image_status(self, token, ident):
        from .collection_progress import read

        with self.store.read_snapshot() as db:
            actor, original = self.access(db, token, ident, readonly=True)
            if json.loads(original["payload"]).get("kind") != "clab-image-register":
                missing()
        if original["state"] in ACTIVE:
            progress = read(self.store, ident)
            with self.store.read_snapshot() as db:
                _, row = self._same_job(db, token, actor["user_id"], original, readonly=True)
                if row["state"] in ACTIVE:
                    return dict(self.public(row), image_progress=progress)
        # A completion during the file read needs the normal terminal audit.
        with self.store.transaction("job_detail_audit") as db:
            actor, row = self._same_job(db, token, actor["user_id"], original, readonly=False)
            return self._job_reply(db, actor, row, audit=True)

    def detail(self, token, ident, *, audit=True):
        with self.store.read_snapshot() as db:
            actor, original = self.access(db, token, ident, readonly=True)
            payload = json.loads(original["payload"])
            smoke = (payload.get("kind") == "clab-server-setup" and payload.get("smoke_id")
                     and payload["setup"]["action"] == "run")
            device = payload.get("input_source") == "device"
            if not audit and not (smoke or device):
                return self._job_reply(db, actor, original, audit=False)

        # Even a read snapshot can block a rollback-journal writer at commit.
        extra = {}
        if smoke and original["state"] == "running":
            from .clab_servers import trial_progress
            extra["smoke_phase"] = trial_progress(self.store, payload, extra)
        if device:
            from .collection_progress import read
            extra["progress"] = read(self.store, ident)

        with (self.store.transaction("job_detail_audit") if audit else self.store.read_snapshot()) as db:
            actor, row = self._same_job(db, token, actor["user_id"], original, readonly=not audit)
            reply = self._job_reply(db, actor, row, audit=audit)
            if row["state"] != "running":
                extra.pop("smoke_phase", None)
                extra.pop("smoke_guests", None)
            reply.update(extra)
            return reply

    def _job_reply(self, db, actor, row, *, audit):
        ident = row["id"]
        if audit:
            self.store.audit(db, actor["user_id"], "job.read", "success", ident)
        reply = self.public(row)
        if reply["kind"] == "overlay-plan":
            reply["overlay_withdrawn"] = self.overlay_withdrawn(db, actor, ident)
            from .overlay_plan_status import current
            reply["overlay_work_status"] = current(self, db, actor, ident)
        return reply

    def cancel(self, token, ident, reason):
        if not reason.strip():
            raise WebUIError("WEBUI_JOB_INPUT", "取消理由を入力してください。", 422)
        with self.store.transaction() as db:
            actor, row = self.access(db, token, ident, stopping=True)
            if row["state"] in {"queued", "running"}:
                self.transition(
                    db,
                    row,
                    "cancelled" if row["state"] == "queued" else "cancel_requested",
                    actor["user_id"],
                    reason,
                )
            # Return no target metadata after access revocation.
            return {
                "id": ident,
                "state": db.execute(
                    "SELECT state FROM jobs WHERE id=?", (ident,)
                ).fetchone()[0],
            }

    def transition(self, db, row, state, actor=None, error=None, result=None):
        db.execute(
            "UPDATE jobs SET state=?,revision=revision+1,updated=?,error=?,result=? WHERE id=?",
            (
                state,
                self.store.clock(),
                error,
                json.dumps(result) if result else None,
                row["id"],
            ),
        )
        if state in TERMINAL and json.loads(row["payload"]).get("kind") == "ai-turn":
            from .ai_usage import finish
            finish(db, row["id"], self.store.clock(), state, error=error)
            db.execute("UPDATE ai_usage SET state='unknown' WHERE turn=? AND state='reserved'", (row["id"],))
        if row["project"] is None and state in TERMINAL:
            from .temporary_analysis import RETENTION
            deadline = self.store.clock() + RETENTION
            db.execute("UPDATE jobs SET expires_at=COALESCE(expires_at,?) WHERE id=?", (deadline, row["id"]))
            payload = json.loads(row["payload"])
            db.execute("UPDATE temporary_inputs SET expires_at=MAX(expires_at,?) WHERE id=?", (deadline, payload.get("preview_id")))
        self.store.audit(
            db,
            actor or row["actor"],
            "job." + state,
            "success",
            json.dumps({"job": row["id"], "reason": error}),
        )

    def download(self, token, ident):
        with self.store.transaction() as db:
            actor, row = self.access(db, token, ident)
            from .temporary_analysis import require_data
            require_data(self.store, row)
            if not has_published_result(row):
                raise WebUIError(
                    "WEBUI_JOB_RESULT", "成果物は公開されていません。", 409
                )
            result = json.loads(row["result"])
            if result.get("archive_state") == "failed":
                raise WebUIError("WEBUI_ARCHIVE_UNAVAILABLE", "ZIP を作成できませんでした。解析結果と個別ファイルは利用できます。", 409)
            if result.get("purge"):
                raise WebUIError(
                    "WEBUI_JOB_RESULT_EXPIRED",
                    "成果物は整理保留または整理済みです。新しい job で再生成してください。",
                    410,
                )
            from .config import read_private

            payload_spec = json.loads(row["payload"])
            from .restored_paths import require_archive
            require_archive(payload_spec)
            from .offline_analysis import KINDS
            offline = payload_spec.get("kind") in KINDS
            if offline:
                from .offline_analysis import export_allowed
                export_allowed(self, db, actor, payload_spec)
            path = self.folder(ident, payload_spec) / ("result.zip" if payload_spec.get("kind") else "hosts.zip")
            if path.parent.is_symlink() or self.root.is_symlink():
                raise WebUIError("WEBUI_JOB_RESULT", "成果物の保存先が不正です。", 409)
            try:
                payload = read_private(path, maximum=32 * 1024**2)
            except OSError as exc:
                raise WebUIError(
                    "WEBUI_JOB_RESULT",
                    "成果物を読み取れません。保存先を確認してください。",
                    409,
                ) from exc
            if (
                len(payload) != result["size"]
                or hashlib.sha256(payload).hexdigest() != result["sha256"]
            ):
                raise WebUIError(
                    "WEBUI_JOB_RESULT",
                    "成果物の hash が一致しません。再生成してください。",
                    409,
                )
            self.store.audit(db, actor["user_id"], "job.download", "success", ident)
            return {**result, "content_base64": base64.b64encode(payload).decode()}

    def locks(self, token):
        with self.store.transaction() as db:
            actor, failure = self.store._administrator(db, token, "runtime.locks.read")
            if failure:
                raise failure
            result = LockRoot(self.lock_path).listing()
            # Owner tokens are never exposed by the Web diagnostic view.
            for item in result["items"]:
                if item["lock"]:
                    item["lock"]["document"].pop("owner_token", None)
            for reservation in result.get("reservations", []):
                owner = reservation.get("owner", "")
                account = db.execute("SELECT username FROM users WHERE id=?", (owner.removeprefix("web:"),)).fetchone() if owner.startswith("web:") else None
                reservation["owner_label"] = account[0] if account else owner
            self.store.audit(db, actor["user_id"], "runtime.locks.read", "success")
            return result

    def recover_lock(self, token, body, ip):
        if body.resource != body.confirm_resource:
            raise WebUIError('RUNTIME_LOCK_INPUT', '対象資源を再入力してください。', 422)
        items = [dict(resource=body.resource, confirmation=body.confirmation)]
        return self._recover_selection(token, body, ip, items, single=True)

    def recover_locks(self, token, body, ip):
        if body.confirm_count != len(body.items):
            raise WebUIError('RUNTIME_LOCK_INPUT', '選択した資源の件数を確認してください。', 422)
        return self._recover_selection(token, body, ip, [item.model_dump() for item in body.items])

    def _recover_selection(self, token, body, ip, items, *, single=False):
        action = 'runtime.lock.recovery' if single else 'runtime.locks.recovery'
        with self.store.transaction() as db:
            _, failure = self.store._administrator(db, token, action)
        if failure:
            raise failure
        resources = [item['resource'] for item in items]
        root = LockRoot(self.lock_path)

        def operation(db, actor):
            self.store.audit(db, actor['user_id'], 'runtime.lock.recovery.prepare', 'success', json.dumps(resources))
            result = root._recover_many_locked(items, body.reason, body.action == 'resolve', 'web:' + actor['user_id'])
            return (result[0] if single else {'items': result}), {'resources': resources, 'action': body.action}

        try:
            with root.recovery_transaction(resources):
                return self.store._admin_mutation(token, body.current_password, body.reason, ip, action, operation)
        except LockError as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        except OSError as exc:
            raise WebUIError('RUNTIME_LOCK_STORAGE', '復旧記録を保存できません。容量・権限を確認して再診断してください。', 503) from exc
