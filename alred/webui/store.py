"""SQLite accounts, sessions, audit and read-only inherited scope resolution."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import string
import stat
import threading
import time
import unicodedata

from .ai_store import SCHEMA as AI_SCHEMA
from .job_schema import SCHEMA as JOB_SCHEMA
from .syslog import SCHEMA as SYSLOG_SCHEMA
from .audit_usage import SCHEMA as AUDIT_USAGE_SCHEMA

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError

from .config import WebUIError, atomic_private, private_directory, read_private

HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)
DAY = 86400
REGISTRY_SCHEMA = """CREATE TABLE project_registry (scope_id TEXT PRIMARY KEY REFERENCES scopes(id), root TEXT UNIQUE NOT NULL, environment TEXT NOT NULL, created REAL NOT NULL)"""
BINDING_SCHEMA = """CREATE TABLE inventory_scopes (project_id TEXT NOT NULL REFERENCES scopes(id), kind TEXT NOT NULL, external_key TEXT NOT NULL, scope_id TEXT UNIQUE NOT NULL REFERENCES scopes(id), PRIMARY KEY(project_id,kind,external_key))"""
IDENTITY_SCHEMA = """CREATE TABLE project_identities (scope_id TEXT PRIMARY KEY REFERENCES project_registry(scope_id), metadata_id TEXT UNIQUE NOT NULL)"""
SCHEMA = (
    """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    initial_admin INTEGER NOT NULL DEFAULT 0, system_admin INTEGER NOT NULL DEFAULT 0,
    must_change INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL, last_login REAL, lock_until REAL NOT NULL DEFAULT 0,
    dormant INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 1, dormant_grace_until REAL NOT NULL DEFAULT 0,
    temporary_analysis INTEGER NOT NULL DEFAULT 0);
CREATE TABLE password_history (id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), hash TEXT NOT NULL);
CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, user_id TEXT NOT NULL REFERENCES users(id),
    authenticated REAL NOT NULL, activity REAL NOT NULL, version INTEGER NOT NULL, restricted INTEGER NOT NULL);
CREATE TABLE failures (id INTEGER PRIMARY KEY, user_id TEXT, username TEXT NOT NULL, ip TEXT NOT NULL, at REAL NOT NULL,
    account_cleared INTEGER NOT NULL DEFAULT 0, ip_cleared INTEGER NOT NULL DEFAULT 0);
CREATE INDEX failures_at ON failures(at);
CREATE TABLE ip_locks (ip TEXT PRIMARY KEY, until_at REAL NOT NULL);
CREATE TABLE auth_requests (at REAL NOT NULL);
CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT, action TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE scopes (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('project','infrastructure','fabric','dci','rs')),
    parent TEXT REFERENCES scopes(id), revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE grants (user_id TEXT NOT NULL REFERENCES users(id), scope_id TEXT NOT NULL REFERENCES scopes(id),
    role TEXT NOT NULL CHECK(role IN ('owner','administrator','editor','viewer','browser')), PRIMARY KEY(user_id,scope_id,role));
