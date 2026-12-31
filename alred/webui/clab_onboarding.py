"""Admin-only, direct SSH onboarding. One immutable job per user decision."""

from contextlib import contextmanager, nullcontext
from ..clab_sharing import capacity, changing, check_idle
from copy import deepcopy
from ipaddress import ip_address
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

import paramiko

from .. import clab_operator as ops, clab_servers as registry, clab_setup as setup
from .. import ssh_bastion as ssh
from . import definition_editor as editor, ssh_keys
from .audit_usage import require_capacity
from .clab_connection import project_context
from .config import WebUIError, atomic_private
from .store import iso


def require(ok, message="設定が変更されたか確認が失効しました。再確認してください。"):
    if not ok:
        raise WebUIError("CLAB_SERVER_CONFLICT", message, 409)


def initialize(db):
    registry.initialize(db)
    db.execute("""CREATE TABLE IF NOT EXISTS clab_setup_attempts(
        job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        server TEXT NOT NULL, deadline REAL NOT NULL, consumed INTEGER DEFAULT 0,
        binding TEXT NOT NULL, report TEXT NOT NULL DEFAULT '{}')""")


def previous(db, ident, actor):
    row = db.execute(
        """SELECT a.*,j.state,j.error FROM clab_setup_attempts a
          JOIN jobs j ON a.job=j.id WHERE a.job=? AND j.actor=?""",
        (ident, actor),
    ).fetchone()
    require(row is not None)
    return row


def status(jobs, token, ident):
    store = jobs.store
    with store.read_snapshot() as db:
        actor, error = store._session(db, token, readonly=True)
        if error:
            raise error
        require(
            actor["system_admin"]
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='clab_setup_attempts'"
            ).fetchone()
        )
        row = previous(db, ident, actor["user_id"])
        require(permitted(jobs, db, actor["user_id"], json.loads(row["binding"])))
        return dict(
            id=ident,
            state=row["state"],
            error=row["error"],
            server=row["server"],
            remaining=max(0, int(row["deadline"] - store.clock())),
            **json.loads(row["report"]),
        )


def document(store):
    path = store.state / "ssh-bastion-profiles.yaml"
    if path.exists() or path.is_symlink():
        return ssh.load(path)
    return deepcopy(editor.DEFAULTS["ssh_bastion"]), "missing"


def scopes(db, selection):
    if selection == ["*"]:
        return [
            r[0]
            for r in db.execute(
                "SELECT scope_id FROM project_registry ORDER BY scope_id"
            )
        ]
    return sorted(selection)


def permitted(jobs, db, actor, binding):
    return all(
        jobs.lab_scope_allowed(db, actor, dict(project=scope))
        for scope in binding.get("targets", [binding["project"]])
    )


def bind_selection(jobs, db, owner, p, current):
    previous = current["allowed_projects"] if current else []
    selection = p.pop("allowed_projects")
    if selection is None:
        selection = previous or [p["project"]]
    require(
        ssh.names(selection, wildcard=True)
        and ("*" not in selection or selection == ["*"]),
        "利用可能な Project を重複なく選択してください。",
    )
    changed = set(selection) != set(previous)
    if not changed:
        selection = previous
    require(
        ssh.allowed(p["project"], selection),
        "診断対象が利用可能な Project に含まれていません。",
    )
    require(
        not current or ssh.allowed(p["project"], previous),
        "既存の Project を 1 件残して追加し、確認後に解除してください。",
    )
    p["scope_change"] = bool(current and changed)
    p["before_projects"] = previous
    p["projects"] = selection
    p["all_projects"] = changed and "*" in previous + selection
    targets = (
        sorted(set(scopes(db, selection) + scopes(db, previous)))
        if changed
        else [p["project"]]
    )
    require(p["project"] in targets and len(targets) <= 1000)
    p["targets"] = {}
    for scope in targets:
        require(
            jobs.lab_scope_allowed(db, owner, dict(project=scope)),
            "対象の全 Project でオーナーと管理権限が必要です。利用範囲を見直してください。",
        )
        identity, root = project_context(
            jobs, db, dict(allowed_projects=targets), scope
        )
        p["targets"][scope] = [identity, root]
    require(len({v[0] for v in p["targets"].values()}) == len(targets))
    if selection == ["*"]:
        p["ssh_projects"] = ["*"]
    elif changed:
        p["ssh_projects"] = [p["targets"][s][0] for s in selection]
    else:
        # Unchanged registrations may be diagnosed with only one Project's rights.
        p["ssh_projects"] = [p["targets"][p["project"]][0]]
    return selection


def check_targets(jobs, db, owner, p):
    require(permitted(jobs, db, owner, p), "Project の権限を再確認してください。")
    if p.get("all_projects"):
        require(
            scopes(db, ["*"]) == sorted(p["targets"]),
            "Project の一覧が変わりました。再確認してください。",
        )
    for scope, (identity, root) in p.get("targets", {}).items():
        require(
            project_context(
                jobs, db, dict(allowed_projects=[scope]), scope, expected_root=root
            )
            == (identity, root)
        )


