"""Intersect current Web permissions, explicit delegation and destination policy."""

from dataclasses import dataclass, field
import hashlib
import json
from .ai_store import denied
from .backup_maintenance import active
from .iam import ancestors, roles_for
from .reference_access import controls


@dataclass(frozen=True)
class Subject:
    user: str
    project: str
    scope: str
    channel: str
    binding: str
    permits: frozenset[str]
    expires: float | None
    session: str = ""
    client: str = ""
    # Only the HMAC namespace of re-authorized, encrypted saved evidence.
    evidence_binding: str = field(default="", compare=False)


def grant_deadline(row, permissions):
    """A zero timestamp alone is never an unlimited grant (schema 12)."""
    expiry = row["expires"]
    if "non_expiring" not in permissions:
        if not 0 < expiry < 253402300800:
            denied()
        return expiry
    if (
        expiry != 0
        or not {"chat", "local"} <= permissions
        or permissions.intersection({"mcp", "cloud", "ai_mcp"})
        or any(p.startswith("tool:") for p in permissions)
        or not any(p.startswith("model:") for p in permissions)
    ):
        denied()
    return None


def capped_expiry(subject, limit):
    return limit if subject.expires is None else min(limit, subject.expires)


def subject(jobs, db, user, project, scope, channel, session=""):
    store = jobs.store
    now = store.clock()
    account = db.execute("SELECT * FROM users WHERE id=?", (user,)).fetchone()
    settings = db.execute("SELECT * FROM ai_settings").fetchone()
    grant = db.execute(
        "SELECT * FROM ai_policy WHERE subject=? AND project=? AND scope=?",
        (user, project, scope),
    ).fetchone()
    if not grant:
        denied()
    allowed = frozenset(json.loads(grant["permissions"]))
    expiry = grant_deadline(grant, allowed)
    if (
        channel not in {"chat", "mcp"}
        or not settings[channel]
        or not account
        or account["dormant"]
        or not store._available(account)
        or (expiry is not None and expiry <= now)
        or (expiry is None and channel != "chat")
        or active(store)
    ):
        denied()
    if channel == "chat":
        if not db.execute(
            "SELECT 1 FROM sessions WHERE id=? AND user_id=? AND version=? AND restricted=0 AND authenticated>? AND activity>?",
            (session, user, account["version"], now - 86400, now - 3600),
        ).fetchone():
            denied("AI_SESSION_EXPIRED", 401)
    scopes, grants = jobs.iam._graph(db, user)
    if (
        not {"ai_read", "ai_release", channel} <= allowed
        or channel == "mcp"
        and "ai_mcp" not in allowed
        or project not in ancestors(scopes, scope)
        or not roles_for(scopes, grants, scope)
        or scope not in {s["id"] for s in store.scopes(user, db=db)}
        or not db.execute(
            "SELECT 1 FROM project_identities WHERE scope_id=?", (project,)
        ).fetchone()
    ):
        denied()
    from .project_inventory import ProjectInventory
    from ..project import ProjectError

    inventory = ProjectInventory(jobs.iam)
    try:
        _, registered = inventory.registered(db, project)
        with registered.locked(readonly=True) as data:
            inventory.require_identity(db, project, {"project": registered.meta(data)})
    except (ProjectError, OSError):
        denied()
    stamp = (
        channel,
        session,
        account["version"],
        tuple(grant),
        settings["revision"] if channel == "chat" else None,
        controls(db, user),
    )
    return Subject(
        user,
        project,
        scope,
        channel,
        hashlib.sha256(json.dumps(stamp).encode()).hexdigest(),
        allowed,
        expiry,
        session,
    )


def recheck(jobs, db, s):
    current = subject(jobs, db, s.user, s.project, s.scope, s.channel, s.session)
    if s.channel == "mcp":
        from dataclasses import replace

        if not db.execute(
            """SELECT 1 FROM ai_token t JOIN ai_client c ON c.id=t.client
             WHERE t.id=? AND c.subject=? AND c.project=? AND c.scope=? AND t.revoked IS NULL
             AND c.enabled=1 AND t.expires>? AND (c.expires IS NULL OR c.expires>?)""",
            (
                s.client,
                s.user,
                s.project,
                s.scope,
                jobs.store.clock(),
                jobs.store.clock(),
            ),
        ).fetchone():
            denied("AI_TOKEN_INVALID", 401)

        current = replace(
            current,
            binding=hashlib.sha256(
                (
                    current.binding + s.client + str(int(jobs.store.clock() // 600))
                ).encode()
            ).hexdigest(),
            client=s.client,
        )
    if current != s:
        denied("AI_PERMISSION_CHANGED", 409)