CREATE TABLE dci_members (dci_id TEXT NOT NULL REFERENCES scopes(id), member_id TEXT NOT NULL REFERENCES scopes(id), PRIMARY KEY(dci_id,member_id));
"""
    + REGISTRY_SCHEMA
    + ";"
    + BINDING_SCHEMA
    + ";"
    + IDENTITY_SCHEMA
    + ";"
    + ";".join(SYSLOG_SCHEMA)
    + ";"
    + JOB_SCHEMA
    + ";".join(AUDIT_USAGE_SCHEMA)
    + ";" + AI_SCHEMA
)


def username(value):
    value = value.lower()
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", value):
        raise WebUIError(
            "WEBUI_USERNAME_INVALID",
            "ユーザー名は英字から始まる英数字・._- の 1〜64 文字にしてください。",
            422,
        )
    return value


def password_policy(value):
    if not 15 <= len(value) <= 128 or any(
        unicodedata.category(c).startswith("C") for c in value
    ):
        raise WebUIError(
            "WEBUI_PASSWORD_POLICY",
            "パスワードは制御文字を含まない 15〜128 文字にしてください。",
            422,
        )
    if not all(
        any(c in allowed for c in value)
        for allowed in (
            string.ascii_uppercase,
            string.ascii_lowercase,
            string.digits,
            string.punctuation,
        )
    ):
        raise WebUIError(
            "WEBUI_PASSWORD_POLICY",
            "英大文字・英小文字・数字・記号をそれぞれ含めてください。",
            422,
        )
    blocked = {
        v.casefold()
        for v in (Path(__file__).parent / "data/password-denylist.txt")
        .read_text()
        .splitlines()
        if v and not v.startswith("#")
    }
    if value.casefold() in blocked:
        raise WebUIError(
            "WEBUI_PASSWORD_POLICY",
            "このパスワードは使用できません。別の値を指定してください。",
            422,
        )


def verify(encoded, value):
    try:
        return HASHER.verify(encoded, value)
    except VerifyMismatchError:
        return False


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def iso(value):
    return (
        datetime.fromtimestamp(value, timezone.utc).isoformat()
        if value is not None
        else None
    )


def _recent_activity(session, now):
    # Match the browser's trusted-input notification interval.
    return 0 <= now - session["activity"] < 30


def _thread_cpu():
    try:
        return time.thread_time()
    except (AttributeError, OSError):
        return None


class Store:
    def __init__(self, state: Path, clock=time.time):
        self.state, self.path, self.clock = state, state / "accounts.sqlite3", clock
        self.hash_slots = threading.BoundedSemaphore(2)
        self.mcp_audit_lock = threading.Lock()
        self.dummy_hash = HASHER.hash(secrets.token_urlsafe(32))
        self.maintenance_at = 0

    @contextmanager
    def read_connection(self):
        """Release the SQLite reader between queries, including during file I/O."""
        from .shutdown import poll_checkpoint

        poll_checkpoint()
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            connection.row_factory = sqlite3.Row
            yield connection
        finally:
            connection.close()

    @contextmanager
    def read_snapshot(self):
        """Consistent account and job reads without claiming the SQLite writer."""
        with self.read_connection() as connection:
            connection.execute("BEGIN")
            yield connection

    @contextmanager
    def transaction(self, component="store", *, timeout=5):
        from .storage_error import transaction_diagnostic
        began = time.monotonic()
        acquired = ending = cpu_start = None
        outcome, code = "begin_failed", None
        connection = None
        try:
            connection = sqlite3.connect(self.path, timeout=timeout)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            acquired = time.monotonic()
            outcome = "rollback"
            try:
                yield connection
            except BaseException as exc:
                ending = time.monotonic()
                cpu_start = _thread_cpu()
                code = getattr(exc, "sqlite_errorcode", None)
                try:
                    connection.rollback()
                except sqlite3.Error as rollback_error:
                    outcome = "rollback_failed"
                    code = getattr(rollback_error, "sqlite_errorcode", code)
                raise
            else:
                ending = time.monotonic()
                cpu_start = _thread_cpu()
                outcome = "commit_failed"
                connection.commit()
                outcome = "commit"
        except BaseException as exc:
            code = getattr(exc, "sqlite_errorcode", code)
            raise
        finally:
            closing = time.monotonic()
            cpu_end = _thread_cpu()
            finish_cpu = None if cpu_start is None or cpu_end is None else cpu_end - cpu_start
            try:
                changes = connection.total_changes if acquired is not None else None
            except (sqlite3.Error, AttributeError):
                changes = None
            try:
                if connection is not None:
                    connection.close()
            finally:
                finished = time.monotonic()
                transaction_diagnostic(component, began, acquired, finished, outcome, code, ending, closing, finish_cpu, changes)

    def initialized(self):
        marker = self.state / "initialized.json"
        exists = self.path.exists() or self.path.is_symlink()
        if marker.exists() and not exists:
            raise WebUIError(
                "WEBUI_DB_MISSING",
                "初期化済み DB が欠損しています。バックアップから復旧してください。",
            )
        if not exists:
            return False
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or self.path.is_symlink():
            raise WebUIError("WEBUI_DB_INVALID", "DB は regular file にしてください。")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise WebUIError(
                "WEBUI_PERMISSIONS", "DB の所有者・権限を確認してください。"
            )
        try:
            with self.transaction() as db:
                metadata = dict(db.execute("SELECT key,value FROM metadata"))
                if (
                    metadata.get("schema_version")
                    not in {"1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13"}
                    or not db.execute(
                        "SELECT 1 FROM users WHERE initial_admin=1"
                    ).fetchone()
                    or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                ):
                    raise ValueError()
            version = int(metadata["schema_version"])
            expected = {
                "schema_version": version,
                "database_id": metadata["database_id"],
            }
            marker_data = json.loads(read_private(marker)) if marker.exists() else None
            if (
                marker_data is not None
                and marker_data != expected
                and not (
                    any(
                        marker_data == {**expected, "schema_version": old}
                        for old in range(1, version)
                    )
                )
            ):
                raise ValueError()
            if version == 1:
                self._migrate_schema_one()
                version = 2
            if version == 2:
                self._migrate_schema_two()
                version = 3
            if version == 3:
                self._migrate_schema_three()
                version = 4
            if version == 4:
                self._migrate_schema_four()
                version = 5
            if version == 5:
                self._migrate_schema_five()
                version = 6
            if version == 6:
                self._migrate_schema_six()
                version = 7
            if version == 7:
                self._migrate_schema_seven()
                version = 8
            if version == 8:
                self._migrate_schema_eight()
                version = 9
            if version == 9:
                self._migrate_schema_nine()
                version = 10
            if version == 10:
                self._migrate_schema_ten()
                version = 11
            if version == 11:
                self._migrate_schema_eleven()
                version = 12
            from . import exception_store
            if version == 12:
                self._backup_schema(12)
                with self.transaction() as db:
                    if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0] != "12":
                        raise ValueError("Schema changed during migration")
                    exception_store.install(db)
                    db.execute("UPDATE metadata SET value='13' WHERE key='schema_version'")
                    self.audit(db, None, "schema.migrate", "success", "12->13")
            else:
                with self.transaction() as db:
                    exception_store.validate(db)
            expected["schema_version"] = 13
            if marker_data != expected:
                atomic_private(marker, json.dumps(expected).encode())
        except (sqlite3.Error, ValueError, KeyError) as exc:
            raise WebUIError(
                "WEBUI_DB_INVALID",
                "認証 DB の検証に失敗しました。初期化をやり直さず復旧してください。",
            ) from exc
        return True

    def _backup_schema(self, version):
        """Called under startup StateLock; retain a private pre-migration DB."""
        from .audit_usage import require_capacity

        require_capacity(self, additional_bytes=2 * self.path.stat().st_size)
        folder = self.state / "schema-backups"
        private_directory(folder)
        backup = folder / (f"schema-{version}-" + secrets.token_hex(8) + ".sqlite3")
        fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        source = sqlite3.connect(self.path)
        destination = sqlite3.connect(backup)
        try:
            source.backup(destination)
            if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Invalid migration backup")
        finally:
            destination.close()
            source.close()
        with backup.open("rb") as saved:
            os.fsync(saved.fileno())
        if os.name == "posix":
            directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    def _migrate_schema_one(self):
        self._backup_schema(1)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "1"
            ):
                raise ValueError("Schema changed during migration")
            for statement in (
                "ALTER TABLE users ADD COLUMN revision INTEGER NOT NULL DEFAULT 1",
                "ALTER TABLE users ADD COLUMN dormant_grace_until REAL NOT NULL DEFAULT 0",
                "ALTER TABLE failures ADD COLUMN account_cleared INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE failures ADD COLUMN ip_cleared INTEGER NOT NULL DEFAULT 0",
            ):
                db.execute(statement)
            db.execute("UPDATE metadata SET value='2' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "1->2")

    def _migrate_schema_two(self):
        self._backup_schema(2)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "2"
            ):
                raise ValueError("Schema changed during migration")
            db.execute(REGISTRY_SCHEMA)
            db.execute("UPDATE metadata SET value='3' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "2->3")

    def _migrate_schema_three(self):
        self._backup_schema(3)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "3"
            ):
                raise ValueError("Schema changed during migration")
            db.execute(BINDING_SCHEMA)
            db.execute("UPDATE metadata SET value='4' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "3->4")

    def _migrate_schema_four(self):
        self._backup_schema(4)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "4"
            ):
                raise ValueError("Schema changed during migration")
            db.execute(IDENTITY_SCHEMA)
            used = {
                r[0]
                for r in db.execute("SELECT DISTINCT project_id FROM inventory_scopes")
            }
            for row in db.execute(
                "SELECT detail FROM audit WHERE outcome='success' AND action IN ('project.initialize','project.plan','project.publish','project.sync')"
            ):
                detail = json.loads(row[0])
                if detail.get("project_id"):
                    used.add(detail["project_id"])
            for ident in used:
                db.execute(
                    "INSERT INTO project_identities SELECT scope_id,scope_id FROM project_registry WHERE scope_id=?",
                    (ident,),
                )
            db.execute("UPDATE metadata SET value='5' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "4->5")

    def _migrate_schema_five(self):
        self._backup_schema(5)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "5"
            ):
                raise ValueError("Schema changed during migration")
            db.execute(
                "CREATE TABLE audit_v6 (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT, action TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL)"
            )
            db.execute("INSERT INTO audit_v6 SELECT * FROM audit")
            db.execute("DROP TABLE audit")
            db.execute("ALTER TABLE audit_v6 RENAME TO audit")
            for statement in SYSLOG_SCHEMA:
                db.execute(statement)
            db.execute("UPDATE metadata SET value='6' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "5->6")

    def _migrate_schema_six(self):
        self._backup_schema(6)
        from .audit_usage import initialize

        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "6"
            ):
                raise ValueError("Schema changed during migration")
            # Derived counters are rebuilt atomically, including interrupted test fixtures.
            for name in ("audit_usage_insert", "audit_usage_delete"):
                db.execute(f"DROP TRIGGER IF EXISTS {name}")
            for name in ("audit_totals", "audit_daily"):
                db.execute(f"DROP TABLE IF EXISTS {name}")
            for statement in AUDIT_USAGE_SCHEMA:
                db.execute(statement)
            initialize(db, self.clock())
            db.execute("UPDATE metadata SET value='7' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "6->7")

    def _migrate_schema_seven(self):
        self._backup_schema(7)
        with self.transaction() as db:
            if (
                db.execute(
                    "SELECT value FROM metadata WHERE key='schema_version'"
                ).fetchone()[0]
                != "7"
            ):
                raise ValueError("Schema changed during migration")
            for statement in JOB_SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute("UPDATE metadata SET value='8' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "7->8")

    def _migrate_schema_eight(self):
        self._backup_schema(8)
        with self.transaction() as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0] != "8":
                raise ValueError("Schema changed during migration")
            columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
            if "temporary_analysis" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN temporary_analysis INTEGER NOT NULL DEFAULT 0")
            columns = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            db.execute("ALTER TABLE jobs RENAME TO jobs_v8")
            for name in ("jobs_state", "temporary_request", "job_expiry"):
                db.execute(f"DROP INDEX IF EXISTS {name}")
            for statement in JOB_SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            # An original v8 table lacks retention columns. Earlier upgrade
            # steps may also have initialized the full table from JOB_SCHEMA.
            target = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            if columns == target:
                db.execute("""INSERT INTO jobs(rowid,id,actor,project,request_key,request_hash,payload,state,revision,created,updated,claim_hash,manager,worker,result,error,expires_at,purge_pending,purged_at)
                              SELECT rowid,id,actor,project,request_key,request_hash,payload,state,revision,created,updated,claim_hash,manager,worker,result,error,expires_at,purge_pending,purged_at FROM jobs_v8""")
            elif columns == target[:target.index("expires_at")]:
                db.execute("""INSERT INTO jobs(rowid,id,actor,project,request_key,request_hash,payload,state,revision,created,updated,claim_hash,manager,worker,result,error)
                              SELECT rowid,id,actor,project,request_key,request_hash,payload,state,revision,created,updated,claim_hash,manager,worker,result,error FROM jobs_v8""")
            else:
                raise ValueError("Unexpected schema 8 jobs columns")
            db.execute("DROP TABLE jobs_v8")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid migrated reference")
            db.execute("UPDATE metadata SET value='9' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "8->9")

    def _migrate_schema_nine(self):
        self._backup_schema(9)
        from .role_policy import default_policy
        with self.transaction() as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0] != '9':
                raise ValueError("Schema changed during migration")
            db.execute("CREATE TABLE grants_v10 (user_id TEXT NOT NULL REFERENCES users(id), scope_id TEXT NOT NULL REFERENCES scopes(id), role TEXT NOT NULL CHECK(role IN ('owner','administrator','editor','viewer','browser')), PRIMARY KEY(user_id,scope_id,role))")
            db.execute("INSERT INTO grants_v10 SELECT * FROM grants")
            db.execute("DROP TABLE grants")
            db.execute("ALTER TABLE grants_v10 RENAME TO grants")
            legacy_permissions = {'collect', 'inventory_write', 'plan', 'approve', 'configure', 'secret_read', 'secret_export', 'evidence_import'}
            for project, in db.execute("SELECT id FROM scopes WHERE kind='project'").fetchall():
                key = 'role_policy:' + project
                row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
                policy = json.loads(row[0]) if row else {role: sorted({'collect'} if role == 'viewer' else set() if role == 'browser' else legacy_permissions) for role in ('owner','editor','viewer','browser')}
                policy['administrator'] = default_policy()['administrator']
                policy['owner'] = sorted(set(policy['owner']) | {'accept_health_fail', 'allocation_manage', 'iam_manage', 'work_policy_manage'})
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, json.dumps(policy)))
            db.execute("UPDATE metadata SET value='10' WHERE key='schema_version'")
            self.audit(db, None, 'schema.migrate', 'success', '9->10')

    def _migrate_schema_ten(self):
        self._backup_schema(10)
        with self.transaction() as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0] != "10":
                raise ValueError("Schema changed during migration")
            from .ai_store import migrate
            migrate(db)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid AI migration")
            db.execute("UPDATE metadata SET value='11' WHERE key='schema_version'")
            self.audit(db,None,"schema.migrate","success","10->11")

    def _migrate_schema_eleven(self):
        from .ai_store import migrate_management

        self._backup_schema(11)
        with self.transaction() as db:
            if db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()[0] != "11":
                raise ValueError("Schema changed during migration")
            migrate_management(db)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid AI management migration")
            db.execute("UPDATE metadata SET value='12' WHERE key='schema_version'")
            self.audit(db, None, "schema.migrate", "success", "11->12")

    def initialize(self, password):
        password_policy(password)
        encoded = HASHER.hash(password)
        private_directory(self.state)
        from .audit_usage import require_capacity

        require_capacity(self)
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        db = sqlite3.connect(self.path)
        identity = secrets.token_hex(16)
        try:
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA)
            from . import exception_store
            exception_store.install(db)
            db.executemany(
                "INSERT INTO metadata VALUES (?,?)",
                [
                    ("schema_version", "13"),
                    ("database_id", identity),
                    ("ai_auto_save", "1"),
                    ("ai_history_limits", '{"days":30,"questions":500,"mib":100}'),
                    ("csrf_key", secrets.token_hex(32)),
                ],
            )
            now = self.clock()
            from .audit_usage import initialize

            initialize(db, now)
            db.execute(
                "INSERT INTO users(id,username,password_hash,initial_admin,system_admin,must_change,created) VALUES (?,?,?,1,1,0,?)",
                (secrets.token_hex(16), "admin", encoded, now),
            )
            self.audit(db, "admin", "account.initialize", "success")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        atomic_private(
            self.state / "initialized.json",
            json.dumps({"schema_version": 13, "database_id": identity}).encode(),
        )

    def audit(self, db, actor, action, outcome, detail=""):
        from .audit_usage import guard_audit

        guard_audit(self, db, detail)
        cursor = db.execute(
            "INSERT INTO audit(at,actor,action,outcome,detail) VALUES (?,?,?,?,?)",
            (self.clock(), actor, action, outcome, detail),
        )
        from .syslog import enqueue

        enqueue(db, cursor.lastrowid)

    def maintain(self, db):
        now = self.clock()
        if now - self.maintenance_at >= 3600:
            from .audit_settings import maintain

            from .ai_usage import cleanup

            more = maintain(self, db)
            more = cleanup(db, now) or more
            db.execute("DELETE FROM failures WHERE at<=?", (now - 3600,))
            db.execute("DELETE FROM auth_requests WHERE at<=?", (now - 60,))
            return more
        return False

    def maintenance(self, *, startup=False):
        with self.transaction("startup_maintenance" if startup else "maintenance") as db:
            more = self.maintain(db)
            now = self.clock()
            db.execute(
                "DELETE FROM sessions WHERE activity<=? OR authenticated<=? OR (restricted=1 AND authenticated<=?)",
                (now - 3600, now - DAY, now - 600),
            )
        # Advance only after the complete maintenance transaction commits.
        self.maintenance_at = 0 if more else now
        return more

    def csrf_key(self):
        with self.read_snapshot() as db:
            return bytes.fromhex(
                db.execute(
                    "SELECT value FROM metadata WHERE key='csrf_key'"
                ).fetchone()[0]
            )

    def csrf(self, token):
        return hmac.new(
            self.csrf_key(), ("csrf:" + token).encode(), hashlib.sha256
        ).hexdigest()

    def login_challenge(self):
        body = str(int(self.clock())) + "." + secrets.token_urlsafe(24)
        cookie = (
            body
            + "."
            + hmac.new(self.csrf_key(), body.encode(), hashlib.sha256).hexdigest()
        )
        return cookie, self.csrf(cookie)

    def check_challenge(self, cookie, csrf):
        try:
            timestamp, nonce, signature = cookie.split(".")
            valid = 0 <= self.clock() - int(timestamp) < 600 and len(nonce) == 32
            expected = hmac.new(
                self.csrf_key(), (timestamp + "." + nonce).encode(), hashlib.sha256
            ).hexdigest()
            return (
                valid
                and hmac.compare_digest(expected, signature)
                and hmac.compare_digest(self.csrf(cookie), csrf)
            )
        except (ValueError, AttributeError):
            return False

    @contextmanager
    def hashing(self):
        if not self.hash_slots.acquire(blocking=False):
            raise WebUIError(
                "WEBUI_AUTH_BUSY",
                "認証処理が混み合っています。時間をおいて再試行してください。",
                429,
            )
        try:
            yield
        finally:
            self.hash_slots.release()

    def is_dormant(self, user):
        return bool(
            user["dormant"]
            or (
                not user["initial_admin"]
                and self.clock() >= (user["last_login"] or user["created"]) + 90 * DAY
                and self.clock() >= user["dormant_grace_until"]
            )
        )

    def authenticate(self, db, name, password, ip):
        now = self.clock()
        db.execute("DELETE FROM failures WHERE at<=?", (now - 3600,))
        db.execute("DELETE FROM auth_requests WHERE at<=?", (now - 60,))
        if db.execute("SELECT count(*) FROM auth_requests").fetchone()[0] >= 30:
            if not db.execute(
                "SELECT 1 FROM audit WHERE action='login' AND outcome='rate_limited' AND at>? LIMIT 1",
                (now - 60,),
            ).fetchone():
                self.audit(db, None, "login", "rate_limited")
            return None
        db.execute("INSERT INTO auth_requests VALUES (?)", (now,))
        user = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        lock = db.execute("SELECT until_at FROM ip_locks WHERE ip=?", (ip,)).fetchone()
        if lock and lock[0] <= now:
            db.execute(
                "UPDATE failures SET ip_cleared=1 WHERE ip=? AND at<=?", (ip, lock[0])
            )
            db.execute("DELETE FROM ip_locks WHERE ip=?", (ip,))
            lock = None
        if user and self.is_dormant(user):
            db.execute(
                "UPDATE users SET dormant=1,revision=revision+1 WHERE id=? AND dormant=0",
                (user["id"],),
            )
            db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            user = db.execute(
                "SELECT * FROM users WHERE id=?", (user["id"],)
            ).fetchone()
        if (
            lock
            or user
            and (not user["enabled"] or user["dormant"] or user["lock_until"] > now)
        ):
            self.audit(db, user["id"] if user else None, "login", "restricted", ip)
            return None
        valid = verify(user["password_hash"] if user else self.dummy_hash, password)
        if not valid or not user:
            db.execute(
                "INSERT INTO failures(user_id,username,ip,at) VALUES (?,?,?,?)",
                (user["id"] if user else None, name, ip, now),
            )
            if (
                user
                and db.execute(
                    "SELECT count(*) FROM failures WHERE user_id=? AND at>? AND account_cleared=0",
                    (user["id"], now - 900),
                ).fetchone()[0]
                >= 5
            ):
                db.execute(
                    "UPDATE users SET lock_until=?,revision=revision+1 WHERE id=?",
                    (now + 1800, user["id"]),
                )
            count, distinct = db.execute(
                "SELECT count(*),count(DISTINCT username) FROM failures WHERE ip=? AND at>? AND ip_cleared=0",
                (ip, now - 3600),
            ).fetchone()
            if count >= 5 and distinct >= 2:
                db.execute(
                    "INSERT INTO ip_locks VALUES (?,?) ON CONFLICT(ip) DO UPDATE SET until_at=excluded.until_at",
                    (ip, now + 3600),
                )
            self.audit(db, user["id"] if user else None, "login", "failed", ip)
            return None
        return user

    def new_session(self, db, user):
        token = secrets.token_urlsafe(32)
        now = self.clock()
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
            (
                token_hash(token),
                secrets.token_hex(16),
                user["id"],
                now,
                now,
                user["version"],
                user["must_change"],
            ),
        )
        if not user["must_change"]:
            db.execute(
                "UPDATE users SET last_login=?,dormant_grace_until=0,revision=revision+1 WHERE id=?",
                (now, user["id"]),
            )
        return token

    def login(self, name, password, ip):
        with self.hashing(), self.transaction("login") as db:
            user = self.authenticate(db, username(name), password, ip)
            if user:
                token = self.new_session(db, user)
                self.audit(
                    db,
                    user["id"],
                    "login",
                    "password_change_required" if user["must_change"] else "success",
                    ip,
                )
            else:
                token = None
        if not token:
            raise WebUIError(
                "WEBUI_LOGIN_FAILED",
                "ログインできません。入力内容を確認するか、管理者へお問い合わせください。",
                401,
            )
        return token

    def _session(self, db, token, restricted=False, activity=False, *, readonly=False):
        """Validate against the same transaction as the caller's protected operation."""
        if not token or len(token) > 128:
            return None, WebUIError(
                "WEBUI_LOGIN_REQUIRED", "ログインしてください。", 401
            )
        failure = None
        s = db.execute(
            "SELECT s.*,u.username,u.system_admin,u.temporary_analysis,u.must_change,u.enabled,u.dormant,u.initial_admin,u.last_login,u.created,u.dormant_grace_until,u.version AS account_version FROM sessions s JOIN users u ON u.id=s.user_id WHERE token_hash=?",
            (token_hash(token),),
        ).fetchone()
        if not s:
            failure = WebUIError("WEBUI_LOGIN_REQUIRED", "ログインしてください。", 401)
        else:
            now = self.clock()
            dormant = self.is_dormant(s)
            timeout = now >= s["activity"] + 3600 or now >= s["authenticated"] + (
                600 if s["restricted"] else DAY
            )
            if (
                not s["enabled"]
                or s["dormant"]
                or dormant
                or s["version"] != s["account_version"]
                or timeout
            ):
                if dormant and not readonly:
                    db.execute(
                        "UPDATE users SET dormant=1,revision=revision+1 WHERE id=? AND dormant=0",
                        (s["user_id"],),
                    )
                    db.execute("DELETE FROM sessions WHERE user_id=?", (s["user_id"],))
                elif not readonly:
                    db.execute(
                        "DELETE FROM sessions WHERE token_hash=?",
                        (token_hash(token),),
                    )
                if not readonly:
                    self.audit(db, s["user_id"], "session.expired", "success")
                failure = WebUIError(
                    "WEBUI_SESSION_EXPIRED", "再度ログインしてください。", 401
                )
            elif s["restricted"] and not restricted:
                failure = WebUIError(
                    "WEBUI_PASSWORD_CHANGE_REQUIRED",
                    "先にパスワードを変更してください。",
                    403,
                )
            elif activity and not readonly:
                self._touch_session(db, token, now)
        return (dict(s) if s else None), failure

    @staticmethod
    def _touch_session(db, token, now):
        db.execute("UPDATE sessions SET activity=? WHERE token_hash=?", (now, token_hash(token)))

    def session(self, token, restricted=False, activity=False):
        if not activity:
            with self.read_snapshot() as db:
                result, failure = self._session(db, token, restricted, readonly=True)
            if not failure:
                return result
            if failure.code != "WEBUI_SESSION_EXPIRED":
                raise failure
            # Revalidate expiry under the writer before revoking and auditing.
        with self.transaction("activity" if activity else "store") as db:
            result, failure = self._session(db, token, restricted, activity)
        if failure:
            raise failure
        return result

    def record_activity(self, token, session):
        """Called after the request's session and CSRF checks."""
        if _recent_activity(session, self.clock()):
            return session
        # Another tab may have advanced the timestamp while waiting for the writer.
        with self.transaction("activity") as db:
            current, failure = self._session(db, token, restricted=True)
            if not failure:
                now = self.clock()
                if not _recent_activity(current, now):
                    self._touch_session(db, token, now)
        if failure:
            raise failure
        return self.session(token, restricted=True)

    def logout(self, token):
        with self.transaction() as db:
            session = db.execute(
                "SELECT user_id FROM sessions WHERE token_hash=?", (token_hash(token),)
            ).fetchone()
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
            if session:
                self.audit(db, session[0], "logout", "success")

    def change_password(self, token, current, new, confirm, ip):
        session = self.session(token, restricted=True)
        if new != confirm:
            raise WebUIError(
                "WEBUI_PASSWORD_CONFIRM", "新しいパスワードが一致しません。", 422
            )
        password_policy(new)
        failure = None
        new_token = None
        with self.hashing(), self.transaction("password") as db:
            user = self.authenticate(db, session["username"], current, ip)
            if not user:
                failure = WebUIError("WEBUI_LOGIN_FAILED", "本人確認できません。", 401)
            elif user["version"] != session["version"]:
                failure = WebUIError(
                    "WEBUI_CONFLICT",
                    "アカウントが更新されています。再度ログインしてください。",
                    409,
                )
            elif self._password_reused(db, user, new):
                failure = WebUIError(
                    "WEBUI_PASSWORD_REUSED",
                    "現在または直前 5 世代のパスワードは再利用できません。",
                    422,
                )
            else:
                self._set_password(db, user, new, must_change=False)
                user = db.execute(
                    "SELECT * FROM users WHERE id=?", (user["id"],)
                ).fetchone()
                new_token = self.new_session(db, user)
                self.audit(db, user["id"], "password.change", "success")
        if failure:
            raise failure
        return new_token

    def _password_reused(self, db, user, value):
        hashes = [
            user["password_hash"],
            *[
                r[0]
                for r in db.execute(
                    "SELECT hash FROM password_history WHERE user_id=? ORDER BY id DESC LIMIT 5",
                    (user["id"],),
                )
            ],
        ]
        return any(verify(encoded, value) for encoded in hashes)

    def _set_password(self, db, user, value, must_change):
        db.execute(
            "INSERT INTO password_history(user_id,hash) VALUES (?,?)",
            (user["id"], user["password_hash"]),
        )
        db.execute(
            "DELETE FROM password_history WHERE user_id=? AND id NOT IN (SELECT id FROM password_history WHERE user_id=? ORDER BY id DESC LIMIT 5)",
            (user["id"], user["id"]),
        )
        db.execute(
            "UPDATE users SET password_hash=?,must_change=?,version=version+1,revision=revision+1 WHERE id=?",
            (HASHER.hash(value), int(must_change), user["id"]),
        )
        db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))

    def _insert_user(self, db, actor, name, encoded, reason="", account_only=True):
        ident = secrets.token_hex(16)
        try:
            db.execute(
                "INSERT INTO users(id,username,password_hash,created) VALUES (?,?,?,?)",
                (ident, name, encoded, self.clock()),
            )
        except sqlite3.IntegrityError as exc:
            raise WebUIError(
                "WEBUI_USER_EXISTS", "ユーザー名は使用済みです。", 409
            ) from exc
        self.audit(
            db,
            actor,
            "account.create",
            "success",
            json.dumps(
                {
                    "target_id": ident,
                    "reason": reason,
                    "account_only": account_only,
                },
                ensure_ascii=False,
            ),
        )
        return ident

    def create_user(self, actor, name, password):
        """Internal bootstrap/fixture helper; never expose an actor string over HTTP."""
        name = username(name)
        password_policy(password)
        with self.hashing(), self.transaction() as db:
            return self._insert_user(db, actor, name, HASHER.hash(password))

    @contextmanager
    def administrator_snapshot(self, token, action):
        """Read as admin. Recheck denial or expiry before recording it."""
        with self.read_snapshot() as db:
            actor, failure = self._session(db, token, readonly=True)
            if not failure and actor["system_admin"]:
                yield db, actor
                return
        with self.transaction() as db:
            _, failure = self._administrator(db, token, action)
        if failure:
            raise failure
        raise WebUIError("WEBUI_CONFLICT", "権限が変更されました。再取得してください。", 409)

    def _administrator(self, db, token, action):
        session, failure = self._session(db, token)
        if failure:
            return None, failure
        if not session["system_admin"]:
            self.audit(db, session["user_id"], action, "denied")
            return None, WebUIError(
                "WEBUI_ADMIN_REQUIRED", "システム管理者だけが操作できます。", 403
            )
        return session, None

    def account_info(self, user):
        now = self.clock()
        dormant = self.is_dormant(user)
        statuses = []
        if not user["enabled"]:
            statuses.append("disabled")
        if dormant:
            statuses.append("dormant")
        if user["lock_until"] > now:
            statuses.append("locked")
        if user["must_change"]:
            statuses.append("password_change_required")
        return {
            "id": user["id"],
            "username": user["username"],
            "system_admin": bool(user["system_admin"]),
            "temporary_analysis": bool(user["system_admin"] or user["temporary_analysis"]),
            "revision": user["revision"],
            "dormant_grace_until": iso(user["dormant_grace_until"])
            if user["dormant_grace_until"] > now
            else None,
            "statuses": statuses or ["active"],
            "last_login_at": iso(user["last_login"]),
            "created_at": iso(user["created"]),
            "lock_until": iso(user["lock_until"]) if user["lock_until"] > now else None,
        }

    def list_accounts(self, token, query="", offset=0, limit=25):
        with self.transaction() as db:
            actor, failure = self._administrator(db, token, "account.list")
            result = None
            if not failure:
                total = db.execute(
                    "SELECT count(*) FROM users WHERE instr(username,?)>0",
                    (query.lower(),),
                ).fetchone()[0]
                rows = db.execute(
                    "SELECT id,username,system_admin,temporary_analysis,initial_admin,enabled,dormant,lock_until,must_change,last_login,created,revision,dormant_grace_until FROM users WHERE instr(username,?)>0 ORDER BY username,id LIMIT ? OFFSET ?",
                    (query.lower(), limit, offset),
                ).fetchall()
                result = {
                    "items": [self.account_info(row) for row in rows],
                    "total": total,
                    "offset": offset,
                    "limit": limit,
                    "server_time": iso(self.clock()),
                }
                self.audit(db, actor["user_id"], "account.list", "success")
        if failure:
            raise failure
        return result

    def create_account(self, token, name, temporary, confirm, current, reason, ip):
        failure = None
        result = None
        with self.hashing(), self.transaction() as db:
            actor, failure = self._administrator(db, token, "account.create")
            if not failure:
                try:
                    from .audit_usage import require_capacity

                    require_capacity(self)
                    name = username(name)
                    password_policy(temporary)
                    if temporary != confirm:
                        raise WebUIError(
                            "WEBUI_PASSWORD_CONFIRM",
                            "仮パスワードが一致しません。",
                            422,
                        )
                    if not reason.strip() or len(reason) > 500:
                        raise WebUIError(
                            "WEBUI_INPUT_INVALID", "作成理由を入力してください。", 422
                        )
                    if db.execute(
                        "SELECT 1 FROM users WHERE username=?", (name,)
                    ).fetchone():
                        raise WebUIError(
                            "WEBUI_USER_EXISTS", "ユーザー名は使用済みです。", 409
                        )
                except WebUIError as exc:
                    failure = exc
                if not failure:
                    verified = self.authenticate(db, actor["username"], current, ip)
                    if not verified:
                        failure = WebUIError(
                            "WEBUI_LOGIN_FAILED", "管理者の本人確認ができません。", 401
                        )
                if failure:
                    self.audit(
                        db, actor["user_id"], "account.create", "rejected", failure.code
                    )
                else:
                    ident = self._insert_user(
                        db,
                        actor["user_id"],
                        name,
                        HASHER.hash(temporary),
                        reason.strip(),
                    )
                    db.execute(
                        "DELETE FROM sessions WHERE token_hash=?", (token_hash(token),)
                    )
                    new_token = self.new_session(db, verified)
                    from .device_access import carry
                    carry(db, actor, new_token)
                    self.audit(
                        db,
                        actor["user_id"],
                        "session.reauthenticate",
                        "success",
                        actor["id"],
                    )
                    created = db.execute(
                        "SELECT * FROM users WHERE id=?", (ident,)
                    ).fetchone()
                    result = (new_token, self.account_info(created))
        if failure:
            raise failure
        return result

    def _admin_mutation(
        self, token, current, reason, ip, action, operation, authorize=None
    ):
        from .storage_error import IMAGE_ACCEPT_COMPONENTS

        failure, result = None, None
        with self.hashing(), self.transaction(IMAGE_ACCEPT_COMPONENTS.get(action, "store")) as db:
            actor, failure = (authorize or self._administrator)(db, token, action)
            if not failure and (not reason.strip() or len(reason) > 500):
                failure = WebUIError(
                    "WEBUI_INPUT_INVALID", "変更理由を入力してください。", 422
                )
            if not failure:
                verified = self.authenticate(db, actor["username"], current, ip)
                if not verified:
                    failure = WebUIError(
                        "WEBUI_LOGIN_FAILED", "管理者の本人確認ができません。", 401
                    )
            if not failure:
                db.execute("SAVEPOINT mutation")
                try:
                    if action not in {"audit.settings.update", "job.artifact.purge", "storage.retention.cleanup.prepare"}:
                        from .audit_usage import require_capacity

                        require_capacity(self)
                    updated, detail = operation(db, actor)
                except WebUIError as exc:
                    db.execute("ROLLBACK TO mutation")
                    failure = exc
                db.execute("RELEASE mutation")
                if not failure:
                    self.audit(
                        db,
                        actor["user_id"],
                        action,
                        "success",
                        json.dumps(
                            {**detail, "reason": reason.strip()}, ensure_ascii=False
                        ),
                    )
                    db.execute(
                        "DELETE FROM sessions WHERE token_hash=?", (token_hash(token),)
                    )
                    new_token = self.new_session(db, verified)
                    from .device_access import carry
                    carry(db, actor, new_token)
                    self.audit(
                        db,
                        actor["user_id"],
                        "session.reauthenticate",
                        "success",
                        actor["id"],
                    )
                    result = new_token, updated
            if failure and actor:
                self.audit(db, actor["user_id"], action, "rejected", failure.code)
        if failure:
            raise failure
        return result

    def _available(self, user):
        return (
            user["enabled"]
            and not user["must_change"]
            and not self.is_dormant(user)
            and user["lock_until"] <= self.clock()
        )

    def _protect_last_owner(self, db, target, action):
        if not self._available(target):
            return
        if target["system_admin"] and not any(
            self._available(u)
            for u in db.execute(
                "SELECT * FROM users WHERE system_admin=1 AND id<>?", (target["id"],)
            )
        ):
            raise WebUIError(
                "WEBUI_LAST_ADMIN",
                "最後の利用可能なシステム管理者は変更できません。",
                409,
            )
        if action == "disable":
            for project in db.execute(
                "SELECT s.id FROM scopes s JOIN grants g ON g.scope_id=s.id WHERE g.user_id=? AND g.role='owner' AND s.kind='project'",
                (target["id"],),
            ):
                if not any(
                    self._available(u)
                    for u in db.execute(
                        "SELECT u.* FROM users u JOIN grants g ON g.user_id=u.id WHERE g.scope_id=? AND g.role='owner' AND u.id<>?",
                        (project[0], target["id"]),
                    )
                ):
                    raise WebUIError(
                        "WEBUI_LAST_OWNER",
                        "最後の利用可能な Project オーナーは無効化できません。先に別のオーナーを確保してください。",
                        409,
                    )

    def change_account(
        self,
        token,
        target_id,
        action,
        revision,
        current,
        reason,
        ip,
        temporary=None,
        confirm=None,
    ):
        def operation(db, actor):
            target = db.execute(
                "SELECT * FROM users WHERE id=?", (target_id,)
            ).fetchone()
            if not target:
                raise WebUIError(
                    "WEBUI_ACCOUNT_NOT_FOUND", "対象アカウントがありません。", 404
                )
            if target["revision"] != revision:
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "アカウントが更新されました。一覧を更新して再確認してください。",
                    409,
                )
            if (
                action in {"disable", "reset-password"}
                and target_id == actor["user_id"]
            ):
                raise WebUIError(
                    "WEBUI_SELF_CHANGE_DENIED",
                    "自身の無効化・仮パスワード再設定はできません。本人用のパスワード変更を使用してください。",
                    409,
                )
            if action != "reset-password" and (
                temporary is not None or confirm is not None
            ):
                raise WebUIError(
                    "WEBUI_INPUT_INVALID",
                    "この操作に仮パスワードは指定できません。",
                    422,
                )
            if action in {"disable", "reset-password"}:
                self._protect_last_owner(db, target, action)
            now = self.clock()
            if action in {"enable", "disable"}:
                enabled = int(action == "enable")
                if target["enabled"] == enabled:
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "既に指定された状態です。一覧を更新してください。",
                        409,
                    )
                db.execute(
                    "UPDATE users SET enabled=?,version=version+1,revision=revision+1 WHERE id=?",
                    (enabled, target_id),
                )
                db.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
            elif action in {"allow-temporary-analysis", "deny-temporary-analysis"}:
                if target["system_admin"]:
                    raise WebUIError("WEBUI_INPUT_INVALID", "システム管理者の一時解析は常に利用可能です。", 422)
                db.execute("UPDATE users SET temporary_analysis=?,revision=revision+1 WHERE id=?",
                           (int(action == "allow-temporary-analysis"), target_id))
            elif action == "unlock-login":
                if target["lock_until"] <= now:
                    raise WebUIError(
                        "WEBUI_CONFLICT", "認証失敗の制限は既に解除されています。", 409
                    )
                db.execute(
                    "UPDATE users SET lock_until=0,revision=revision+1 WHERE id=?",
                    (target_id,),
                )
                db.execute(
                    "UPDATE failures SET account_cleared=1 WHERE user_id=?",
                    (target_id,),
                )
            elif action == "unlock-dormant":
                if not self.is_dormant(target):
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "休眠状態ではありません。一覧を更新してください。",
                        409,
                    )
                db.execute(
                    "UPDATE users SET dormant=0,dormant_grace_until=?,revision=revision+1 WHERE id=?",
                    (now + DAY, target_id),
                )
                db.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
            elif action == "reset-password":
                if temporary is None or confirm is None or temporary != confirm:
                    raise WebUIError(
                        "WEBUI_PASSWORD_CONFIRM",
                        "仮パスワードと確認入力が一致しません。",
                        422,
                    )
                password_policy(temporary)
                if self._password_reused(db, target, temporary):
                    raise WebUIError(
                        "WEBUI_PASSWORD_REUSED",
                        "現在または直前 5 世代のパスワードは再利用できません。",
                        422,
                    )
                self._set_password(db, target, temporary, must_change=True)
            else:
                raise WebUIError("WEBUI_INPUT_INVALID", "未対応の操作です。", 422)
            updated = db.execute(
                "SELECT * FROM users WHERE id=?", (target_id,)
            ).fetchone()
            return self.account_info(updated), {
                "target_id": target_id,
                "previous_revision": revision,
                "revision": updated["revision"],
            }

        return self._admin_mutation(
            token, current, reason, ip, "account." + action, operation
        )

    def list_ip_locks(self, token, offset=0, limit=25):
        result = None
        with self.transaction() as db:
            actor, failure = self._administrator(db, token, "ip-lock.list")
            if not failure:
                now = self.clock()
                rows = db.execute(
                    "SELECT ip,until_at FROM ip_locks WHERE until_at>? ORDER BY ip LIMIT ? OFFSET ?",
                    (now, limit, offset),
                )
                result = {
                    "items": [
                        {
                            "ip": r["ip"],
                            "until_at": r["until_at"],
                            "expires_at": iso(r["until_at"]),
                        }
                        for r in rows
                    ],
                    "total": db.execute(
                        "SELECT count(*) FROM ip_locks WHERE until_at>?", (now,)
                    ).fetchone()[0],
                    "offset": offset,
                    "limit": limit,
                }
                self.audit(db, actor["user_id"], "ip-lock.list", "success")
        if failure:
            raise failure
        return result

    def release_ip_lock(self, token, address, until_at, current, reason, ip):
        def operation(db, actor):
            row = db.execute(
                "SELECT until_at FROM ip_locks WHERE ip=?", (address,)
            ).fetchone()
            if not row or row[0] != until_at or row[0] <= self.clock():
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "IP 制限が更新・満了しています。一覧を更新してください。",
                    409,
                )
            db.execute("DELETE FROM ip_locks WHERE ip=?", (address,))
            db.execute("UPDATE failures SET ip_cleared=1 WHERE ip=?", (address,))
            return {"ip": address, "released": True}, {
                "ip": address,
                "until_at": until_at,
            }

        return self._admin_mutation(
            token, current, reason, ip, "ip-lock.release", operation
        )

    def user_info(self, s):
        return {
            "id": s["user_id"],
            "username": s["username"],
            "system_admin": bool(s["system_admin"]),
            "temporary_analysis": bool(s["system_admin"] or s["temporary_analysis"]),
            "must_change_password": bool(s["must_change"]),
            "authenticated_at": iso(s["authenticated"]),
            "idle_expires_at": iso(s["activity"] + 3600),
            "expires_at": iso(s["authenticated"] + (600 if s["restricted"] else DAY)),
        }

    def scopes(self, user_id, *, db=None):
        """All DCI members are checked before restricting a list to the caller."""
        with self.read_snapshot() if db is None else nullcontext(db) as db:
            scopes = {r["id"]: dict(r) for r in db.execute("SELECT * FROM scopes")}
            grants = [
                dict(r)
                for r in db.execute("SELECT * FROM grants WHERE user_id=?", (user_id,))
            ]

            members = {
                k: [
                    r[0]
                    for r in db.execute(
                        "SELECT member_id FROM dci_members WHERE dci_id=?", (k,)
                    )
                ]
                for k, v in scopes.items()
                if v["kind"] == "dci"
            }
            from .project_dci import domain_current
            current_cache = {}
            current_domains = {k: domain_current(db, k, values, current_cache) for k, values in members.items()}

        from .iam import ancestors as lineage, roles_for

        def ancestors(ident):
            return set(lineage(scopes, ident))

        def roles(ident):
            return roles_for(scopes, grants, ident)

        visible = set()
        for ident, s in scopes.items():
            if s["kind"] == "dci":
                targets = members[ident]
                if (
                    not current_domains[ident]
                    or not targets
                    or not any(
                        scopes.get(m, {}).get("kind") == "fabric" for m in targets
                    )
                    or not all(
                        scopes.get(m, {}).get("kind") in {"fabric", "rs"} and roles(m)
                        for m in targets
                    )
                ):
                    continue
            elif not roles(ident):
                continue
            visible.add(ident)
        for ident in list(visible):
            visible.update(ancestors(ident))
        return [
            {
                **scopes[k],
                "roles": sorted(roles(k)),
                "navigation_only": not bool(roles(k)),
            }
            for k in sorted(visible)
        ]
