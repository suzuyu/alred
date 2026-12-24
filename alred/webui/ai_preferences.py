"""Operational edits keep evidence but never create or widen a delegation."""

import hashlib
import json

from pydantic import Field

from .ai_profiles import (
    Endpoint,
    Model,
    Strict,
    cloud_grant,
    health_cap,
    health_marker,
    http_grant,
    survey_marker,
)


class HistoryLimits(Strict):
    days: int = Field(default=7, ge=1, le=365)
    questions: int = Field(default=100, ge=1, le=1000)
    mib: int = Field(default=50, ge=1, le=1024)

    @property
    def capacity(self):
        return self.mib * 1024**2


def planning_enabled(db):
    row = db.execute("SELECT value FROM metadata WHERE key='ai_planning'").fetchone()
    return row is None or row[0] == "1"


def history_limits(db):
    row = db.execute(
        "SELECT value FROM metadata WHERE key='ai_history_limits'"
    ).fetchone()
    return HistoryLimits.model_validate_json(row[0]) if row else HistoryLimits()


def route_signature(
    pid, model_config, provider_config, model_revision, provider_revision
):
    """Keep live bindings byte-identical across lookup and operational edits."""
    parts = (pid, model_config, provider_config, model_revision, provider_revision)
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def history_route(db, mid, signature):
    # Only saved history uses this alias. Live confirmations always bind to
    # the full current tuple, including operational limits and edit revisions.
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("ai_history_route:" + mid,)
    ).fetchone()
    if row:
        current, original = json.loads(row[0])
        if current == signature:
            return original
    return signature


def routes(db, provider=None, model=None):
    policy = db.execute("SELECT revision FROM ai_settings").fetchone()[0]
    result = {}
    for mid, pid, cfg, endpoint, mr, pr in db.execute(
        """SELECT m.id,m.provider,m.config,p.config,m.revision,p.revision
        FROM ai_model m JOIN ai_provider p ON p.id=m.provider
        WHERE (? IS NULL OR m.provider=?) AND (? IS NULL OR m.id=?)""",
        (provider, provider, model, model),
    ):
        try:
            server = Endpoint.model_validate_json(endpoint)
            capability = Model.model_validate_json(cfg)
        except ValueError:
            # Legacy invalid routes are never carried into a new grant.
            continue
        sig = route_signature(pid, cfg, endpoint, mr, pr)
        result[mid] = (
            (mid, pid, pr, mr, policy),
            health_cap(db, server, capability),
            sig,
        )
    return result


def carry(db, before, **scope):
    """Translate only exact old markers, inside the authenticated edit transaction."""
    changes = {}
    for mid, (new, cap, signature) in routes(db, **scope).items():
        if mid not in before:
            continue
        old, old_cap, prior = before[mid]
        if prior != signature:
            original = history_route(db, mid, prior)
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES(?,?)",
                ("ai_history_route:" + mid, json.dumps([signature, original])),
            )
            for marker in (http_grant, cloud_grant):
                changes[marker(*old[:4])] = marker(*new[:4])
        changes[survey_marker(*old)] = survey_marker(*new)
        for level in range(1, old_cap + 1):
            target = min(level, cap)
            source = health_marker(*old, level)
            dest = health_marker(*new, target) if target else None
            changes[source] = dest
            if level == 4:
                changes["sanitized:" + source] = "sanitized:" + dest if target == 4 else None
            if level >= 2:
                changes["diagnostics:" + source] = (
                    "diagnostics:" + dest if target >= 2 else None
                )
    if not changes:
        return
    for rowid, raw in db.execute("SELECT rowid,permissions FROM ai_policy").fetchall():
        permissions = set(json.loads(raw))
        updated = {changes.get(p, p) for p in permissions} - {None}
        if updated != permissions:
            db.execute(
                "UPDATE ai_policy SET permissions=? WHERE rowid=?",
                (json.dumps(sorted(updated)), rowid),
            )
