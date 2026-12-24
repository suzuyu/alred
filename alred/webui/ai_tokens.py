"""Independent per-registration bearer credentials. Secrets returned once."""

import hashlib
import json
import secrets
from dataclasses import replace
from .ai_subject import subject
from .ai_store import denied

TOOLS = ("scope_list", "health_list", "health_rows")
DAY = 86400


def allowed(s, tools):
    return all("tool:" + t in s.permits for t in tools)


def register(store, db, s, label, kind, tools, expires=None):
    if (
        s.channel != "mcp"
        or not label.strip()
        or len(label) > 64
        or not label.isprintable()
        or kind not in {"Codex", "Hermes", "other"}
        or not tools
        or len(set(tools)) != len(tools)
        or not set(tools) <= set(TOOLS)
        or not allowed(s, tools)
        or (expires is not None and expires <= store.clock())
    ):
        denied("AI_CLIENT_INVALID", 422)
    if db.execute(
        "SELECT 1 FROM ai_client WHERE subject=? AND label=?", (s.user, label)
    ).fetchone():
        denied("AI_DUPLICATE_CLIENT", 409)
    ident = secrets.token_hex(16)
    db.execute(
        "INSERT INTO ai_client(id,subject,project,scope,label,kind,tools,expires) VALUES(?,?,?,?,?,?,?,?)",
        (ident, s.user, s.project, s.scope, label, kind, json.dumps(tools), expires),
    )
    store.audit(db, s.user, "ai.client.register", "success", ident)
    return ident


def client(db, ident, user, revision):
    c = db.execute(
        "SELECT * FROM ai_client WHERE id=? AND subject=? AND revision=?",
        (ident, user, revision),
    ).fetchone()
    if not c:
        denied("AI_CLIENT_CHANGED", 409)
    return c


def enable(store, db, user, ident, revision, enabled):
    client(db, ident, user, revision)
    db.execute(
        "UPDATE ai_client SET enabled=?,revision=revision+1 WHERE id=?",
        (enabled, ident),
    )
    revoke(store, db, user, ident)
    store.audit(
        db,
        user,
        "ai.client.enable" if enabled else "ai.client.disable",
        "success",
        ident,
    )


def revoke(store, db, user, ident, token_id=None):
    cur = db.execute(
        "UPDATE ai_token SET revoked=? WHERE client=? AND revoked IS NULL AND (? IS NULL OR id=?) AND client IN (SELECT id FROM ai_client WHERE subject=?)",
        (store.clock(), ident, token_id, token_id, user),
    )
    if cur.rowcount:
        store.audit(db, user, "ai.token.revoke", "success", ident)


def digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def issue(jobs, db, user, ident, revision, kind, ttl, request_key, reason=""):
    c = client(db, ident, user, revision)
    s = subject(jobs, db, user, c["project"], c["scope"], "mcp")
    now = jobs.store.clock()
    cap = db.execute("SELECT pat_days FROM ai_settings").fetchone()[0]
    if (
        not c["enabled"]
        or not allowed(s, json.loads(c["tools"]))
        or kind not in ("short", "pat")
        or type(ttl) != int
        or (kind == "short" and ttl not in (3600, 28800, DAY))
        or (
            kind == "pat"
            and (
                ttl not in [x * DAY for x in (7, 30, 90, 180, 365)]
                or ttl > cap * DAY
                or ttl >= 90 * DAY
                and reason not in {"operations", "integration"}
            )
        )
        or s.expires is None
        or now + ttl > min(s.expires, c["expires"] or s.expires)
    ):
        denied("AI_TOKEN_LIFETIME", 422)
    if db.execute(
        "SELECT 1 FROM ai_token WHERE client=? AND request_key=?", (ident, request_key)
    ).fetchone():
        denied("AI_ALREADY_ISSUED", 409)
    revoke(jobs.store, db, user, ident)
    secret = secrets.token_urlsafe(32)
    tid = secrets.token_hex(16)
    db.execute(
        "INSERT INTO ai_token(id,client,digest,issued,expires,kind,binding,request_key) VALUES(?,?,?,?,?,?,?,?)",
        (tid, ident, digest(secret), now, now + ttl, kind, s.binding, request_key),
    )
    db.execute("UPDATE ai_client SET revision=revision+1 WHERE id=?", (ident,))
    jobs.store.audit(
        db,
        user,
        "ai.token.issue",
        "success",
        json.dumps([ident, tid, kind, ttl, reason if ttl >= 90 * DAY else ""]),
    )
    return dict(id=tid, token=secret, expires=now + ttl)


def authenticate(jobs, db, hashed):
    now = jobs.store.clock()
    row = db.execute(
        """SELECT c.*,t.id AS tid,t.binding FROM ai_token t JOIN ai_client c ON c.id=t.client
        JOIN ai_settings a ON a.id=1 WHERE t.digest=? AND c.enabled=1 AND t.revoked IS NULL AND t.expires>?
        AND (c.expires IS NULL OR c.expires>?) AND (t.kind='short' OR t.expires-t.issued<=a.pat_days*86400)""",
        (hashed, now, now),
    ).fetchone()
    if not row:
        denied("AI_TOKEN_INVALID", 401)
    s = subject(jobs, db, row["subject"], row["project"], row["scope"], "mcp")
    if s.binding != row["binding"] or not allowed(s, json.loads(row["tools"])):
        denied("AI_TOKEN_INVALID", 401)
    return replace(
        s,
        client=row["tid"],
        binding=digest(s.binding + row["tid"] + str(int(now // 600))),
    ), row
