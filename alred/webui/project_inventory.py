"""Authenticated adapter for the CLI-shared offline Project service."""

from pathlib import Path
import base64
import secrets
import shlex

from alred.project import Project, ProjectError, digest, encoded
from alred.device_identity import identity_issues
from alred.constants import DEVICE_MAP
from .config import WebUIError
from .iam import ancestors, roles_for


class ProjectInventory:
    def __init__(self, iam, jobs=None):
        self.iam, self.store = iam, iam.store
        self.jobs = jobs

    def registered(self, db, ident):
        row = db.execute(
            "SELECT p.*,s.name FROM project_registry p JOIN scopes s ON s.id=p.scope_id WHERE p.scope_id=?",
            (ident,),
        ).fetchone()
        if not row:
            raise WebUIError(
                "WEBUI_SCOPE_NOT_FOUND", "利用可能な Project がありません。", 404
            )
        # Revalidate registry roots on every access; no stale symlink adoption.
        try:
            relative = Path(row["root"]).relative_to(self.iam.workspace)
        except ValueError:
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "登録先が現在の workspace 配下にありません。起動時の workspace を確認してください。",
                422,
            )
        root = self.iam._root(str(relative))
        return dict(row), Project(root)

    def expected_identity(self, db, ident):
        row = db.execute(
            "SELECT metadata_id FROM project_identities WHERE scope_id=?", (ident,)
        ).fetchone()
        return row[0] if row else ident

    def require_identity(self, db, ident, state):
        if state["project"]["id"] != self.expected_identity(db, ident):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "登録先と Project metadata の ID が一致しません。Project オーナーが機器台帳で関連付けの状態を確認してください。",
                409,
            )

    def identity_candidate(self, db, ident, registry, state):
        meta = state["project"]
        if db.execute(
            "SELECT 1 FROM project_identities WHERE scope_id=?", (ident,)
        ).fetchone() or self.bindings(db, ident):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "利用済み Project の ID が変更されています。関連付けの上書きはできません。元の Project データを確認してください。",
                409,
            )
        if state["pending"]:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "CLI で公開途中の処理を完了してから関連付けてください。",
                409,
            )
        if db.execute(
            "SELECT 1 FROM project_identities WHERE metadata_id=? AND scope_id<>? UNION ALL SELECT 1 FROM project_registry WHERE scope_id=? AND scope_id<>?",
            (meta["id"], ident, meta["id"], ident),
        ).fetchone():
            raise WebUIError(
                "WEBUI_CONFLICT", "CLI Project は別の Web 登録に関連付け済みです。", 409
            )
        preview = {
            "registry_id": ident,
            "metadata_id": meta["id"],
            "root": registry["root"],
            "name": meta["name"],
            "environment": meta["environment"],
            "current": state["current"],
            "collections_id": meta["collections_id"],
            "registered_name": registry["name"],
            "registered_environment": registry["environment"],
            "registration_changes": [
                {"field": field, "before": registry[field], "after": meta[field]}
                for field in ("name", "environment")
                if registry[field] != meta[field]
            ],
        }
        return {**preview, "confirmation": digest(encoded(preview))}

    def bindings(self, db, ident):
        return {
            (r["kind"], r["external_key"]): r["scope_id"]
            for r in db.execute(
                "SELECT * FROM inventory_scopes WHERE project_id=?", (ident,)
            )
        }

    def sync(self, db, ident, state):
        bindings = self.bindings(db, ident)
        for f in state["fabrics"]:
            parent = ident
            for kind, key, name in [
                ("infrastructure", f["infrastructure"], f["infrastructure_name"]),
                ("fabric", f["id"], f["name"]),
            ]:
                bound = bindings.get((kind, key))
                if bound:
                    row = db.execute(
                        "SELECT * FROM scopes WHERE id=?", (bound,)
                    ).fetchone()
                    if not row or row["parent"] != parent:
                        raise WebUIError(
                            "WEBUI_CONFLICT", "分類と IAM の所属が一致しません。", 409
                        )
                    db.execute("UPDATE scopes SET name=? WHERE id=?", (name, bound))
                else:
                    rows = list(
                        db.execute(
                            "SELECT id FROM scopes WHERE parent=? AND kind=? AND name=?",
                            (parent, kind, name),
                        )
                    )
                    if len(rows) > 1:
                        raise WebUIError(
                            "WEBUI_CONFLICT", "同名の IAM 範囲が重複しています。", 409
                        )
                    bound = rows[0][0] if rows else secrets.token_hex(16)
                    if db.execute(
                        "SELECT 1 FROM inventory_scopes WHERE scope_id=?", (bound,)
                    ).fetchone():
                        raise WebUIError(
                            "WEBUI_CONFLICT",
                            "同じ IAM 範囲が別の分類に対応済みです。",
                            409,
                        )
                    if not rows:
                        db.execute(
                            "INSERT INTO scopes(id,name,kind,parent) VALUES(?,?,?,?)",
                            (bound, name, kind, parent),
                        )
                    db.execute(
                        "INSERT INTO inventory_scopes VALUES(?,?,?,?)",
                        (ident, kind, key, bound),
                    )
                    bindings[kind, key] = bound
                parent = bound
        from .project_dci import sync_domains
        sync_domains(db, ident, state, bindings)
        db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (ident,))

    def read(self, token, ident, selected=None, *, export_format=None,
             confirmation=None, job_request=None):
        from .reference_access import authorized
        from .jobs import Jobs
        jobs = self.jobs or Jobs(self.store, self.iam)
        with authorized(jobs, token) as auth:
            with self.store.transaction("inventory") as db:
                actor = auth.check(db)
                scopes, grants = self.iam._graph(db, actor["user_id"])
                if not any(ident in ancestors(scopes, sid) and roles_for(scopes, grants, sid)
                           for sid in scopes):
                    raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "利用可能な Project がありません。", 404)
                _, project = self.registered(db, ident)
            try:
                state = auth.inventory_states.get(str(project.root))
                if state is None:
                    state = project.inspect()
                    auth.inventory_states[str(project.root)] = state
            except ProjectError as exc:
                if exc.code != "PROJECT_NOT_INITIALIZED":
                    raise
                state = exc
            if not isinstance(state, ProjectError):
                auth.project_state(project, state)
            value = self._read_fixed(token, ident, selected, export_format=export_format,
                                     fixed_state=state)
            if export_format is None or "state" not in value:
                return value
            return self._export_fixed(token, ident, selected, export_format, confirmation,
                                      job_request, auth, **value)

    def _export_fixed(self, token, ident, selected, export_format, confirmation,
                      job_request, auth, *, state, rows, actor, scopes, grants,
                      bindings, project, owner, registry):
        from alred.inventory_export import render_export, select_rows
    
        preview, payload = render_export(state, rows, export_format)
        fingerprint = digest(
            encoded(
                {
                    "actor": actor["user_id"],
                    "project": ident,
                    "scope": selected,
                    "iam_revision": scopes[ident]["revision"],
                    "preview": preview,
                }
            )
        )
        if confirmation is not None and not secrets.compare_digest(
            confirmation, fingerprint
        ):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "台帳・権限・取得条件が変更されています。取得内容を作成し直してください。",
                409,
            )
        with self.store.transaction("inventory") as db:
            auth.check(db)
            self.store.audit(
                db,
                actor["user_id"],
                "project.inventory.download"
                if confirmation is not None
                else "project.inventory.export-preview",
                "success",
                encoded(
                    {
                        "project": ident,
                        "scope": selected,
                        "revision": state["current"],
                        "format": export_format,
                        "count": len(rows),
                        "sha256": preview["sha256"],
                    }
                ),
            )
            if job_request is not None:
                from .jobs import Jobs
        
                return (self.jobs or Jobs(self.store, self.iam)).enqueue(
                    db,
                    actor,
                    ident,
                    selected,
                    job_request,
                    confirmation,
                    state,
                    rows,
                    preview,
                    bindings,
                    scopes,
                    grants,
                )
        if confirmation is not None:
            return {
                **preview,
                "content_base64": base64.b64encode(payload).decode("ascii"),
            }
        preview["confirmation"] = fingerprint
        preview["drift_warning"] = bool(state.get("drift"))
        if owner:
            # Prefer bounded selectors; verify they resolve the identical set.
            command = [
                "alred",
                "project",
                "export",
                "--project-dir",
                ".",
                "--format",
                export_format,
                "--expected-revision",
                state["current"],
                "--output",
                preview["filename"],
            ]
            selected_binding = next(
                (
                    binding
                    for binding, sid in bindings.items()
                    if sid == selected
                ),
                None,
            )
            selector = {}
            if selected_binding:
                kind, external_key = selected_binding
                if kind in {"fabric", "infrastructure"} and external_key != "__dci__":
                    selector[kind] = external_key
            if (not selected or selected == ident or selector) and {
                r["hostname"] for r in select_rows(state, **selector)
            } == {r["hostname"] for r in rows}:
                for kind, value in selector.items():
                    command += ["--" + kind, value]
            else:
                command += [
                    "--target-hosts",
                    *[r["hostname"] for r in rows],
                ]
            preview["cli"] = (
                f"cd {shlex.quote(str(project.root))}\n{shlex.join(command)}"
            )
            preview["source"] = f"inventories/{state['current']}/hosts.yaml"
        return preview

    def _read_fixed(
        self,
        token,
        ident,
        selected=None,
        *,
        export_format=None,
        confirmation=None,
        job_request=None,
        fixed_state=None,
    ):
        result, failure = None, None
        with self.store.transaction() as db:
            actor, failure = self.store._session(db, token)
            if not failure:
                scopes, grants = self.iam._graph(db, actor["user_id"])
                available = [
                    s
                    for s in scopes
                    if ident in ancestors(scopes, s)
                    and roles_for(scopes, grants, s)
                    and scopes[s]["kind"] in {"project", "infrastructure", "fabric", "rs"}
                ]
                visible_scopes = {s["id"] for s in self.store.scopes(actor["user_id"], db=db)}
                available += [s for s in visible_scopes if scopes[s]["kind"] == "dci" and ident in ancestors(scopes, s)]
                if (
                    not available
                    or ident not in scopes
                    or scopes[ident]["kind"] != "project"
                ):
                    raise WebUIError(
                        "WEBUI_SCOPE_NOT_FOUND",
                        "利用可能な Project がありません。",
                        404,
                    )
                if selected and (
                    (selected not in available and not (
                        scopes.get(selected, {}).get("kind") in {"project", "infrastructure"}
                        and any(selected in ancestors(scopes, child) for child in available)
                    ))
                    or ident not in ancestors(scopes, selected)
                ):
                    raise WebUIError(
                        "WEBUI_SCOPE_NOT_FOUND", "利用可能な機器範囲がありません。", 404
                    )
                registry, project = self.registered(db, ident)
                owner = "owner" in roles_for(scopes, grants, ident)
                try:
                    if isinstance(fixed_state, ProjectError):
                        raise fixed_state
                    state = fixed_state
                    if state["project"]["id"] != self.expected_identity(db, ident):
                        if not owner or export_format is not None:
                            self.require_identity(db, ident, state)
                        candidate = self.identity_candidate(db, ident, registry, state)
                        self.store.audit(
                            db,
                            actor["user_id"],
                            "project.identity.preview",
                            "success",
                            ident,
                        )
                        return {
                            "initialized": True,
                            "current": None,
                            "pending": None,
                            "can_manage": True,
                            "rows": [],
                            "fabrics": [],
                            "name": registry["name"],
                            "environment": registry["environment"],
                            "backend": state.get('project', {}).get('backend'),
                            "reference_only": state["project"].get("purpose") == "reference",
                            "lab": state.get('lab'),
                            "root": str(project.root),
                            "revision": scopes[ident]["revision"],
                            "identity_link": candidate,
                            "identity_can_update_registration": bool(
                                actor["system_admin"]
                            ),
                        }
                except ProjectError as exc:
                    if exc.code != "PROJECT_NOT_INITIALIZED":
                        raise
                    state = {
                        "current": None,
                        "pending": None,
                        "rows": [],
                        "fabrics": [],
                        "plan": None,
                    }
                bindings = self.bindings(db, ident)
                permitted = []
                for f in state["fabrics"]:
                    scope = bindings.get(("fabric", f["id"]))
                    # Project grants permit project-wide saved data; lower grants require a binding.
                    if (
                        roles_for(scopes, grants, ident)
                        or scope
                        and roles_for(scopes, grants, scope)
                    ) and (
                        not selected
                        or selected == ident
                        or scope
                        and selected in ancestors(scopes, scope)
                    ):
                        permitted.append(f["id"])
                rows = [
                    r
                    for r in state["rows"]
                    if set(r["fabric_ids"]) & set(permitted)
                    or not r["fabric_ids"]
                    and roles_for(scopes, grants, ident)
                    and (not selected or selected == ident)
                ]
                from .project_dci import scoped_domains
                domains, rows = scoped_domains(db, state, rows, selected, ident, scopes, grants, bindings, visible_scopes)
                # Virtual DCI scopes are not ancestors of the owned Fabrics.
                # scoped_domains has already checked the complete participant
                # set; advertise only those Fabrics present in its visible rows.
                if selected and (scopes[selected]["kind"] == "dci" or selected == bindings.get(("infrastructure", "__dci__"))):
                    permitted = sorted({f for r in rows for f in r["fabric_ids"]})
                if export_format is not None:
                    return dict(state=state, rows=rows, actor=actor, scopes=scopes,
                                grants=grants, bindings=bindings, project=project,
                                owner=owner, registry=registry)
                result = {
                    "initialized": project.path("project.yaml").is_file(),
                    "reference_only": state.get("project", {}).get("purpose") == "reference",
                    "current": state["current"],
                    "pending": state["pending"] if owner else bool(state["pending"]),
                    "can_manage": owner,
                    "rows": rows,
                    "identity_issues": identity_issues(state["plan"], rows),
                    "fabrics": [f for f in state["fabrics"] if f["id"] in permitted],
                    "dci_domains": domains,
                }
                if owner:
                    devices = (state["plan"] or {}).get("device_registry")
                    result.update(
                        {
                            "device_types": sorted(DEVICE_MAP),
                            "device_ids": {
                                r["hostname"]: devices["bindings"][r["hostname"]]
                                for r in rows if r["hostname"] in devices["bindings"]
                            } if devices else None,
                            "backend": state.get("project", {}).get("backend"),
                            "lab": state.get("lab"),
                            "root": str(project.root),
                            "name": registry["name"],
                            "environment": registry["environment"],
                            "needs_sync": any(
                                ("fabric", f["id"]) not in bindings
                                for f in state["fabrics"]
                            ) or any(
                                ("dci", d["id"]) not in bindings for d in state.get("dci_domains", [])
                            ),
                            "source": f"inventories/{state['current']}/hosts.yaml"
                            if state["current"]
                            else None,
                            "drift": state.get("drift", []),
                            "revision": scopes[ident]["revision"],
                        }
                    )
                self.store.audit(
                    db, actor["user_id"], "project.inventory.read", "success", ident
                )
        if failure:
            raise failure
        return result

    def reference_changes(self, token, ident, source=None):
        result, failure = None, None
        with self.store.transaction() as db:
            actor, failure = self.iam._authorize(ident)(
                db, token, "project.references.read"
            )
            if not failure:
                scopes, _, _, scope, _, _ = self.iam._scope(
                    db, actor, ident, write=True
                )
                if scope["id"] != ident or scopes[ident]["kind"] != "project":
                    raise WebUIError(
                        "WEBUI_IAM_FORBIDDEN", "Project オーナーが必要です。", 403
                    )
                _, project = self.registered(db, ident)
                self.require_identity(db, ident, project.inspect())
                result = project.reference_changes(source)
                result["iam_revision"] = scope["revision"]
                for entry in [result] if source is not None else result["entries"]:
                    if entry.get("confirmation"):
                        command = [
                            "alred",
                            "project",
                            "plan",
                            "--project-dir",
                            ".",
                            "--from-reference",
                            entry["source"],
                            "--confirmation",
                            entry["confirmation"],
                        ]
                        entry["cli"] = (
                            f"cd {shlex.quote(str(project.root))}\n{shlex.join(command)}"
                        )
                self.store.audit(
                    db, actor["user_id"], "project.references.read", "success", ident
                )
        if failure:
            raise failure
        return result

    def mutate(self, token, ident, action, body, ip):
        def apply(db, actor):
            scopes, _, _, scope, _, _ = self.iam._scope(db, actor, ident, write=True)
            if scope["id"] != ident or scopes[ident]["kind"] != "project":
                raise WebUIError(
                    "WEBUI_IAM_FORBIDDEN", "Project オーナーが必要です。", 403
                )
            self.iam._revision(scope, body.revision)
            if action in {"plan", "reference-plan", "host-plan", "publish"}:
                from .role_policy import permits

                _, grants = self.iam._graph(db, actor["user_id"])
                if not permits(
                    db, ident, roles_for(scopes, grants, ident), "inventory_write"
                ):
                    raise WebUIError(
                        "WEBUI_IAM_FORBIDDEN",
                        "Project の基本ロール設定で台帳変更が許可されていません。",
                        403,
                    )
            registry, project = self.registered(db, ident)
            from .audit_usage import require_capacity

            require_capacity(self.store, project.root, additional_bytes=32 * 1024**2)
            principal = "web:" + actor["user_id"]
            if action == "initialize":
                reference_only = getattr(body, "reference_only", False)
                if reference_only and not actor["system_admin"]:
                    raise WebUIError("WEBUI_IAM_FORBIDDEN", "参照専用 Project の初期化には管理者権限が必要です。", 403)
                result = project.init(
                    registry["name"],
                    registry["environment"],
                    self.expected_identity(db, ident),
                    principal,
                    backend=getattr(body, 'backend', None),
                    reference_only=reference_only,
                )
                from .role_policy import remember_reference
                remember_reference(db, ident, result["project"])
            elif action in {"plan", "reference-plan", "host-plan"}:
                state = project.inspect()
                self.require_identity(db, ident, state)
                if action == "host-plan":
                    result = project.plan(
                        None, "hosts-yaml", "replace", actor=principal,
                        host_edit=body.model_dump(exclude={"reason", "revision", "current_password"}),
                    )
                elif action == "reference-plan":
                    result = project.plan(
                        None,
                        "hosts-yaml",
                        "merge",
                        actor=principal,
                        from_reference=body.source,
                        confirmation=body.confirmation,
                    )
                else:
                    result = project.plan(
                        body.hosts,
                        body.input_format,
                        body.inventory_mode,
                        body.definitions,
                        principal,
                    )
                result = {
                    k: v
                    for k, v in result.items()
                    if k not in {"hosts", "source", "definitions"}
                }
                result["iam_revision"] = body.revision
                result["cli"] = (
                    f"cd {shlex.quote(str(project.root))}\nalred project publish --project-dir . --plan-id {shlex.quote(result['id'])}"
                )
            elif action == "publish":
                self.require_identity(db, ident, project.inspect())
                draft = project.saved_plan(body.plan_id)
                if draft.get('lab'):
                    from .virtual_lab import generation_origin
                    if not self.jobs or not self.jobs.lab_scope_allowed(db, actor['user_id'], dict(project=ident)):
                        raise WebUIError("WEBUI_IAM_FORBIDDEN", "Lab の機密参照・台帳変更権限が必要です。", 403)
                    generation_origin(self, db, actor, ident, project, draft['lab']['lab_id'], draft['lab']['generation_id'])
                self.sync(db, ident, draft)
                result = project.publish(body.plan_id, principal)
            elif action == "link-identity":
                state = project.inspect()
                candidate = self.identity_candidate(db, ident, registry, state)
                if candidate["confirmation"] != body.confirmation:
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "確認後に Project が変更されました。台帳の状態を更新して再確認してください。",
                        409,
                    )
                changes = candidate["registration_changes"]
                if changes:
                    if not actor["system_admin"]:
                        raise WebUIError(
                            "WEBUI_IAM_FORBIDDEN",
                            "登録名・環境の訂正にはシステム管理者かつ Project オーナーの権限が必要です。",
                            403,
                        )
                    if not body.adopt_cli_metadata:
                        raise WebUIError(
                            "WEBUI_CONFLICT",
                            "名前・環境に差があります。差分を確認し、Web 登録を CLI に合わせる操作を明示してください。",
                            409,
                        )
                    db.execute(
                        "UPDATE scopes SET name=? WHERE id=?",
                        (candidate["name"], ident),
                    )
                    db.execute(
                        "UPDATE project_registry SET environment=? WHERE scope_id=?",
                        (candidate["environment"], ident),
                    )
                from .role_policy import remember_reference
                remember_reference(db, ident, state["project"])
                db.execute(
                    "INSERT INTO project_identities VALUES (?,?)",
                    (ident, state["project"]["id"]),
                )
                db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (ident,))
                result = {"linked": True, "metadata_id": state["project"]["id"]}
            else:
                state = project.inspect()
                self.require_identity(db, ident, state)
                if state["pending"]:
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "Project ID または公開途中の状態を確認してください。",
                        409,
                    )
                self.sync(db, ident, state)
                result = {"synced": True}
            if action != "link-identity":
                db.execute(
                    "INSERT OR IGNORE INTO project_identities VALUES (?,?)",
                    (ident, self.expected_identity(db, ident)),
                )
            return result, {
                "project_id": ident,
                "metadata_id": self.expected_identity(db, ident),
                "plan_id": getattr(body, "plan_id", None),
                **(
                    {"registration_changes": changes}
                    if action == "link-identity"
                    else {}
                ),
            }

        def operation(db, actor):
            try:
                return apply(db, actor)
            except ProjectError as exc:
                status = (
                    409
                    if exc.code
                    in {
                        "PROJECT_PENDING",
                        "PROJECT_CONFLICT",
                        "PROJECT_FILE_CONFLICT",
                        "PROJECT_LOCKED",
                    }
                    else 422
                )
                raise WebUIError(exc.code, str(exc), status) from exc

        return self.store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "project." + action,
            operation,
            authorize=self.iam._authorize(ident),
        )