def plan_profile(db, doc, p):
    """A shared or hand-written SSH definition is never edited implicitly."""
    key, route = p["profile"], p["route"]
    profile, path = doc["ssh_profiles"][key], doc["ssh_routes"][route]
    desired = p["ssh_projects"]
    different = any(set(v["allowed_projects"]) != set(desired) for v in (profile, path))
    if not different:
        return
    if not p["scope_change"]:
        require(
            all(
                ssh.allowed(s, v["allowed_projects"])
                for s in desired
                for v in (profile, path)
            ),
            "SSH 接続先または経路に対象 Project の許可がありません。個別設定を確認してください。",
        )
        return
    require(
        key == p["id"] + "-ops"
        and route == key + "-direct"
        and p["bootstrap"] == key
        and profile["allowed_auth_methods"] == ["stored-key"]
        and path["allowed_origins"] == ["web"]
        and not path["allowed_destinations"]
        and [k for k, v in doc["ssh_routes"].items() if key in v["hops"]] == [route]
        and not any(v.get("server_via") == route for v in doc["ssh_profiles"].values())
        and not db.execute(
            "SELECT 1 FROM clab_servers WHERE id<>? AND json_extract(config,'$.ssh_profile')=?",
            (p["id"], key),
        ).fetchone(),
        "共用または個別管理の SSH 定義は変更できません。個別設定で利用範囲を確認してください。",
    )
    origin = db.execute(
        """SELECT binding FROM clab_setup_attempts
        WHERE server=? AND json_extract(binding,'$.profile')=?
        AND EXISTS (SELECT 1 FROM json_each(report,'$.done') WHERE value='profile')
        ORDER BY rowid DESC LIMIT 1""",
        (p["id"], key),
    ).fetchone()
    require(
        origin, "一括登録した SSH 接続先を確認できません。個別設定をご利用ください。"
    )
    old = json.loads(origin[0])
    require(
        all(
            old[k] == p[k]
            for k in (
                "operator",
                "host",
                "port",
                "credential",
                "credential_hash",
                "ref",
                "route",
            )
        )
        and all(
            set(v["allowed_projects"])
            == set(old.get("ssh_projects", [old["identity"]]))
            for v in (profile, path)
        ),
        "SSH 定義が登録時から変わっています。個別設定で照合してください。",
    )
    p["sync_profile"] = True


def synchronized(doc, p):
    updated = deepcopy(doc)
    for row in (
        updated["ssh_profiles"][p["profile"]],
        updated["ssh_routes"][p["route"]],
    ):
        row["allowed_projects"] = list(p["ssh_projects"])
        row["revision"] += 1
    ssh.validate(updated)
    return updated


