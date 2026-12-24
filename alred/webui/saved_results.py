"""Project-shared saved Health results, independent of the execution owner."""

import json
from datetime import datetime

from .config import WebUIError
from .iam import ancestors, roles_for
from .jobs import missing, restored_data_available
from .role_policy import permits
from .store import iso
from ..report_export import safe_cell


class SavedResults:
    def __init__(self, jobs, project, scope=None, *, sensitive=False):
        self.jobs, self.store, self.iam = jobs, jobs.store, jobs.iam
        self.root, self.project, self.scope = jobs.root, project, scope or project
        self.sensitive = sensitive
        self.lock_path = jobs.lock_path

    def folder(self, ident, payload):
        return self.jobs.folder(ident, payload)

    def allowed(self, db, actor, row):
        payload = json.loads(row["payload"])
        if (
            row["project"] != self.project
            or payload.get("temporary")
            or payload.get("kind") not in {"health-snapshot", "managed-health"}
        ):
            return False
        scopes, grants = self.iam._graph(db, actor["user_id"])
        from .project_dci import guard_permitted
        if not guard_permitted(self.store, db, actor["user_id"], payload):
            return False
        if self.scope not in scopes or self.project not in ancestors(
            scopes, self.scope
        ):
            return False
        groups = payload.get("required_scopes", [])
        own_dci_context = (scopes[self.scope]["kind"] == "dci" and payload.get("scope_id") == self.scope
                           and self.scope in {s["id"] for s in self.store.scopes(actor["user_id"], db=db)})
        return bool(groups) and all(
            any(
                s in scopes
                and (self.scope in ancestors(scopes, s) or own_dci_context)
                and roles_for(scopes, grants, s)
                and (
                    not self.sensitive
                    or permits(
                        db, self.project, roles_for(scopes, grants, s), "secret_read"
                    )
                )
                for s in group
            )
            for group in groups
        )

    def access(self, db, token, ident=None):
        actor = self.jobs.access(db, token)
        if ident is None:
            return actor
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if row is None or not self.allowed(db, actor, row):
            missing()
        return actor, row

    def listing_payload(self, ident, payload):
        return payload

    def listing_metadata(self, payload, result):
        return {}

    def listing(
        self,
        token,
        before=None,
        *,
        query="",
        profile="",
        state="",
        input_source="",
        since="",
        until="",
    ):
        def timestamp(value):
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError("timezone required")
                return parsed.timestamp()
            except (ValueError, OverflowError, OSError) as exc:
                raise WebUIError(
                    "WEBUI_INPUT",
                    "日時は timezone 付きの ISO 8601 で指定してください。",
                    422,
                ) from exc

        start, end = timestamp(since), timestamp(until)
        if start is not None and end is not None and start >= end:
            raise WebUIError("WEBUI_INPUT", "開始日は終了日以前にしてください。", 422)
        with self.store.transaction() as db:
            actor = self.access(db, token)
            scopes, grants = self.iam._graph(db, actor["user_id"])
            if self.scope not in scopes or self.project not in ancestors(
                scopes, self.scope
            ):
                missing()
            # A parent scope can be selected when only its children are granted.
            if not any(
                self.scope in ancestors(scopes, s) and roles_for(scopes, grants, s)
                for s in scopes
            ):
                missing()
            boundary = (
                db.execute(
                    "SELECT COALESCE(json_extract(payload,'$.source_completed'),updated) AS updated FROM jobs WHERE project=? AND rowid=?",
                    (self.project, before),
                ).fetchone()
                if before
                else None
            )
            if before and boundary is None:
                missing()
            cutoff = boundary["updated"] if boundary else 1e100
            rows = db.execute(
                "SELECT rowid AS cursor,* FROM jobs WHERE project=? AND (COALESCE(json_extract(payload,'$.source_completed'),updated)<? OR (COALESCE(json_extract(payload,'$.source_completed'),updated)=? AND rowid<?)) ORDER BY COALESCE(json_extract(payload,'$.source_completed'),updated) DESC,rowid DESC LIMIT 200",
                (self.project, cutoff, cutoff, before or 2**63 - 1),
            ).fetchall()
            items = []
            for row in rows:
                if not self.allowed(db, actor, row):
                    continue
                payload = json.loads(row["payload"])
                started = payload.get("source_started", row["created"])
                if start is not None and started < start:
                    continue
                if end is not None and started >= end:
                    continue
                payload = self.listing_payload(row["id"], payload)
                result = json.loads(row["result"]) if row["result"] else {}
                if state and row["state"] != state:
                    continue
                if profile and profile not in payload.get("profiles", []):
                    continue
                if (
                    input_source
                    and payload.get("input_source", "upload") != input_source
                ):
                    continue
                if query and not any(
                    query.casefold() in str(device.get(key) or "").casefold()
                    for device in payload["rows"]
                    for key in ("hostname", "ip")
                ):
                    continue

                items.append(
                    dict(
                        id=row["id"],
                        state=row["state"],
                        completed_at=iso(
                            payload.get("source_completed", row["updated"])
                        ),
                        created_at=iso(started),
                        imported_at=iso(row["created"])
                        if payload.get("cli_import")
                        else None,
                        purpose=payload.get("purpose", "inspection"),
                        profiles=payload.get("profiles", []),
                        target_count=len(payload["rows"]),
                        hosts=[device["hostname"] for device in payload["rows"]],
                        input_source=payload.get("input_source", "upload"),
                        available=row["state"] == "succeeded"
                        and not result.get("purge")
                        and restored_data_available(payload),
                        assessment=result.get("assessment"),
                        **self.listing_metadata(payload, result),
                    )
                )
            self.store.audit(
                db, actor["user_id"], "collection.results.list", "success", self.project
            )
            return dict(
                items=items,
                next_before=rows[-1]["cursor"] if len(rows) == 200 else None,
            )

    def summary(self, token, ident):
        from .artifact_views import summary

        reply = summary(self, token, ident)
        with self.store.transaction() as db:
            actor, row = self.access(db, token, ident)
            raw = type(self)(
                self.jobs, self.project, self.scope, sensitive=True
            ).allowed(db, actor, row)
            payload = json.loads(row["payload"])
            scopes, grants = self.iam._graph(db, actor["user_id"])
            export = bool(raw) and all(
                any(
                    s in scopes
                    and permits(
                        db, self.project, roles_for(scopes, grants, s), "secret_export"
                    )
                    for s in group
                )
                for group in payload["required_scopes"]
            )
        # These fields may embed commands, raw evidence or arbitrary collector messages.
        reply.pop("cli", None)
        reply.pop("observation", None)
        reply.pop("archive_error", None)
        reply["saved_result"] = True
        reply["can_read_raw"] = bool(raw)
        reply["can_export_raw"] = export

        if not raw:
            reply["files"] = []
            reply["before"] = None
            self.restrict_views(reply.get("health_views"))
            for fabric in reply.get("fabric_results") or []:
                fabric.pop("error", None)
                self.restrict_views(fabric.get("health_views"))
                fabric["data"] = {}
            reply["data"] = {}
        return reply

    @staticmethod
    def restrict_views(views):
        if views:
            views["raw"] = []
            for name in ("checklist", "devices", "vni"):
                views[name].pop("markdown", None)
            if views.get("vni_diff"):
                views["vni_diff"].pop("markdown", None)
                views["vni_diff"].pop("json", None)

    def report_entry(self, token, ident, artifact):
        from .artifact_views import resolve
        from .offline_analysis import health_views

        resolved = resolve(self, token, ident, artifact)
        payload, _, manifest, _, _ = resolved
        views = [health_views(manifest, payload.get("purpose", "inspection"))]
        if payload.get("fabric_groups"):
            from .multi_fabric import views as batch_views

            views = [
                r.get("health_views") for r in batch_views(manifest, payload["purpose"])
            ]
        allowed = {
            f["id"]
            for view in views
            if view
            for name in ("checklist", "devices", "vni", "vni_diff")
            for key, f in (view.get(name) or {}).items()
            if (key == "csv" or key == "json" and name == "checklist") and f
        }
        if artifact not in allowed:
            missing()
        return resolved

    def table(self, token, ident, artifact, **filters):
        from .artifact_views import table_view

        from .check_exceptions import decorate
        payload, *_ = self.report_entry(token, ident, artifact)
        reply = table_view(self, token, ident, artifact, transform=safe_cell, **filters)
        return decorate(self, token, ident, payload, reply)

    def require_raw(self, token, ident):
        self.sensitive = True
        with self.store.transaction() as db:
            self.access(db, token, ident)
        return self


