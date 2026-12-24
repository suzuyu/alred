"""Administrator and offline interfaces for W24 environment selection."""

import secrets
import sys

from fastapi import Request
from pydantic import Field

from . import environments as env
from .backup_maintenance import administrator
from .config import WebUIError, load_settings
from .recovery_models import Confirm
from .store import Store

PATH = "/api/v1/admin/backups/environments"


class Change(Confirm):
    action: env.Action
    target: env.Target
    revision: int = Field(ge=0)


def register(app, settings, store, session, token, peer, management_reply, model):
    class Result(model):
        result: env.Listing

    @app.get(PATH, response_model=env.Listing)
    def environments(request: Request):
        session(request)
        administrator(store, token(request))
        result = env.listing(settings, store)
        administrator(store, token(request))
        return result

    @app.post(PATH, response_model=Result)
    def environment_change(request: Request, body: Change):
        session(request)
        current = token(request)
        administrator(store, current)
        if request.headers.get("idempotency-key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)

        def authorize(detail):
            fresh, _ = store._admin_mutation(
                current,
                body.current_password.get_secret_value(),
                body.reason,
                peer(request),
                "backup.environment." + body.action + ".accept",
                lambda db, actor: (None, detail),
            )
            actor = administrator(store, fresh)
            return fresh, actor["user_id"], actor["account_version"]

        return management_reply(
            env.change(
                settings,
                store,
                body.action,
                body.target,
                body.revision,
                body.request_key,
                authorize,
            ),
            model=Result,
        )


def offline(args):
    try:
        base = load_settings(args)
        with env.checked(), env.startup(base, offline=True) as launch:
            settings = launch.settings
            store = Store(settings.state)
            if not store.path.is_file():
                env.error("初期化済みの環境を指定してください。")
            if args.action == "list":
                result = env.listing(settings, store)
            else:
                reason = (args.reason or "").strip()
                if (
                    not args.confirm
                    or not args.target
                    or not 0 < len(reason) <= 500
                    or args.revision is None
                ):
                    env.error(
                        "--target、--revision、--reason、--confirm を指定してください。"
                    )

                def authorize(detail):
                    import json

                    with store.transaction() as db:
                        store.audit(
                            db,
                            None,
                            "backup.environment." + args.action + ".offline",
                            "success",
                            json.dumps(dict(detail, reason=reason), ensure_ascii=False),
                        )
                    return None, None, None

                _, result = env.change(
                    settings,
                    store,
                    args.action,
                    args.target,
                    args.revision,
                    secrets.token_hex(16),
                    authorize,
                )
            print(result.model_dump_json(by_alias=True, indent=2))
            return 0
    except WebUIError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
