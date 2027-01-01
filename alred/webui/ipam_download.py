"""Five-minute, session-bound export requests. Never cache generated files."""

from dataclasses import dataclass
import json
from secrets import token_urlsafe
from threading import Lock, BoundedSemaphore
from typing import Literal

from fastapi import Request, Response
from pydantic import Field, model_validator

from ..ipam import digest
from ..ipam_export import count_rows, ExportLimit, render
from .allocation_models import Strict
from .config import WebUIError
from .ipam import ROOT, read, stale, missing
from .store import token_hash


class Export(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    generation: str = Field(pattern="^[a-f0-9]{64}$")
    format: Literal["csv", "xlsx", "html", "md"]
    space: str = Field(default="", max_length=128)
    mask: bool = True
    full: bool = False
    split: bool = False
    cidr: str = Field(default="", max_length=64)
    query: str = Field(default="", max_length=128)

    @model_validator(mode="after")
    def check_target(self):
        if self.cidr:
            if not self.space or self.split or self.format not in ("csv", "md"):
                raise ValueError("一覧条件が不正です。")
        elif self.query or self.format == "md":
            raise ValueError("対象セグメントを指定してください。")
        if self.split and self.space:
            raise ValueError("分割は全体のみです。")
        return self


@dataclass
class Ticket:
    session: str
    project: str
    body: Export
    expires: float
    rows: int
    done: int = 0
    busy: bool = False


def _scope(service, key, project, body):
    v = read(service, key, project, body.scope_id)
    if body.generation != v["generation"]:
        stale()
    if not body.mask and not v["can_unmask"]:
        raise WebUIError("IPAM_DENIED", "マスク解除の権限がありません。", 403)
    if body.space:
        v["spaces"] = [s for s in v["spaces"] if s["key"] == body.space]
        if not v["spaces"] or (
            body.cidr
            and not any(s["cidr"] == body.cidr for s in v["spaces"][0]["segments"])
        ):
            missing()
    return v


def _limit():
    raise WebUIError(
        "IPAM_LIMIT", "出力上限を超えます。対象範囲を縮小して再作成してください。", 413
    )


def register_exports(app, service, token, session):
    path = ROOT + "/exports"
    tickets = {}
    lock = Lock()
    slots = BoundedSemaphore(2)
    store = service.store

    def audit(key, ticket, event):
        body = ticket.body
        with store.transaction() as db:
            actor = service.jobs.access(db, key)
            detail = dict(
                project=ticket.project,
                scope=body.scope_id,
                space=body.space,
                format=body.format,
                generation=body.generation,
                mask=body.mask,
                rows=ticket.rows,
                conditions=digest(body.model_dump()),
            )
            store.audit(
                db,
                actor["user_id"],
                "ipam.export." + event,
                "success",
                json.dumps(detail),
            )

    def lookup(ident, key, project):
        t = tickets.get(ident)
        if not t or t.project != project or t.session != token_hash(key):
            missing()
        if store.clock() >= t.expires:
            tickets.pop(ident)
            raise WebUIError("IPAM_EXPIRED", "期限切れです。再作成してください。", 410)
        return t

    @app.post(path)
    def ipam_export(project_id: str, body: Export, request: Request):
        session(request)
        key = token(request)
        v = _scope(service, key, project_id, body)
        try:
            rows = count_rows(v, full=body.full, cidr=body.cidr, query=body.query)
        except ExportLimit:
            _limit()
        ident = token_urlsafe(32)
        t = Ticket(token_hash(key), project_id, body, store.clock() + 300, rows)
        audit(key, t, "create")
        with lock:
            for k in list(tickets):
                if tickets[k].expires <= store.clock():
                    del tickets[k]
            if len(tickets) >= 512:
                raise WebUIError(
                    "IPAM_BUSY", "しばらく待ってから再作成してください。", 429
                )
            tickets[ident] = t
        return dict(id=ident, rows=rows, expires=t.expires)

    @app.post(path + "/{ident}/cancel")
    def ipam_cancel(project_id: str, ident: str, request: Request):
        session(request)
        key = token(request)
        with lock:
            t = lookup(ident, key, project_id)
            del tickets[ident]
        audit(key, t, "cancel")
        return dict(cancelled=True)

    @app.get(path + "/{ident}/progress")
    def ipam_progress(project_id: str, ident: str, request: Request):
        session(request)
        key = token(request)
        with lock:
            t = lookup(ident, key, project_id)
        _scope(service, key, project_id, t.body)
        return dict(rows=t.rows, done=t.done)

    @app.get(path + "/{ident}")
    def ipam_download(project_id: str, ident: str, request: Request):
        session(request)
        key = token(request)
        with lock:
            ticket = lookup(ident, key, project_id)
            if ticket.busy or not slots.acquire(blocking=False):
                raise WebUIError(
                    "IPAM_BUSY", "作成中です。しばらく待ってください。", 429
                )
            ticket.busy = True

        def progress(count):
            with lock:
                lookup(ident, key, project_id)
                ticket.done = max(ticket.done, count)

        try:
            b = ticket.body
            view = _scope(service, key, project_id, b)
            try:
                raw = render(
                    view,
                    b.format,
                    mask=b.mask,
                    full=b.full,
                    split=b.split,
                    cidr=b.cidr,
                    query=b.query,
                    progress=progress,
                )
            except ExportLimit:
                _limit()
            _scope(service, key, project_id, b)
            progress(ticket.rows)
            audit(key, ticket, "download")
            progress(ticket.rows)
            suffix = "zip" if b.split else b.format
            return Response(
                raw,
                media_type="application/octet-stream",
                headers={
                    "Cache-Control": "no-store",
                    "Content-Disposition": f'attachment; filename="ipam.{suffix}"',
                    "X-Content-Type-Options": "nosniff",
                },
            )
        finally:
            with lock:
                tickets.pop(ident, None)
            slots.release()