def resolve(jobs, db, body, owner):
    """Only allow new direct IPs or the exact, authorized direct endpoint of this registration."""
    p = body.model_dump(
        exclude={
            "current_password",
            "ssh_password",
            "reason",
            "request_key",
            "parent",
            "approvals",
            "phase",
            "fingerprint",
        }
    )
    user = p["operator"]
    require(
        user not in ("nobody", "root")
        and setup.valid_root(p["root"])
        and Path(p["root"]).parent == Path("/home") / user
        and Path(p["root"]).name not in (".ssh", "..", "."),
        "作業先には運用ユーザーのホーム直下の専用ディレクトリを指定してください。",
    )
    doc, revision = document(jobs.store)
    profiles = doc["ssh_profiles"]
    routes = doc["ssh_routes"]
    current = registry.get(db, p["id"]) if p["revision"] else None
    if not current:
        require(
            not db.execute(
                "SELECT 1 FROM clab_servers WHERE id=?", (p["id"],)
            ).fetchone(),
            "同じ ID が登録済みです。一覧で対象行の「設定変更」を開いてください。",
        )
        require(db.execute("SELECT count(*) FROM clab_servers").fetchone()[0] < 1000)
    else:
        require(
            current["revision"] == p["revision"]
            and current["transport"] == "ssh"
            and current["enabled"]
        )
        require(
            current["runtime_root"] == p["root"],
            "既存の作業先は個別設定から変更してください。",
        )
    projects = bind_selection(jobs, db, owner, p, current)
    identity, root = project_context(
        jobs, db, dict(allowed_projects=projects), p["project"]
    )

    def usable(key):
        profile = profiles[key]
        require(
            profile["enabled"]
            and profile["purposes"] == ["server"]
            and "server_via" not in profile
            and ssh.allowed(identity, profile["allowed_projects"]),
            "専用の直接 SSH 接続先を選ぶか、個別設定を利用してください。",
        )
        paths = [
            k
            for k, r in routes.items()
            if r["hops"] == [key]
            and r.get("enabled", True)
            and ssh.allowed("web", r["allowed_origins"])
            and ssh.allowed(identity, r["allowed_projects"])
        ]
        require(
            len(paths) == 1,
            "利用可能な Web 経路が一つに決まりません。個別設定で経路を確認してください。",
        )
        return paths[0]

    bootstrap = current and current["ssh_profile"]
    if bootstrap:
        require(bootstrap in profiles)
        p["bootstrap_route"] = usable(bootstrap)
        p["host"], p["port"] = profiles[bootstrap]["host"], profiles[bootstrap]["port"]
    try:
        addr = ip_address(p["host"])
        require(
            not addr.is_multicast
            and not addr.is_unspecified
            and not addr.is_link_local
            and "%" not in p["host"]
        )
        p["host"] = str(addr)
    except ValueError:
        require(False, "直接接続の IP アドレスを指定してください。")
    same = [
        k
        for k, v in profiles.items()
        if (v["host"], v["port"]) == (p["host"], p["port"])
    ]
    matches = [
        k
        for k in same
        if profiles[k].get("username") == user
        and "stored-key" in profiles[k]["allowed_auth_methods"]
    ]
    require(
        len(matches) <= 1,
        "運用ユーザーの接続先が複数あります。個別設定で選択してください。",
    )
    if not bootstrap and same:
        require(
            len(same) == 1 or matches,
            "同じ宛先の接続先が複数あります。個別設定で選択してください。",
        )
        bootstrap = matches[0] if matches else same[0]
        p["bootstrap_route"] = usable(bootstrap)
    key = matches[0] if matches else p["id"] + "-ops"
    route = usable(key) if matches else key + "-direct"
    require(
        matches or key not in profiles and route not in routes,
        "SSH 接続先または経路の ID が既に使われています。",
    )
    ref = profiles[bootstrap]["host_key_ref"] if bootstrap else key + ".known_hosts"
    require(
        all(profiles[k]["host_key_ref"] == ref for k in same),
        "同一宛先のホスト鍵参照が異なります。個別に確認してください。",
    )
    if not bootstrap:
        require(not any(v["host_key_ref"] == ref for v in profiles.values()))
    if (
        current
        and current["ssh_profile"] != key
        and (projects == ["*"] or len(projects) > 1)
        and not p["scope_change"]
    ):
        # Switching to an existing credential also affects all recipients.
        p["all_projects"] = projects == ["*"]
        recipients = scopes(db, projects)
        require(len(recipients) <= 1000)
        for scope in recipients:
            require(
                jobs.lab_scope_allowed(db, owner, dict(project=scope)),
                "共有する全 Project の管理権限が必要です。",
            )
            p["targets"][scope] = list(project_context(jobs, db, current, scope))
        p["ssh_projects"] = (
            ["*"] if p["all_projects"] else [p["targets"][k][0] for k in projects]
        )
    if not matches:
        require(
            "key" in p["actions"],
            "運用接続先がないため公開鍵の登録を選択してください。",
        )
        require(
            p["login"] and p["login"] != user and body.ssh_password,
            "初回設定に利用する別の管理用 SSH ユーザーとパスワードを入力してください。",
        )
        if bootstrap:
            require("runtime-password" in profiles[bootstrap]["allowed_auth_methods"])
        if current:
            policy = current.get("operator_setup", {})
            require(
                policy.get("username") == user
                and set(p["actions"]) <= set(policy.get("actions", [])),
                "登録時に許可した運用ユーザーと設定項目を選択してください。",
            )
    else:
        p["sudo_login"] = False
        p["login"] = user
    require(len(set(p["actions"])) == len(p["actions"]))
    if matches:
        p["credential"] = profiles[key]["credential_ref"]
        p["credential_hash"] = ssh.sha(
            ssh.read_regular(
                jobs.store.state / ssh.relative(p["credential"]), private=True
            )
        )
    p.update(
        identity=identity,
        project_root=root,
        registered=current,
        bootstrap=bootstrap,
        ssh_revision=revision,
        profile=key,
        route=route,
        ref=ref,
        reuse=bool(matches),
        config=registry.validate(
            dict(
                name=current["name"] if current else p["name"],
                transport="ssh",
                ssh_profile=key,
                runtime_root=p["root"],
                docker_endpoint=current["docker_endpoint"]
                if current
                else "unix:///var/run/docker.sock",
                allowed_projects=projects,
                enabled=True,
            )
        ),
    )
    if matches and (not current or p["scope_change"] or current["ssh_profile"] != key):
        plan_profile(db, doc, p)
    if current and current["ssh_profile"] == key and "operator_setup" in current:
        p["config"]["operator_setup"] = current["operator_setup"]
    if current and current.get("kind_profiles"):
        p["config"]["kind_profiles"] = current["kind_profiles"]
    if current and current.get("allow_create_root"):
        p["config"]["allow_create_root"] = True
    return p


def interrupted_directory(db, owner, p, base):
    # An interrupted, newly registered server can finish its own directory
    # after a new approval. Never expand a pre-existing registration.
    rows = db.execute(
        """SELECT a.binding FROM clab_setup_attempts a JOIN jobs j ON j.id=a.job
            WHERE a.server=? AND j.actor=? AND j.state='unknown'
            AND json_extract(j.payload,'$.phase')='apply' ORDER BY j.created DESC LIMIT 10""",
        (p["id"], owner),
    )
    for row in rows:
        old = json.loads(row[0])
        if (
            old["revision"] == 0
            and p["revision"] == 1
            and old["config"] == p["config"]
            and "dir" in old["changes"]
            and "server" in old["changes"]
            and all(
                old[k] == p[k]
                for k in (
                    "project",
                    "operator",
                    "host",
                    "port",
                    "root",
                    "profile",
                    "identity",
                )
            )
            and old.get("known")
            == editor.digest(editor.regular(base / ssh.relative(p["ref"])))
            and old.get("credential_hash") == p.get("credential_hash")
        ):
            return True
    return False


