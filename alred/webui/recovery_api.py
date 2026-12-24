"""Cookie-authenticated routes, mounted under the existing W24 admin API."""

from fastapi import Request, Path
from . import backup_ingress as recovery, recovery_state as state
from .backup_maintenance import administrator
from .config import WebUIError
from .recovery_models import Activate, History, Record, Restore, Review

BASE = "/api/v1/admin/backups"
UPLOAD_PATH = BASE + "/uploads"
IDENT = Path(pattern=r"^[a-f0-9]{32}$")


def register(app, store, session, token, peer, management_reply, management_model):
    class Result(management_model):
        result: Record

    @app.post(
        UPLOAD_PATH,
        response_model=Record,
        response_model_exclude_none=True,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        },
    )
    async def backup_upload(request: Request):
        session(request)
        return await recovery.receive(store, token(request), request)

    @app.post(
        BASE + "/reviews", response_model=Record, response_model_exclude_none=True
    )
    def backup_review(request: Request, body: Review):
        session(request)
        return recovery.review(store, token(request), body)

    @app.post(
        BASE + "/reviews/{ident}/discard",
        response_model=Record,
        response_model_exclude_none=True,
    )
    def backup_discard(request: Request, ident: str = IDENT):
        session(request)
        return recovery.discard(store, token(request), ident)

    @app.get(
        BASE + "/restorations", response_model=History, response_model_exclude_none=True
    )
    def backup_history(request: Request):
        session(request)
        return state.history(store, token(request))

    @app.get(
        BASE + "/restorations/{ident}",
        response_model=Record,
        response_model_exclude_none=True,
    )
    def backup_result(request: Request, ident: str = IDENT):
        session(request)
        actor = administrator(store, token(request))
        result = state.reconcile(store, state.get(store, actor, ident))
        administrator(store, token(request))
        return result

    def apply(request, body, ident=None):
        session(request)
        if request.headers.get("idempotency-key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        return management_reply(
            recovery.mutation(store, token(request), body, peer(request), ident),
            model=Result,
        )

    @app.post(BASE + "/restorations", response_model=Result)
    def backup_isolate(request: Request, body: Restore):
        return apply(request, body)

    @app.post(BASE + "/restorations/{ident}/activate", response_model=Result)
    def backup_activate(request: Request, body: Activate, ident: str = IDENT):
        return apply(request, body, ident)
