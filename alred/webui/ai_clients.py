"""Self-service MCP credentials. A system administrator can only stop other clients."""

import json
from typing import Literal
from fastapi import Header, Request
from pydantic import Field
from . import ai_tokens as tokens
from .ai_profiles import ID
from .ai_registry import Confirm, match, admin
from .ai_store import denied
from .ai_subject import subject
from .config import WebUIError


class Registration(Confirm):
    id: ID | None = None
    label: str = Field(min_length=1, max_length=64)
    kind: Literal["Codex", "Hermes", "other"]
    project: ID
    scope: ID
    tools: list[Literal["scope_list", "health_list", "health_rows"]] = Field(
        min_length=1, max_length=3
    )
    expires: float | None = None


class Switch(Confirm):
    enabled: bool


class Issue(Confirm):
    kind: Literal["short", "pat"]
    ttl_seconds: int = Field(ge=3600, le=31536000)
    request_key: str = Field(pattern="^[a-zA-Z0-9_-]{8,64}$")
    reason: Literal["operations", "integration", ""] = ""


def can_stop(db, a, ident, revision, *, own=False):
    row = db.execute("SELECT * FROM ai_client WHERE id=?", (ident,)).fetchone()
    if not row or (row["subject"] != a["user_id"] and (own or not a["system_admin"])):
        denied("AI_NOT_FOUND", 404)
    match(revision, row["revision"])
    return row


def edit(jobs, db, a, body, revision):
    store = jobs.store
    user = a["user_id"]
    s = subject(jobs, db, user, body.project, body.scope, "mcp")
    if not body.id:
        match(revision, 0)
        ident = tokens.register(
            store, db, s, body.label, body.kind, body.tools, body.expires
        )
    else:
        ident = body.id
        can_stop(db, a, ident, revision, own=True)
        if (
            not body.label.strip()
            or not body.label.isprintable()
            or body.expires is not None
            and body.expires <= store.clock()
            or len(set(body.tools)) != len(body.tools)
            or not tokens.allowed(s, body.tools)
            or db.execute(
                "SELECT 1 FROM ai_client WHERE subject=? AND label=? AND id<>?",
                (user, body.label, ident),
            ).fetchone()
        ):
            denied("AI_CLIENT_INVALID", 422)
        tokens.revoke(store, db, user, ident)
        db.execute(
            """UPDATE ai_client SET label=?,kind=?,project=?,scope=?,tools=?,expires=?,enabled=0,
            revision=revision+1 WHERE id=?""",
            (
                body.label,
                body.kind,
                body.project,
                body.scope,
                json.dumps(body.tools),
                body.expires,
                ident,
            ),
        )
    return dict(id=ident), dict(client=ident, project=body.project, tools=body.tools)


def listing(jobs, db, a, all_clients):
    if all_clients:
        admin(a)
    now = jobs.store.clock()
    cap = db.execute("SELECT pat_days FROM ai_settings").fetchone()[0]
    items = []
    for client in db.execute(
        "SELECT * FROM ai_client WHERE subject=? OR ? ORDER BY label,id",
        (a["user_id"], all_clients),
    ):
        item = dict(client)
        item["tools"] = json.loads(item["tools"])
        item["mine"] = a["user_id"] == client["subject"]
        item["until"] = None
        if item["mine"]:
            try:
                s = subject(
                    jobs, db, a["user_id"], client["project"], client["scope"], "mcp"
                )
                if tokens.allowed(s, item["tools"]):
                    item["until"] = min(s.expires, client["expires"] or s.expires)
            except WebUIError:
                pass
        value = db.execute(
            """SELECT id,issued,expires,kind,revoked,last_used FROM ai_token
              WHERE client=? ORDER BY issued DESC,rowid DESC LIMIT 1""",
            (item["id"],),
        ).fetchone()
        item["credential"] = dict(value) if value else None
        items.append(item)
    return dict(items=items, now=now, pat_days=cap)


def install(app, changes):
    base = "/api/v1/ai/clients"
    jobs = changes.jobs
    store = jobs.store

    @app.get(base)
    def clients(request: Request, all_clients: bool = False) -> dict:
        a = changes.session(request)
        with store.read_snapshot() as db:
            return listing(jobs, db, a, all_clients)

    @app.post(base)
    def register(request: Request, body: Registration, if_match: str = Header()):
        return changes.run(
            request,
            body,
            "client.save",
            lambda db, a: edit(jobs, db, a, body, if_match),
            system=False,
        )

    @app.post(base + "/{ident}/state")
    def switch(request: Request, ident: ID, body: Switch, if_match: str = Header()):
        def apply(db, a):
            c = can_stop(db, a, ident, if_match, own=body.enabled)
            if body.enabled:
                s = subject(jobs, db, c["subject"], c["project"], c["scope"], "mcp")
                if (
                    not tokens.allowed(s, json.loads(c["tools"]))
                    or c["expires"] is not None
                    and c["expires"] <= store.clock()
                ):
                    denied()
            tokens.enable(store, db, c["subject"], ident, c["revision"], body.enabled)
            return {}, dict(client=ident, enabled=body.enabled)

        return changes.run(request, body, "client.state", apply, system=False)

    @app.post(base + "/{ident}/tokens")
    def issue(request: Request, ident: ID, body: Issue, if_match: str = Header()):
        def apply(db, a):
            c = can_stop(db, a, ident, if_match, own=True)
            result = tokens.issue(
                jobs,
                db,
                c["subject"],
                ident,
                c["revision"],
                body.kind,
                body.ttl_seconds,
                body.request_key,
                body.reason,
            )
            return result, dict(client=ident, id=result["id"])

        return changes.run(request, body, "client.issue", apply, system=False)

    @app.post(base + "/{ident}/tokens/{token_id}/revoke")
    def stop(
        request: Request,
        ident: ID,
        token_id: ID,
        body: Confirm,
        if_match: str = Header(),
    ):
        def apply(db, a):
            c = can_stop(db, a, ident, if_match)
            if not db.execute(
                "SELECT 1 FROM ai_token WHERE client=? AND id=?", (ident, token_id)
            ).fetchone():
                denied("AI_NOT_FOUND", 404)
            tokens.revoke(store, db, c["subject"], ident, token_id)
            db.execute("UPDATE ai_client SET revision=revision+1 WHERE id=?", (ident,))
            return {}, dict(client=ident, id=token_id)

        return changes.run(request, body, "client.stop", apply, system=False)