def submit(jobs, token, body, ip):
    store = jobs.store
    ident = secrets.token_hex(16)

    def operation(db, actor):
        initialize(db)
        owner = actor["user_id"]
        signature = ops.digest(
            body.model_dump(exclude={"current_password", "ssh_password"})
        )
        prior = db.execute(
            "SELECT id,request_hash FROM jobs WHERE actor=? AND project IS NULL AND request_key=?",
            (owner, body.request_key),
        ).fetchone()
        if prior:
            require(prior["request_hash"] == signature)
            binding = json.loads(previous(db, prior["id"], owner)["binding"])
            require(permitted(jobs, db, owner, binding))
            return dict(id=prior["id"]), dict(job=prior["id"], replay=True)
        require(
            not db.execute(
                """SELECT 1 FROM clab_setup_attempts a JOIN jobs j ON j.id=a.job
                 WHERE a.server=? AND j.state IN ('queued','running','cancel_requested')""",
                (body.id,),
            ).fetchone(),
            "同じサーバーで処理中です。実行履歴から結果を確認してください。",
        )
        now = store.clock()
        deadline = now + 600
        if body.phase == "start":
            require(not body.parent and not body.approvals and not body.fingerprint)
            try:
                binding = resolve(jobs, db, body, owner)
                if (
                    binding["registered"]
                    and binding["create_root"]
                    and not binding["registered"].get("allow_create_root")
                ):
                    binding["create_root"] = interrupted_directory(
                        db, owner, binding, store.state
                    )
                    binding["directory_denied"] = not binding["create_root"]
            except (registry.ServerError, ssh.BastionError) as exc:
                raise WebUIError(exc.code, str(exc), 409) from exc
            db.execute(
                """UPDATE clab_setup_attempts SET consumed=1 WHERE server=? AND job IN
                       (SELECT id FROM jobs WHERE actor=?)""",
                (body.id, owner),
            )
        else:
            prev = previous(db, body.parent, owner)
            require(
                prev["state"] == "succeeded"
                and not prev["consumed"]
                and now < prev["deadline"] <= now + 600
            )
            deadline = prev["deadline"]
            binding = json.loads(prev["binding"])
            report = json.loads(prev["report"])
            require(body.id == binding["id"] and body.revision == binding["revision"])
            require(
                report.get("next") == body.phase
                and body.approvals == report.get("required")
            )
            require(body.fingerprint == report.get("fingerprint"))
            require(
                not body.model_fields_set.difference(
                    {
                        "id",
                        "revision",
                        "phase",
                        "reason",
                        "current_password",
                        "request_key",
                        "ssh_password",
                        "approvals",
                        "fingerprint",
                        "parent",
                    }
                ),
                "確認後に入力項目は変更できません。入力に戻ってください。",
            )
            db.execute(
                "UPDATE clab_setup_attempts SET consumed=1 WHERE job=?", (body.parent,)
            )
        require(
            permitted(jobs, db, owner, binding),
            "対象 Project のオーナー権限が必要です。",
        )
        require(
            db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]
            < 100
            and db.execute(
                "SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (owner,)
            ).fetchone()[0]
            < 10
        )
        require_capacity(store, additional_bytes=16 * 1024**2)
        payload = dict(
            kind="clab-server-setup",
            owner=owner,
            rows=[],
            required_scopes=[],
            state=dict(current=None),
            setup=dict(stage="onboard"),
            onboard=ident,
            phase=body.phase,
            mutation=body.phase == "apply",
            project_scope=binding["project"],
            project_scopes=list(binding["targets"]),
        )
        db.execute(
            """INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated)
                      VALUES(?,?,NULL,?,?,?,'queued',?,?)""",
            (ident, owner, body.request_key, signature, json.dumps(payload), now, now),
        )
        db.execute(
            "INSERT INTO clab_setup_attempts(job,server,deadline,binding) VALUES (?,?,?,?)",
            (ident, body.id, deadline, json.dumps(binding)),
        )
        return dict(id=ident), dict(
            job=ident,
            server=body.id,
            project=binding["project"],
            approvals=body.approvals,
            parent=body.parent,
            fingerprint=body.fingerprint,
            verification="tofu"
            if binding.get("trust")
            else "known_hosts"
            if body.phase == "apply"
            else "pending",
            operator=binding["operator"],
            projects=binding["projects"],
            before_projects=binding["before_projects"],
            changes=binding.get("changes", []),
        )

    with jobs.credentials.mutex:
        reply = store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "clab.onboarding." + body.phase,
            operation,
        )
        if reply[1]["id"] == ident and body.ssh_password:
            jobs.credentials.put(
                ident, dict(bastion_password=body.ssh_password.get_secret_value())
            )
        return reply


