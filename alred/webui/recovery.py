"""Offline OS-owner recovery; no HTTP recovery route or shared bypass secret."""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import sys

from .config import WebUIError, read_private


def recover(state, name, password, reason, unlock_ip=None):
    from .audit import local_db
    from .cli import StateLock
    from .store import Store, password_policy, username, DAY

    name = username(name)
    if not reason.strip() or len(reason) > 500 or any(ord(c) < 32 for c in reason):
        raise WebUIError(
            "WEBUI_INPUT_INVALID", "制御文字を含まない復旧理由を指定してください。"
        )
    if unlock_ip:
        try:
            unlock_ip = str(ipaddress.ip_address(unlock_ip))
        except ValueError as exc:
            raise WebUIError(
                "WEBUI_INPUT_INVALID", "解除する IP アドレスを確認してください。"
            ) from exc
    password_policy(password)
    # Validate state before creating even the lock file. Never initialize/migrate.
    root = Path(state).expanduser().absolute()
    probe = local_db(root)
    probe.close()
    with StateLock(root / "server.lock"):
        db = local_db(root)
        store = Store(root)
        try:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(
                "SELECT * FROM users WHERE username=? AND system_admin=1", (name,)
            ).fetchone()
            if not user:
                raise WebUIError(
                    "WEBUI_RECOVERY_TARGET", "既存のシステム管理者を指定してください。"
                )
            if store._password_reused(db, user, password):
                raise WebUIError(
                    "WEBUI_PASSWORD_REUSE",
                    "現在または直前 5 世代のパスワードは使用できません。",
                )
            store._set_password(db, user, password, must_change=True)
            db.execute(
                "UPDATE users SET enabled=1,dormant=0,lock_until=0,dormant_grace_until=? WHERE id=?",
                (store.clock() + 90 * DAY, user["id"]),
            )
            db.execute(
                "UPDATE failures SET account_cleared=1 WHERE user_id=?", (user["id"],)
            )
            if unlock_ip:
                db.execute("DELETE FROM ip_locks WHERE ip=?", (unlock_ip,))
                db.execute("UPDATE failures SET ip_cleared=1 WHERE ip=?", (unlock_ip,))
            store.audit(
                db,
                f"cli:uid:{os.getuid()}" if hasattr(os, "getuid") else "cli:local",
                "account.recover",
                "success",
                json.dumps(
                    {
                        "target_id": user["id"],
                        "reason": reason.strip(),
                        "unlocked_ip": unlock_ip,
                    }
                ),
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
    return {"username": name, "must_change_password": True, "sessions_revoked": True}


def run_cli(args):
    try:
        # Parent startup options must not be silently accepted for an offline action.
        from .audit import reject_startup_options

        reject_startup_options(args)
        if args.password_file:
            if args.confirm_username != args.username:
                raise WebUIError(
                    "WEBUI_RECOVERY_CONFIRM",
                    "--confirm-username に対象ユーザー名を指定してください。",
                )
            password = (
                read_private(Path(args.password_file))
                .decode("utf-8")
                .removesuffix("\n")
                .removesuffix("\r")
            )
        else:
            if not sys.stdin.isatty():
                raise WebUIError(
                    "WEBUI_RECOVERY_CONFIRM",
                    "対話端末、または --password-file と --confirm-username を使用してください。",
                )
            if input(f"復旧対象 {args.username} を再入力: ") != args.username:
                raise WebUIError("WEBUI_RECOVERY_CONFIRM", "対象が一致しません。")
            password = getpass.getpass("新しい仮パスワード: ")
            if password != getpass.getpass("確認入力: "):
                raise WebUIError("WEBUI_PASSWORD_CONFIRM", "パスワードが一致しません。")
        print(
            json.dumps(
                recover(
                    args.state_dir, args.username, password, args.reason, args.unlock_ip
                ),
                ensure_ascii=False,
            )
        )
        return 0
    except WebUIError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, UnicodeError, ValueError):
        print(
            "WEBUI_RECOVERY_STORAGE: 管理データの存在・形式・所有者・容量を確認してください。",
            file=sys.stderr,
        )
        return 2
