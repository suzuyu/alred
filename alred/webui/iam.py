"""Project registry and scoped IAM; never reads device data or publishes inventory."""

from pathlib import Path
from contextlib import ExitStack
import os
import re
import secrets
import unicodedata

from .config import WebUIError
from .store import username

ROLES = {"owner", "administrator", "editor", "viewer", "browser"}


def ancestors(scopes, ident):
    result = []
    while ident:
        if ident in result or ident not in scopes:
            return []
        result.append(ident)
        ident = scopes[ident]["parent"]
    return result


def roles_for(scopes, grants, ident):
    lineage = ancestors(scopes, ident)
    return {g["role"] for g in grants if g["scope_id"] in lineage}


def label(value):
    if (
        not value.strip()
        or len(value) > 128
        or any(unicodedata.category(c).startswith("C") for c in value)
    ):
        raise WebUIError(
            "WEBUI_INPUT_INVALID",
            "名前・環境は制御文字を含まない 1〜128 文字にしてください。",
            422,
        )
    return value.strip()


class IAM:
    def __init__(self, store, workspace):
        self.store, self.workspace = store, workspace.resolve()

    def _graph(self, db, user_id):
        scopes = {r["id"]: dict(r) for r in db.execute("SELECT * FROM scopes")}
        grants = [
            dict(r)
            for r in db.execute("SELECT * FROM grants WHERE user_id=?", (user_id,))
        ]
        return scopes, grants

    def _scope(self, db, actor, ident, write=False):
        scopes, grants = self._graph(db, actor["user_id"])
        lineage = ancestors(scopes, ident)
        if (
            not lineage
            or not roles_for(scopes, grants, ident)
            or scopes[ident]["kind"] not in {"project", "infrastructure", "fabric", "rs"}
        ):
            raise WebUIError(
                "WEBUI_SCOPE_NOT_FOUND", "利用可能な管理範囲がありません。", 404
            )
        project = scopes[lineage[-1]]
        if project["kind"] != "project":
            raise WebUIError(
                "WEBUI_SCOPE_NOT_FOUND", "利用可能な管理範囲がありません。", 404
            )
        from .role_policy import permits
        owns = permits(db, project["id"], roles_for(scopes, grants, ident), "iam_manage")
        if write and not owns:
            raise WebUIError(
                "WEBUI_IAM_FORBIDDEN", "この範囲の IAM 管理権限が必要です。", 403
            )
        project_owner = "owner" in roles_for(scopes, grants, project["id"])
        return scopes, grants, lineage, project, owns, project_owner

    def _authorize(self, ident):
        def check(db, token, action):
            actor, failure = self.store._session(db, token)
            if not failure:
                try:
                    self._scope(db, actor, ident, write=True)
                except WebUIError as exc:
                    self.store.audit(db, actor["user_id"], action, "denied", exc.code)
                    failure = exc
            return actor, failure

        return check

    def _revision(self, project, revision):
        if project["revision"] != revision:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "Project の権限・管理範囲が更新されました。再取得して確認してください。",
                409,
            )

    def _root(self, directory, mode="register"):
        rel = Path(directory)
        if (
            rel.is_absolute()
            or not rel.parts
            or any(p in {"..", "."} for p in rel.parts)
            or "\\" in directory
            or any(unicodedata.category(c).startswith("C") for c in directory)
        ):
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "workspace 配下の相対 directory を指定してください（例: projects/lab-a）。",
                422,
            )
        if mode not in {"register", "create"}:
            raise WebUIError("WEBUI_INPUT_INVALID", "登録方法を確認してください。", 422)
        if mode == "create" and not re.fullmatch(
            r"projects/[A-Za-z0-9][A-Za-z0-9_-]{0,63}", directory
        ):
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "新規作成先は projects/名前 とし、名前は英数字で始まる英数字・ハイフン・アンダースコアの 1〜64 文字にしてください。",
                422,
            )
        root = self.workspace
        for part in rel.parts:
            root = root / part
            if root.is_symlink():
                raise WebUIError(
                    "WEBUI_PROJECT_PATH",
                    "symlink 経由の directory は利用できません。",
                    422,
                )
            if root.exists() and not root.is_dir():
                raise WebUIError(
                    "WEBUI_PROJECT_PATH",
                    "指定先または親がファイルです。directory を指定してください。",
                    422,
                )
        root = root.resolve()
        state = self.store.state.resolve()
        if root == self.workspace or not root.is_relative_to(self.workspace):
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "workspace 自体ではなく、その配下の専用 directory を指定してください。",
                422,
            )
        if root.is_relative_to(state) or state.is_relative_to(root):
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "WebUI の管理データ領域と重なる directory は利用できません。",
                422,
            )
        if mode == "register" and not root.is_dir():
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "サーバー上に directory がありません。workspace 相対 path を確認するか、新規 Project 領域を作成してください。",
                422,
            )
        if mode == "create" and root.exists():
            raise WebUIError(
                "WEBUI_PROJECT_EXISTS",
                "作成先は既に存在します。登録済み一覧を確認し、未登録なら既存ディレクトリを登録してください。",
                409,
            )
        return root

    def _destination(self, db, directory, mode):
        try:
            root = self._root(directory, mode)
        except OSError as exc:
            raise WebUIError(
                "WEBUI_PROJECT_PATH",
                "directory を確認できません。サーバー上のアクセス権を確認してください。",
                422,
            ) from exc
        for row in db.execute("SELECT root FROM project_registry"):
            other = Path(row[0])
            if root.is_relative_to(other) or other.is_relative_to(root):
                raise WebUIError(
                    "WEBUI_PROJECT_EXISTS",
                    "同じ directory または親子 directory が登録済みです。",
                    409,
                )
        return root

    def directory(self, token, directory, mode):
        result = None
        with self.store.transaction() as db:
            actor, failure = self.store._administrator(
                db, token, "project.directory-check"
            )
            if not failure:
                try:
                    root = self._destination(db, directory, mode)
                    result = {
                        "workspace": str(self.workspace),
                        "root": str(root),
                        "directory": root.relative_to(self.workspace).as_posix(),
                        "mode": mode,
                    }
                except WebUIError as exc:
                    failure = exc
                self.store.audit(
                    db,
                    actor["user_id"],
                    "project.directory-check",
                    "rejected" if failure else "success",
                    failure.code if failure else "",
                )
        if failure:
            raise failure
        return result

    def _create_directory(self, directory):
        from .audit_usage import require_capacity

        require_capacity(self.store, self.workspace)
        # Open the parent without following symlinks, then mkdir exactly one child.
        # Retain an empty directory on failure: never delete files written by CLI.
        if (
            not hasattr(os, "O_NOFOLLOW")
            or os.mkdir not in os.supports_dir_fd
            or os.open not in os.supports_dir_fd
        ):
            raise WebUIError(
                "WEBUI_PROJECT_CREATE_UNSUPPORTED",
                "この環境では安全な directory 作成に対応していません。サーバーで作成して既存登録してください。",
                422,
            )
        try:
            with ExitStack() as stack:

                def opened(path, parent=None):
                    fd = os.open(
                        path,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        dir_fd=parent,
                    )
                    stack.callback(os.close, fd)
                    return fd

                workspace = opened(self.workspace)
                try:
                    os.mkdir("projects", mode=0o700, dir_fd=workspace)
                    os.fsync(workspace)
                except FileExistsError:
                    pass
                parent = opened("projects", workspace)
                os.mkdir(Path(directory).name, mode=0o700, dir_fd=parent)
                os.fsync(parent)
                # Reject replacement/movement of the opened parent before publication.
                if not os.path.samestat(
                    os.fstat(parent),
                    os.stat(self.workspace / "projects", follow_symlinks=False),
                ):
                    raise WebUIError(
                        "WEBUI_PROJECT_PATH",
                        "作成先が変更されました。一覧とサーバー上の directory を確認してください。",
                        409,
                    )
        except FileExistsError as exc:
            raise WebUIError(
                "WEBUI_PROJECT_EXISTS",
                "作成先は既に存在します。一覧を確認し、未登録なら既存登録してください。",
                409,
            ) from exc
        except OSError as exc:
            raise WebUIError(
                "WEBUI_PROJECT_CREATE_FAILED",
                "directory を作成できません。サーバーの権限・空き容量・作成先を確認してください。directory だけ残る場合は既存登録で復旧できます。",
                422,
            ) from exc

    def projects(self, token):
        result = None
        with self.store.transaction() as db:
            actor, failure = self.store._administrator(db, token, "project.list")
            if not failure:
                result = {
                    "workspace": str(self.workspace),
                    "create_base": str(self.workspace / "projects"),
                    "items": [
                        dict(r)
                        for r in db.execute(
                            "SELECT s.id,s.name,s.revision,p.root,p.environment,p.created FROM scopes s JOIN project_registry p ON s.id=p.scope_id ORDER BY s.name,s.id"
                        )
                    ],
                }
                self.store.audit(db, actor["user_id"], "project.list", "success")
        if failure:
            raise failure
        return result

    def register(
        self,
        token,
        directory,
        name,
        environment,
        owner,
        current,
        reason,
        ip,
        mode="register",
        expected_root=None,
    ):
        def operation(db, actor):
            root = self._destination(db, directory, mode)
            if (mode == "create" and expected_root is None) or (
                expected_root is not None and expected_root != str(root)
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "作成・登録先を再確認してください。確認した絶対 path と現在の workspace が一致する必要があります。",
                    409,
                )
            clean_name, clean_environment = label(name), label(environment)
            target = db.execute(
                "SELECT * FROM users WHERE username=?", (username(owner),)
            ).fetchone()
            if not target or not self.store._available(target):
                raise WebUIError(
                    "WEBUI_OWNER_UNAVAILABLE",
                    "最初のオーナーには通常ログイン可能な既存ユーザーを指定してください。",
                    422,
                )
            if mode == "create":
                self._create_directory(directory)
            ident = secrets.token_hex(16)
            cli_initialized = False
            if (
                mode == "register"
                and (root / "project.yaml").exists()
                and (root / ".alred/project.sqlite3").exists()
            ):
                from alred.project import Project, ProjectError

                try:
                    existing = Project(root).inspect()["project"]
                    ident = existing["id"]
                    cli_initialized = True
                    if (
                        existing["name"] != clean_name
                        or existing["environment"] != clean_environment
                    ):
                        raise WebUIError(
                            "WEBUI_CONFLICT",
                            "CLI Project の名前・環境と同じ値を指定してください。",
                            409,
                        )
                except ProjectError as exc:
                    raise WebUIError(exc.code, str(exc), 422) from exc
                if db.execute(
                    "SELECT 1 FROM scopes WHERE id=? UNION ALL SELECT 1 FROM project_identities WHERE metadata_id=?",
                    (ident, ident),
                ).fetchone():
                    raise WebUIError(
                        "WEBUI_PROJECT_EXISTS", "同じ Project ID が登録済みです。", 409
                    )
            db.execute(
                "INSERT INTO scopes(id,name,kind) VALUES (?,?,'project')",
                (ident, clean_name),
            )
            db.execute(
                "INSERT INTO project_registry VALUES (?,?,?,?)",
                (ident, str(root), clean_environment, self.store.clock()),
            )
            if cli_initialized:
                from .role_policy import remember_reference
                remember_reference(db, ident, existing)
                db.execute(
                    "INSERT INTO project_identities VALUES (?,?)", (ident, ident)
                )
            db.execute(
                "INSERT INTO grants VALUES (?, ?,'owner')", (target["id"], ident)
            )
            return {
                "id": ident,
                "name": label(name),
                "environment": label(environment),
                "root": str(root),
            }, {"scope_id": ident, "owner_id": target["id"], "root": str(root)}

        return self.store._admin_mutation(
            token,
            current,
            reason,
            ip,
            "project.create" if mode == "create" else "project.register",
            operation,
        )

    def view(self, token, ident):
        result, failure = None, None
        with self.store.transaction() as db:
            actor, failure = self.store._session(db, token)
            if not failure:
                try:
                    scopes, grants, lineage, project, owns, project_owner = self._scope(
                        db, actor, ident
                    )
                    rows = [
                        dict(r)
                        for r in db.execute(
                            "SELECT g.*,u.username FROM grants g JOIN users u ON g.user_id=u.id"
                        )
                        if r["scope_id"] in lineage
                        and (owns or r["user_id"] == actor["user_id"])
                    ]
                    members = {}
                    for row in rows:
                        entry = members.setdefault(
                            row["user_id"],
                            {
                                "user_id": row["user_id"],
                                "username": row["username"],
                                "direct": [],
                                "inherited": [],
                            },
                        )
                        if row["scope_id"] == ident:
                            entry["direct"].append(row["role"])
                        else:
                            entry["inherited"].append(
                                {
                                    "role": row["role"],
                                    "scope_id": row["scope_id"],
                                    "scope_name": scopes[row["scope_id"]]["name"],
                                }
                            )
                    for member in members.values():
                        member["direct"].sort()
                        member["effective"] = sorted(
                            set(member["direct"])
                            | {g["role"] for g in member["inherited"]}
                        )
                        member["editable"] = (
                            owns
                            and member["user_id"] != actor["user_id"]
                            and (project_owner or "owner" not in member["direct"])
                        )
                    result = {
                        "scope": scopes[ident],
                        "project_id": project["id"],
                        "revision": project["revision"],
                        "can_manage": owns,
                        "allowed_roles": sorted(
                            ROLES if project_owner else ROLES - {"owner"}
                        )
                        if owns
                        else [],
                        "members": sorted(
                            members.values(), key=lambda m: m["username"]
                        ),
                        "children": [
                            s
                            for s in scopes.values()
                            if s["parent"] == ident
                            and s["kind"] in {"infrastructure", "fabric", "rs"}
                        ]
                        if owns
                        else [],
                    }
                    self.store.audit(db, actor["user_id"], "iam.read", "success", ident)
                except WebUIError as exc:
                    failure = exc
                    self.store.audit(
                        db, actor["user_id"], "iam.read", "denied", exc.code
                    )
        if failure:
            raise failure
        return result

    def child(self, token, ident, name, kind, revision, current, reason, ip):
        def operation(db, actor):
            scopes, _, _, project, _, _ = self._scope(db, actor, ident, write=True)
            self._revision(project, revision)
            if {"project": "infrastructure", "infrastructure": "fabric"}.get(
                scopes[ident]["kind"]
            ) != kind:
                raise WebUIError(
                    "WEBUI_INPUT_INVALID",
                    "Project の下には基盤、基盤の下には Fabric を登録してください。",
                    422,
                )
            display = label(name)
            if db.execute(
                "SELECT 1 FROM scopes WHERE parent=? AND name=?", (ident, display)
            ).fetchone():
                raise WebUIError(
                    "WEBUI_SCOPE_EXISTS", "同じ親の中に同名の管理範囲があります。", 409
                )
            child_id = secrets.token_hex(16)
            db.execute(
                "INSERT INTO scopes(id,name,kind,parent) VALUES (?,?,?,?)",
                (child_id, display, kind, ident),
            )
            db.execute(
                "UPDATE scopes SET revision=revision+1 WHERE id=?", (project["id"],)
            )
            return {"id": child_id, "name": display, "kind": kind, "parent": ident}, {
                "scope_id": child_id,
                "parent": ident,
                "revision": revision + 1,
            }

        return self.store._admin_mutation(
            token,
            current,
            reason,
            ip,
            "scope.create",
            operation,
            authorize=self._authorize(ident),
        )

    def member_candidates(self, token, ident, query):
        result, failure = None, None
        with self.store.transaction() as db:
            actor, failure = self._authorize(ident)(db, token, "iam.member-candidates")
            if not failure:
                _, _, _, _, _, project_owner = self._scope(db, actor, ident, write=True)
                query = query.strip().lower()
                if query and not re.fullmatch(r"[a-z0-9._-]{1,64}", query):
                    raise WebUIError(
                        "WEBUI_INPUT_INVALID",
                        "ユーザー名の一部を英数字・.・_・- で入力してください。",
                        422,
                    )
                rows = []
                if query:
                    rows = db.execute(
                        "SELECT u.username FROM users u WHERE u.enabled=1 AND u.id<>? AND instr(u.username,?)>0 "
                        "AND (? OR NOT EXISTS (SELECT 1 FROM grants g WHERE g.user_id=u.id AND g.scope_id=? AND g.role='owner')) "
                        "ORDER BY (u.username=?) DESC,u.username LIMIT 21",
                        (actor["user_id"], query, project_owner, ident, query),
                    ).fetchall()
                result = {
                    "items": [{"username": row[0]} for row in rows[:20]],
                    "has_more": len(rows) > 20,
                }
                self.store.audit(
                    db, actor["user_id"], "iam.member-candidates", "success", ident
                )
        if failure:
            raise failure
        return result

    def _replace_member(self, db, actor, ident, target_name, roles):
        _, _, _, project, _, project_owner = self._scope(db, actor, ident, write=True)
        if len(set(roles)) != len(roles) or not set(roles) <= (
            ROLES if project_owner else ROLES - {"owner"}
        ):
            raise WebUIError(
                "WEBUI_IAM_DELEGATION",
                "委任できるロールの範囲を超えています。",
                403,
            )
        target = db.execute(
            "SELECT * FROM users WHERE username=?", (username(target_name),)
        ).fetchone()
        if not target or (roles and not target["enabled"]):
            raise WebUIError(
                "WEBUI_MEMBER_UNAVAILABLE",
                "対象の既存ユーザーを確認してください。",
                422,
            )
        if target["id"] == actor["user_id"]:
            raise WebUIError(
                "WEBUI_IAM_SELF_CHANGE",
                "自分自身へのロール割当は変更できません。別のオーナーに依頼してください。",
                403,
            )
        old = sorted(
            r[0]
            for r in db.execute(
                "SELECT role FROM grants WHERE user_id=? AND scope_id=?",
                (target["id"], ident),
            )
        )
        if not project_owner and "owner" in old:
            raise WebUIError(
                "WEBUI_IAM_DELEGATION",
                "オーナーの割当変更には Project オーナーが必要です。",
                403,
            )
        db.execute(
            "DELETE FROM grants WHERE user_id=? AND scope_id=?",
            (target["id"], ident),
        )
        db.executemany(
            "INSERT INTO grants VALUES (?,?,?)",
            [(target["id"], ident, r) for r in roles],
        )
        if not any(
            self.store._available(r)
            for r in db.execute(
                "SELECT u.* FROM users u JOIN grants g ON g.user_id=u.id WHERE g.scope_id=? AND g.role='owner'",
                (project["id"],),
            )
        ):
            raise WebUIError(
                "WEBUI_LAST_OWNER",
                "最後の利用可能な Project オーナーは解除できません。",
                409,
            )
        return {
            "scope_id": ident,
            "username": target["username"],
            "roles": sorted(roles),
            "revision": project["revision"] + 1,
        }, {
            "scope_id": ident,
            "user_id": target["id"],
            "before": old,
            "after": sorted(roles),
            "revision": project["revision"] + 1,
        }

    def member(self, token, ident, target_name, roles, revision, current, reason, ip):
        def operation(db, actor):
            _, _, _, project, _, _ = self._scope(db, actor, ident, write=True)
            self._revision(project, revision)
            result = self._replace_member(db, actor, ident, target_name, roles)
            db.execute(
                "UPDATE scopes SET revision=revision+1 WHERE id=?", (project["id"],)
            )
            return result

        return self.store._admin_mutation(
            token,
            current,
            reason,
            ip,
            "iam.change",
            operation,
            authorize=self._authorize(ident),
        )

    def _can_manage(self, db, scopes, grants, ident):
        from .role_policy import permits
        lineage = ancestors(scopes, ident)
        return bool(lineage and permits(db, lineage[-1], roles_for(scopes, grants, ident), "iam_manage"))

    def manageable(self, token):
        with self.store.transaction() as db:
            actor, failure = self.store._session(db, token)
            if failure:
                raise failure
            scopes, grants = self._graph(db, actor["user_id"])
            items = []
            for ident, scope in scopes.items():
                if scope["kind"] not in {
                    "project",
                    "infrastructure",
                    "fabric",
                    "rs",
                } or not self._can_manage(db, scopes, grants, ident):
                    continue
                _, _, lineage, project, _, project_owner = self._scope(
                    db, actor, ident, write=True
                )
                items.append(
                    {
                        "id": ident,
                        "name": scope["name"],
                        "kind": scope["kind"],
                        "path": " / ".join(
                            scopes[k]["name"] for k in reversed(lineage)
                        ),
                        "project_id": project["id"],
                        "revision": project["revision"],
                        "allowed_roles": sorted(
                            ROLES if project_owner else ROLES - {"owner"}
                        ),
                    }
                )
            return {"items": sorted(items, key=lambda r: (r["path"], r["id"]))}

    def batch_members(
        self,
        token,
        target_name,
        assignments,
        revisions,
        current,
        reason,
        ip,
        new_account=None,
    ):
        from .store import password_policy, HASHER

        def authorize(db, token, action):
            actor, failure = self.store._session(db, token)
            if not failure and new_account is not None and not actor["system_admin"]:
                failure = WebUIError(
                    "WEBUI_ADMIN_REQUIRED",
                    "新規利用者の作成はシステム管理者に限定されます。",
                    403,
                )
            return actor, failure

        def operation(db, actor):
            if not 1 <= len(assignments) <= 100 or len(
                {a["scope_id"] for a in assignments}
            ) != len(assignments):
                raise WebUIError(
                    "WEBUI_INPUT_INVALID",
                    "範囲は重複なしで 1〜100 件を指定してください。",
                    422,
                )
            projects = {}
            for assignment in assignments:
                _, _, _, project, _, _ = self._scope(
                    db, actor, assignment["scope_id"], write=True
                )
                projects[project["id"]] = project
            if set(revisions) != set(projects):
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "選択した全 Project の revision を再取得してください。",
                    409,
                )
            for key, project in projects.items():
                self._revision(project, revisions[key])
            name = username(target_name)
            if new_account is not None:
                value, confirm = new_account
                password_policy(value)
                if value != confirm:
                    raise WebUIError(
                        "WEBUI_PASSWORD_CONFIRM", "仮パスワードが一致しません。", 422
                    )
                self.store._insert_user(
                    db,
                    actor["user_id"],
                    name,
                    HASHER.hash(value),
                    reason,
                    account_only=False,
                )
            changes = []
            for assignment in assignments:
                result, detail = self._replace_member(
                    db, actor, assignment["scope_id"], name, assignment["roles"]
                )
                changes.append(detail)
            for key in projects:
                db.execute("UPDATE scopes SET revision=revision+1 WHERE id=?", (key,))
            return {
                "username": name,
                "updated": len(changes),
                "revisions": {k: r["revision"] + 1 for k, r in projects.items()},
            }, {"changes": changes, "created_account": new_account is not None}

        return self.store._admin_mutation(
            token, current, reason, ip, "iam.batch", operation, authorize=authorize
        )