def add_profile(doc, p, credential=None):
    """Construct a server-only, non-forwarding route. Never rewrite an existing profile."""
    doc = deepcopy(doc)
    method = "stored-key" if credential else "runtime-password"
    profile = dict(
        host=p["host"],
        port=p["port"],
        allowed_auth_methods=[method],
        default_auth_method=method,
        host_key_ref=p["ref"],
        purposes=["server"],
        allowed_projects=list(p["ssh_projects"]) if credential else [p["identity"]],
        enabled=True,
        revision=1,
    )
    if credential:
        profile.update(username=p["operator"], credential_ref=credential)
    require(
        p["profile"] not in doc["ssh_profiles"] and p["route"] not in doc["ssh_routes"]
    )
    doc["ssh_profiles"][p["profile"]] = profile
    doc["ssh_routes"][p["route"]] = dict(
        hops=[p["profile"]],
        allowed_origins=["web"],
        allowed_projects=list(p["ssh_projects"]) if credential else [p["identity"]],
        allowed_destinations=[],
        revision=1,
    )
    ssh.validate(doc)
    return doc


class Attempt:
    def __init__(self, jobs, payload, check):
        self.jobs, self.store, self.check = jobs, jobs.store, check
        self.owner = payload["owner"]
        self.job = payload["onboard"]
        self.apply = payload["phase"] == "apply"
        self.path = self.store.state / "ssh-bastion-profiles.yaml"
        with self.store.read_snapshot() as db:
            row = previous(db, self.job, self.owner)
            self.deadline = row["deadline"]
            self.p = p = json.loads(row["binding"])
        self.host_path = self.store.state / ssh.relative(p["ref"])
        self.report = dict(
            host=p["host"],
            port=p["port"],
            operator=p["operator"],
            root=p["root"],
            project=p["project"],
            projects=p["projects"],
            before_projects=p["before_projects"],
            sync_profile=p.get("sync_profile", False),
            profile=p["profile"],
            reuse=p["reuse"],
            login=p["login"],
            revision=p["revision"],
            done=[],
            changes=p.get("changes", []),
            route=p["route"],
            current="host",
        )
        self.expected = p["registered"]
        self.revision = p["ssh_revision"]

    def save(self, **changes):
        self.report.update(changes)
        with self.store.transaction() as db:
            db.execute(
                "UPDATE clab_setup_attempts SET binding=?,report=? WHERE job=?",
                (json.dumps(self.p), json.dumps(self.report), self.job),
            )

    def event(self, name):
        self.check()
        if self.apply and name in {a + ".started" for a in ops.ACTIONS}:
            self.save_trust()
        if name.endswith(".started"):
            self.guard()
        if name.endswith(".verified"):
            self.report["done"].append(name.split(".")[0])
        self.save(current=name)
        with self.store.transaction() as db:
            self.store.audit(
                db,
                self.owner,
                "clab.onboarding.step",
                name,
                json.dumps(dict(job=self.job, server=self.p["id"])),
            )

    def guard(self):
        self.check()
        p = self.p
        with self.store.read_snapshot() as db:
            row = previous(db, self.job, self.owner)
            require(
                not row["consumed"] and 0 < self.deadline - self.store.clock() <= 600
            )
            actual = (
                registry.get(db, p["id"])
                if db.execute(
                    "SELECT 1 FROM clab_servers WHERE id=?", (p["id"],)
                ).fetchone()
                else None
            )
            require(actual == self.expected)
            check_targets(self.jobs, db, self.owner, p)
            require(
                project_context(
                    self.jobs,
                    db,
                    p["config"],
                    p["project"],
                    expected_root=p["project_root"],
                )
                == (p["identity"], p["project_root"])
            )
        require(editor.digest(editor.regular(self.path)) == self.revision)
        if p.get("credential"):
            require(
                ssh.sha(
                    ssh.read_regular(
                        self.store.state / ssh.relative(p["credential"]), private=True
                    )
                )
                == p["credential_hash"],
                "運用鍵が変更されました。接続先と鍵を確認してください。",
            )
        if "known" in p:
            require(editor.digest(editor.regular(self.host_path)) == p["known"])

    def scan(self, doc):
        p = self.p
        old = editor.regular(self.host_path)
        known = ssh_keys.parse_known(old or b"")
        target = ssh_keys.endpoint(p["host"], p["port"])
        try:
            key = ssh_keys.probe(p["host"], p["port"], known)
        except (OSError, EOFError, paramiko.SSHException) as exc:
            raise WebUIError(
                "WEBUI_SSH_BASTION_KEY",
                "ホスト鍵を取得できません。IP とポートを確認して再試行してください。",
                409,
            ) from exc
        fp = ssh_keys.fingerprint(key)
        self.report.update(fingerprint=fp, key_type=key.get_name())
        self.guard()
        require(editor.regular(self.host_path) == old)
        expected = known.lookup(target)
        if expected and not known.check(target, key):
            self.report.update(
                registered_keys=[ssh_keys.fingerprint(k) for k in expected.values()]
            )
            require(
                False,
                "登録済みのホスト鍵と異なります。ログインを停止しました。接続先と鍵の変更を管理者に確認してください。",
            )
        if "fingerprint" in p:
            require(
                fp == p["fingerprint"], "ホスト鍵が変わりました。再確認してください。"
            )
        p.update(fingerprint=fp, known=editor.digest(old))
        if not expected:
            from .bastion_keys import server_only

            require(
                old is None
                and all(
                    k == p["bootstrap"] or v["host_key_ref"] != p["ref"]
                    for k, v in doc["ssh_profiles"].items()
                )
                and self.host_path.parent == self.store.state
                and self.host_path.suffix == ".known_hosts"
                and (
                    not p["bootstrap"]
                    or server_only(
                        doc["ssh_profiles"][p["bootstrap"]], doc["ssh_profiles"]
                    )
                ),
                "初回信頼の対象外です。個別設定でホスト鍵を照合してください。",
            )
            p["line"] = f"{target} {key.get_name()} {key.get_base64()}\n"
            if not p.get("trust"):
                p["trust"] = True
                self.save(next="trust", required=["trust"])
                return False
        return True

    @contextmanager
    def session(self, doc, login, password=None):
        p = self.p
        route = p["route"]
        if login:
            require(password, "初回設定用の SSH パスワードを入力してください。")
            if p["bootstrap"]:
                route = p["bootstrap_route"]
            else:
                doc = add_profile(doc, p)
        creds = (
            ssh.Credentials("runtime-password", p["login"], password)
            if login
            else ssh.Credentials("stored-key")
        )
        # Only the public host key is staged. Session.base still resolves managed keys in the normal vault.
        with TemporaryDirectory(dir=self.store.state) as temp:
            if p["known"] == "missing":
                stage = Path(temp) / "first.known_hosts"
                atomic_private(stage, p["line"].encode())
                doc = deepcopy(doc)
                doc["ssh_profiles"][doc["ssh_routes"][route]["hops"][0]][
                    "host_key_ref"
                ] = str(stage.relative_to(self.store.state))
            with ssh.Session(
                doc,
                route,
                self.store.state,
                creds,
                project=p["identity"],
                origin="web",
                purpose="server",
                check=self.guard,
            ) as session:
                yield session

    def resources(self, doc):
        self.guard()
        with self.store.read_snapshot() as db:
            others = [
                dict(id=k, **json.loads(raw))
                for k, raw in db.execute("SELECT id,config FROM clab_servers")
            ]
        return others, doc["ssh_profiles"], []

    def bootstrap(self, doc, password):
        p = self.p
        server = dict(
            p["config"],
            id=p["id"],
            revision=max(1, p["revision"]),
            operator_setup=dict(username=p["operator"], actions=p["actions"]),
        )
        plan = dict(
            account="existing",
            username=p["operator"],
            root=p["root"],
            provision=p["actions"],
            sudo_login=p["sudo_login"],
        )
        report_doc = add_profile(doc, p)
        context = [
            "onboarding",
            self.owner,
            p["project"],
            p["ssh_revision"],
            p["fingerprint"],
            p["login"],
        ]
        with self.session(doc, True, password) as session:
            runner = setup.runner_for(session, server, self.guard)
            report = setup.execute(
                runner,
                server,
                plan,
                p.get("confirmation"),
                context,
                self.store.path,
                lambda: self.resources(report_doc),
                p["project"],
                audit=self.event,
            )
        detail = report["provisioning"]
        if not self.apply:
            require(
                detail.get("authority") != "未確認",
                "sudo の許可を確認できません。管理用 SSH ユーザーと「sudo にも使う」を見直してください。",
            )
            require(detail.get("confirmation"), "事前確認をやり直してください。")
            p["confirmation"] = detail["confirmation"]
            p["uid"] = report["account"]["uid"]
            # After an interrupted key installation, only a successful login
            # with that exact managed key can replace a second installation.
            if detail["pending"] == ["key"] and detail["fingerprint"]:
                ref, fp, _ = ops.key_info(
                    runner,
                    server,
                    p["operator"],
                    p["uid"],
                )
                require(fp == detail["fingerprint"])
                p.update(
                    credential=ref,
                    credential_hash=ssh.sha(
                        ssh.read_regular(
                            self.store.state / ssh.relative(ref), private=True
                        )
                    ),
                    recovered=True,
                    reuse=True,
                    login=p["operator"],
                )
                return add_profile(doc, p, ref)
            require(
                report["directory"]["status"] in ("未確認", "適合", "作成可能"),
                "作業先の所有者、権限とリンクの有無を確認してください。",
            )
            self.plan(detail["pending"], detail["skipped"], report)
            return None
        require(
            report["account"]["uid"] is not None
            and (p["uid"] is None or report["account"]["uid"] == p["uid"])
        )
        p["uid"] = report["account"]["uid"]
        p["credential"] = detail["credential_ref"]
        p["credential_hash"] = ssh.sha(
            ssh.read_regular(
                self.store.state / ssh.relative(p["credential"]), private=True
            )
        )
        require(
            ops.key_info(
                runner,
                server,
                p["operator"],
                p["uid"],
            )[1]
            == detail["fingerprint"],
            "登録した公開鍵と運用鍵の参照が一致しません。",
        )
        return add_profile(doc, p, detail["credential_ref"])

    def related(self, actions):
        if "profile" not in actions:
            return set()
        with self.store.read_snapshot() as db:
            return {
                r[0]
                for r in db.execute(
                    "SELECT id FROM clab_servers WHERE json_extract(config,'$.transport')='ssh'"
                )
            }

    def plan(self, pending, skipped, report):
        p = self.p
        require(
            not p.get("directory_denied") or report["directory"]["status"] == "適合",
            "作業先の作成は未許可です。個別設定で作成を許可するか、作成の選択を外してください。",
        )
        actions = (["host"] if p.get("trust") else []) + pending
        if not p["reuse"] or p.get("recovered") or p.get("sync_profile"):
            actions.append("profile")
        if (
            not self.expected
            or self.expected["ssh_profile"] != p["profile"]
            or p["scope_change"]
        ):
            actions.append("server")
        if p["create_root"] and report["directory"]["status"] != "適合":
            actions.append("dir")
        if "server" in actions:
            check_idle(self.store.path, {p["id"], *self.related(actions)})
        required = ["server"]
        if (
            p["scope_change"]
            or ("profile" in actions or "server" in actions)
            and (p["projects"] == ["*"] or len(p["projects"]) > 1)
        ):
            required.append("sharing")
        if "profile" in actions:
            required.append("profile")
        if set(pending).intersection(ops.GROUPS):
            required.append("groups")
        p["changes"] = actions
        self.save(
            next="apply" if actions else "done",
            required=required,
            changes=actions,
            skipped=skipped,
            uid=p["uid"],
            directory=report["directory"]["status"],
            **summary(report),
        )

    def persist_profile(self, doc):
        """Use the definition editor's recoverable generation and shared lock."""
        self.guard()
        raw = editor.regular(self.path)
        require(editor.digest(raw) == self.revision)
        new = editor.rendered(raw, doc)
        require(len(new) <= editor.LIMIT)
        require(
            not self.path.is_relative_to(Path(__file__).resolve().parents[1])
            and os.access(self.path.parent, os.W_OK)
            and (raw is None or os.access(self.path, os.W_OK)),
            "共通 SSH 定義の保存先と書込権限を確認してください。",
        )
        editor.validate("ssh_bastion", editor.parse(new))
        source = dict(id=editor.digest(str(self.path).encode()), path=str(self.path))
        definitions = editor.Definitions(None, self.store, None, self.jobs)
        folder = definitions.folder(source)
        record = dict(
            update_id=secrets.token_hex(16),
            before=self.revision,
            after=editor.digest(new),
            at=self.store.clock(),
            actor=self.owner,
        )
        try:
            with self.store.transaction() as db:
                require_capacity(
                    self.store,
                    self.path.parent,
                    additional_bytes=len(new) * 4 + len(raw or b""),
                )
                check_targets(self.jobs, db, self.owner, self.p)
                if self.p.get("sync_profile"):
                    plan_profile(db, editor.parse(raw), self.p)
                require(editor.regular(self.path) == raw)
                for data in (raw, new):
                    if data is not None:
                        path = folder / (editor.digest(data) + ".yaml")
                        if not path.exists():
                            atomic_private(path, data)
                        require(editor.regular(path) == data)
                atomic_private(folder / "pending.json", json.dumps(record).encode())
                atomic_private(self.path, new)
                db.execute(
                    "INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
                    ("definition:" + source["id"], record["update_id"]),
                )
                self.store.audit(
                    db, self.owner, "definition.save", "success", json.dumps(record)
                )
        finally:
            definitions.recover(source)
        self.revision = record["after"]

    def finish(self, doc):
        p = self.p
        proposed = dict(p["config"], id=p["id"], revision=p["revision"] + 1)
        server = (
            self.expected
            if self.expected
            and not p["scope_change"]
            and self.expected["ssh_profile"] == p["profile"]
            else proposed
        )
        stage = dict(server, allow_create_root=p["create_root"])
        plan = dict(account="existing", username=p["operator"], root=p["root"])
        context = [
            "onboarding",
            self.owner,
            p["project"],
            p["fingerprint"],
            p["profile"],
        ]
        with self.session(doc, False) as session:
            runner = setup.runner_for(session, stage, self.guard)

            def inspect(confirmation=None):
                return setup.execute(
                    runner,
                    stage,
                    plan,
                    confirmation,
                    context,
                    self.store.path,
                    lambda: self.resources(doc),
                    p["project"],
                    audit=lambda event: self.event("dir." + event),
                )

            self.event("verify.started")
            report = inspect()
            uid = report["account"]["uid"]
            require(
                report["account"]["status"] == "本人確認済み"
                and uid >= 1000
                and report["account"]["home"] == "/home/" + p["operator"]
                and not report["conflicts"],
                "運用ユーザーの UID、ホーム、作業先の競合を確認してください。",
            )
            ops.check_account(runner, p["operator"], report["account"])
            if not p["reuse"]:
                members = ops.groups(runner)
                for name in set(ops.GROUPS).intersection(p["actions"]):
                    require(
                        members
                        and ops.group_id(runner, name, required=True) in members,
                        f"運用ユーザーで {name} 所属を確認できません。管理者に確認してください。",
                    )
            require(
                report["directory"]["status"] in ("適合", "作成可能"),
                "作業先の所有者、権限とリンクの有無を確認してください。",
            )
            if not self.apply:
                p["uid"] = uid
                p["directory"] = report["directory"]
                self.plan([], ["key"], report)
                if p["changes"]:
                    return
            else:
                require(uid == p["uid"])
                if p["reuse"]:
                    require(
                        ops.digest(report["directory"]) == ops.digest(p["directory"])
                    )
                if "profile" in p["changes"]:
                    self.event("profile.started")
                    self.persist_profile(doc)
                    self.event("profile.verified")
                if "server" in p["changes"]:
                    self.event("server.started")
                    self.guard()
                    with self.store.transaction() as db:
                        check_targets(self.jobs, db, self.owner, p)
                        self.expected = registry.save(
                            db,
                            p["id"],
                            p["config"],
                            expected_revision=p["revision"],
                            actor=self.owner,
                            at=iso(self.store.clock()),
                        )
                    self.event("server.verified")
                if "dir" in p["changes"] and report["directory"]["status"] != "適合":
                    require(
                        report.get("confirmation"),
                        "作業先を安全に作成できません。所有者と権限を確認してください。",
                    )
                    report = inspect(report["confirmation"])
                elif "dir" in p["changes"]:
                    self.save(skipped=["dir"])
                report = inspect()
            require(
                report["login"] == {"user": p["operator"], "uid": uid}
                and report["account"]["status"] == "本人確認済み"
                and (not p["create_root"] or report["directory"]["status"] == "適合")
                and not report["conflicts"],
                "最終確認でユーザーまたは作業先が変わりました。実行履歴と登録を確認してください。",
            )
            self.guard()
            snap = report["environment"]
            description = session.description()
            require(description["definition_sha256"] == ssh.sha(ssh.encoded(doc)))
            snap.update(
                capacity=capacity(report),
                docker_path=report.get("docker_path"),
                preparation=report["preparation"],
                ssh_server=description,
                server_connection=dict(
                    record=dict(
                        description,
                        source_path=str(self.path),
                        source_sha256=self.revision,
                    ),
                    project=p["project"],
                    project_root=p["project_root"],
                    method="stored-key",
                    username=p["operator"],
                    cli_allowed=session.allows_origin("cli"),
                ),
            )
            with self.store.transaction() as db:
                ident = registry.begin_probe(
                    db,
                    p["id"],
                    revision=server["revision"],
                    actor=self.owner,
                    at=iso(self.store.clock()),
                )
                registry.finish_probe(
                    db, ident, snap, actor=self.owner, at=iso(self.store.clock())
                )
            self.event("verify.verified")
            self.save(
                next="done",
                uid=uid,
                changes=p["changes"],
                directory=report["directory"]["status"],
                **summary(report),
            )

    def save_trust(self):
        p = self.p
        if "host" not in p["changes"] or p["known"] != "missing":
            return
        self.event("host.started")
        self.guard()
        require(not self.host_path.exists())
        atomic_private(self.host_path, p["line"].encode())
        p["known"] = editor.digest(p["line"].encode())
        self.event("host.verified")

    def work(self, credentials):
        p = self.p
        source = dict(id=editor.digest(str(self.path).encode()), path=str(self.path))
        with (
            changing(self.store.path, p["id"], self.related(p["changes"]))
            if self.apply and "server" in p["changes"]
            else nullcontext(),
            editor.source_lock(self.store, self.path),
            editor.source_lock(self.store, self.host_path),
        ):
            editor.Definitions(None, self.store, None, self.jobs).recover(source)
            self.guard()
            doc, rev = document(self.store)
            require(rev == self.revision)
            self.save()
            if not self.scan(doc):
                return
            if self.apply and p["reuse"]:
                self.save_trust()
            if not p["reuse"]:
                self.event("operator.started")
                doc = self.bootstrap(doc, (credentials or {}).get("bastion_password"))
                if not self.apply and not p["reuse"]:
                    return
                self.report.update(reuse=p["reuse"], login=p["login"])
            elif p.get("recovered"):
                doc = add_profile(doc, p, p["credential"])
            if self.apply and p.get("sync_profile"):
                with self.store.read_snapshot() as db:
                    plan_profile(db, doc, p)
                doc = synchronized(doc, p)
            self.finish(doc)


def summary(report):
    return dict(
        preparation=report["preparation"],
        daemon=report["daemon"],
        launch=report["launch_access"],
        installation=report["installation"]["state"],
        guide=report["installation"]["guide"],
        docker=report["docker"]["status"],
        containerlab=report["containerlab"]["status"],
    )


def execute(jobs, folder, payload, check, credentials):
    from .offline_analysis import publish

    attempt = Attempt(jobs, payload, check)
    try:
        attempt.work(credentials)
    except (ssh.BastionError, registry.ServerError, WebUIError) as exc:
        attempt.save(message=str(exc)[:500])
        raise WebUIError(exc.code, str(exc), 409) from exc
    atomic_private(folder / "setup.json", json.dumps(attempt.report).encode())
    return publish(
        folder,
        payload,
        check,
        "setup.json",
        "",
        dict(setup_stage="onboard", created=attempt.apply),
        archive=False,
    )