class ScopedResults(SavedResults):
    """Project a batch for browsing only. Never grant access to the parent ZIP."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visible = {}

    def allowed(self, db, actor, row):
        payload = json.loads(row["payload"])
        groups = payload.get("fabric_groups")
        if not groups or self.scope == self.project:
            return super().allowed(db, actor, row)
        scopes, grants = self.iam._graph(db, actor["user_id"])
        if self.scope not in scopes or scopes[self.scope]["kind"] not in {"infrastructure", "fabric"}:
            return super().allowed(db, actor, row)
        # A UI filter must never substitute for any of the original job grants.
        if not SavedResults(self.jobs, self.project, sensitive=self.sensitive).allowed(db, actor, row):
            return False
        bindings = dict(db.execute(
            "SELECT external_key,scope_id FROM inventory_scopes WHERE project_id=? AND kind='fabric'",
            (self.project,),
        ))
        fixed = {s for alternatives in payload["required_scopes"] for s in alternatives}
        selected = set()
        for group in groups:
            key = group["id"]
            scope = bindings.get(key)
            if scope not in fixed or scope not in scopes or self.scope not in ancestors(scopes, scope):
                continue
            roles = roles_for(scopes, grants, scope)
            if roles and (not self.sensitive or permits(db, self.project, roles, "secret_read")):
                selected.add(key)
        if not selected or self.visible.setdefault(row["id"], selected) != selected:
            return False
        return True

    def listing_payload(self, ident, payload):
        selected = self.visible.get(ident)
        if selected is None:
            return payload
        groups = [g for g in payload["fabric_groups"] if g["id"] in selected]
        return dict(payload, fabric_groups=groups, rows=[r for g in groups for r in g["rows"]], projected=True)

    def listing_metadata(self, payload, result):
        ids = [g["id"] for g in payload.get("fabric_groups") or []]
        if not ids:
            key = payload.get("shared_fabric_id")
            if not key:
                fabrics = {f for r in payload["rows"] for f in r.get("fabric_ids", [])}
                if len(fabrics) == 1:
                    key = next(iter(fabrics))
            ids = [key] if key else []
        return dict(fabric_ids=ids, check_fabric_states=bool(payload.get("projected") or result.get("fabric_failed")))

    def project_manifest(self, ident, manifest):
        selected = self.visible.get(ident)
        if selected is None:
            return manifest
        from .large_files import fail
        results = [r for r in manifest["fabric_results"] if r["id"] in selected]
        if len(results) != len(selected) or {r["id"] for r in results} != selected:
            fail()
        for r in results:
            if r["state"] == "succeeded" and not r["result_path"].startswith(f"fabrics/{r['id']}/operations/"):
                fail()
        prefixes = tuple(f"fabrics/{key}/operations/" for key in selected)
        return dict(manifest, fabric_results=results, files=[
            f for f in manifest["files"] if f["path"].startswith(prefixes)
        ])

    def summary(self, token, ident):
        reply = super().summary(token, ident)
        if ident in self.visible:
            reply.update(before=None, archive_available=False, archive_state=None,
                         archive_bytes=None, source_bytes=None, cli_message=None, scoped_batch=True)
        return reply
