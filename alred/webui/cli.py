"""CLI registration is dependency-light; runtime imports occur after parsing."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from ..runtime_locks import LockError
import sys


def boolean(value):
    if value not in {"true", "false"}:
        raise argparse.ArgumentTypeError("true または false を指定してください。")
    return value == "true"


def foreground_server(config):
    import signal
    from time import monotonic
    import uvicorn

    from .shutdown import ShutdownGuard

    frozen = os.name == "posix" and getattr(sys, "frozen", False)

    class ForegroundServer(uvicorn.Server):
        async def shutdown(self, sockets=None):
            guard = self.config.app
            if isinstance(guard, ShutdownGuard):
                with guard.drain(self.server_state.tasks):
                    return await super().shutdown(sockets)
            return await super().shutdown(sockets)

        last_interrupt = None

        def handle_exit(self, sig, frame):
            if frozen and sig == signal.SIGINT:
                # The terminal and the one-file bootloader can deliver the same
                # interrupt to this process. Two deliveries tell Uvicorn to skip
                # lifespan shutdown. Preserve a later, deliberate second Ctrl+C.
                now = monotonic()
                if self.last_interrupt is not None and now - self.last_interrupt < 0.25:
                    return
                self.last_interrupt = now
            super().handle_exit(sig, frame)

    return ForegroundServer(config)


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "webui", help="Start the authenticated local or HTTPS WebUI"
    )
    parser.add_argument(
        "--host", help="Bind IP address (default: 127.0.0.1); localhost is an alias"
    )
    parser.add_argument("--port", type=int, help="TCP port (default: 11080)")
    parser.add_argument(
        "--open-browser",
        type=boolean,
        metavar="true|false",
        help="Open browser after readiness (default: local=true, shared=false)",
    )
    parser.add_argument("--mode", choices=["auto", "local", "shared"])
    parser.add_argument(
        "--runtime-config",
        help="Shared lock settings; otherwise use CWD/.lock if present",
    )
    parser.add_argument("--config", help="WebUI YAML configuration file")
    parser.add_argument(
        "--workspace", help="Workspace directory (default: current working directory)"
    )
    parser.add_argument(
        "--public-url",
        help="Explicit public HTTP(S) origin; required for wildcard bind",
    )
    parser.add_argument("--tls-mode", choices=["auto", "self-signed", "provided"])
    parser.add_argument("--tls-cert", help="PEM certificate; requires --tls-key")
    parser.add_argument("--tls-key", help="Private key file; requires --tls-cert")
    parser.add_argument(
        "--tls-dns-name",
        action="append",
        help="Additional managed certificate DNS SAN (repeatable)",
    )
    parser.add_argument(
        "--tls-ip-address",
        action="append",
        help="Additional managed certificate IP SAN (repeatable)",
    )
    parser.add_argument(
        "--initial-admin-password-file",
        help="Private UTF-8 file for first initialization only; otherwise prompt on a TTY",
    )
    for name in ["roles", "sites", "fabrics", "mappings", "description-rules", "location-rules", "transceiver-catalog", "cable-colors"]:
        parser.add_argument(
            "--" + name, help="Register definition path; editing is not yet provided"
        )
    parser.set_defaults(func=run)
    commands = parser.add_subparsers(dest="webui_command")
    from .backup_cli import add_parser as backups
    backups(commands)
    environment = commands.add_parser("environment", help="Inspect or schedule an environment change while stopped")
    environment.add_argument("action", choices=["list", "adopt", "rollback", "cancel"])
    environment.add_argument("--target", help="Restoration ID or original")
    environment.add_argument("--revision", type=int, help="Current environment revision")
    environment.add_argument("--reason")
    environment.add_argument("--confirm", action="store_true")
    environment.set_defaults(func=run_environment)
    jobs = commands.add_parser(
        "jobs", help="Inspect and explicitly purge completed WebUI job downloads"
    )
    job_commands = jobs.add_subparsers(dest="jobs_command", required=True)

    for action in ("artifacts", "purge", "regenerate"):
        command = job_commands.add_parser(action)
        command.add_argument("--state-dir", default=".alred/webui")
        command.add_argument(
            "--lock-root", required=True, help="Same shared lock root used by WebUI"
        )
        if action == "artifacts":
            command.add_argument("--older-than-days", type=int, default=30)
            command.add_argument("--before", type=int)
        else:
            command.add_argument("--job-id", required=True)
            command.add_argument("--confirmation", required=True)
            command.add_argument("--confirm-job", required=True)
            command.add_argument("--reason", required=True)
        command.set_defaults(func=run_jobs_cli)
    recovery = commands.add_parser(
        "recover-admin", help="Recover an existing administrator while WebUI is stopped"
    )
    recovery.add_argument("--state-dir", default=".alred/webui")
    recovery.add_argument("--username", default="admin")
    recovery.add_argument("--reason", required=True)
    recovery.add_argument("--password-file")
    recovery.add_argument("--confirm-username")
    recovery.add_argument(
        "--unlock-ip", help="Explicitly release only this IP authentication lock"
    )
    from .recovery import run_cli as recover_cli

    recovery.set_defaults(func=recover_cli)
    audit = commands.add_parser(
        "audit", help="Read and export existing private WebUI audit records"
    )
    actions = audit.add_subparsers(dest="audit_command", required=True)
    from .audit import run_cli

    usage = actions.add_parser(
        "usage", help="Show audit counts, growth, forecast and filesystem capacity"
    )
    usage.add_argument("--state-dir", default=".alred/webui")
    from .audit_usage import run_cli as usage_cli

    usage.set_defaults(func=usage_cli)

    for name in ("list", "export"):
        command = actions.add_parser(
            name,
            help="List records" if name == "list" else "Export all matching records",
        )
        command.add_argument("--state-dir", default=".alred/webui")
        command.add_argument("--start", help="Inclusive ISO 8601 time with timezone")
        command.add_argument("--end", help="Exclusive ISO 8601 time with timezone")
        command.add_argument("--actor", default="")
        command.add_argument("--action", default="")
        command.add_argument("--outcome", default="")
        command.add_argument("--snapshot-id", type=int)
        command.add_argument("--snapshot-hash")
        if name == "list":
            command.add_argument("--limit", type=int, default=50)
            command.add_argument("--before-id", type=int)
        else:
            command.add_argument("--format", choices=["csv", "jsonl"], default="csv")
            command.add_argument("--output", required=True)
        command.set_defaults(func=run_cli)


def run_environment(args):
    from .environment_api import offline
    return offline(args)


def run_jobs_cli(args):
    from .job_retention import run_cli

    return run_cli(args)


class StateLock:
    def __init__(self, path):
        self.path, self.fd = path, None

    def __enter__(self):
        from .config import WebUIError

        fd = os.open(
            self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            os.close(fd)
            raise WebUIError(
                "WEBUI_ALREADY_RUNNING", "同じ管理 directory の WebUI が起動中です。"
            ) from exc
        self.fd = fd
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def initial_password(settings):
    from getpass import getpass
    from .config import WebUIError, read_private

    if settings.initial_password_file:
        try:
            value = read_private(settings.initial_password_file).decode("utf-8")
        except UnicodeError as exc:
            raise WebUIError(
                "WEBUI_PASSWORD_FILE",
                "初期 password file は UTF-8 の 1 行にしてください。",
            ) from exc
        if value.endswith("\r\n"):
            value = value[:-2]
        elif value.endswith("\n"):
            value = value[:-1]
        return value
    if not sys.stdin.isatty():
        raise WebUIError(
            "WEBUI_INITIAL_PASSWORD_REQUIRED",
            "初回は対話端末または --initial-admin-password-file で admin のパスワードを指定してください。",
        )
    value = getpass("初期 admin パスワード: ")
    if value != getpass("確認入力: "):
        raise WebUIError("WEBUI_PASSWORD_CONFIRM", "パスワードが一致しません。")
    return value


def run(args):
    from .config import WebUIError, load_settings, private_directory

    try:
        import socket
        import sqlite3
        import uvicorn
        from .store import Store
        from .storage_error import background_error_fields
        from .tls import prepare_tls
        from .app import create_app

        settings = load_settings(args)
        private_directory(settings.state)
        from .config import require_restoration_ready
        require_restoration_ready(settings.state)
        from .environments import startup
        base = settings
        with startup(base) as launch:
            settings = launch.settings
            store = Store(settings.state)
            initialized = store.initialized()
            if initialized and settings.initial_password_file:
                raise WebUIError(
                    "WEBUI_ALREADY_INITIALIZED",
                    "初期化済みです。初期 password option は再指定できません。",
                )
            password = None if initialized else initial_password(settings)
            if password is not None:
                from .store import password_policy

                password_policy(password)
            cert, key, fingerprint = prepare_tls(base)
            family = socket.AF_INET6 if ":" in settings.host else socket.AF_INET
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                if os.name == "posix":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((settings.host, settings.port))
                if not initialized:
                    store.initialize(password)
                    password = None
                app = create_app(settings, store)
                from contextlib import asynccontextmanager

                from .shutdown import ShutdownGuard

                guard = ShutdownGuard(app)
                shutdown_complete = False
                shutdown_error = None

                @asynccontextmanager
                async def lifespan(_):
                    nonlocal shutdown_complete, shutdown_error
                    import asyncio

                    stopping = asyncio.Event()
                    guard.wake = stopping.set

                    async def pause(seconds):
                        try:
                            await asyncio.wait_for(stopping.wait(), timeout=seconds)
                        except asyncio.TimeoutError:
                            pass

                    async def maintain_once(*, startup=False):
                        try:
                            more = await asyncio.to_thread(store.maintenance, startup=startup)
                            return 1 if more else 3600
                        except (sqlite3.Error, WebUIError) as exc:
                            if isinstance(exc, WebUIError) and not exc.code.startswith(
                                "WEBUI_CAPACITY_"
                            ):
                                raise
                            print(
                                "WEBUI_STORAGE_UNAVAILABLE: 監査・session の保守を保留しました。容量と管理データを確認してください。",
                                file=sys.stderr,
                            )
                            return 60

                    async def maintenance(delay):
                        while not stopping.is_set():
                            await pause(delay)
                            if stopping.is_set():
                                break
                            delay = await maintain_once()

                    from .job_worker import Supervisor

                    supervisor = Supervisor(app.state.jobs)
                    await asyncio.to_thread(supervisor.reconcile)

                    async def dispatch_jobs():
                        while not stopping.is_set():
                            try:
                                await asyncio.to_thread(supervisor.tick)
                            except (sqlite3.Error, WebUIError, OSError) as exc:
                                print(
                                    "WEBUI_JOB_STORAGE: job の受付・実行管理を保留しました。",
                                    background_error_fields(exc),
                                    file=sys.stderr,
                                )
                            await pause(1)

                    delay = await maintain_once(startup=True)
                    launch.commit()
                    jobs_task = asyncio.create_task(dispatch_jobs())
                    maintenance_task = asyncio.create_task(maintenance(delay))

                    async def syslog_sender():
                        from .syslog import dispatch

                        while not stopping.is_set():
                            try:
                                await asyncio.to_thread(dispatch, store)
                            except sqlite3.Error as exc:
                                print(
                                    "WEBUI_SYSLOG_STORAGE: syslog queue の処理に失敗しました。",
                                    background_error_fields(exc),
                                    file=sys.stderr,
                                )
                            await pause(1)

                    retention_stop = guard.stopping

                    async def retention_scheduler():
                        from .storage_management import tick
                        from .recovery_state import cleanup as cleanup_recovery
                        from ..operation import OperationError
                        while not retention_stop.is_set():
                            try:
                                await asyncio.to_thread(cleanup_recovery, store)
                                await asyncio.to_thread(tick, store, retention_stop.is_set)
                            except (sqlite3.Error, WebUIError, OSError, OperationError, ValueError):
                                print("WEBUI_STORAGE_RETENTION: 保存データの定期整理を保留しました。", file=sys.stderr)
                            await pause(60)

                    retention_task = asyncio.create_task(retention_scheduler())
                    sender_task = asyncio.create_task(syslog_sender())
                    print(f"alred WebUI: {settings.url}", flush=True)
                    print(f"管理 directory: {settings.state}", flush=True)
                    if fingerprint:
                        print(f"TLS SHA-256: {fingerprint}", flush=True)
                    if settings.mode == "local":
                        from urllib.parse import urlsplit

                        public = urlsplit(settings.url)
                        forwarded_port = public.port or (443 if settings.https else 80)
                        # Match the explicitly configured loopback origin on the PC.
                        listen = "[::1]" if ":" in public.hostname else "127.0.0.1"
                        target = (
                            f"[{settings.host}]"
                            if ":" in settings.host
                            else settings.host
                        )
                        print(
                            f"SSH 転送例（user@server は置換）: ssh -N -o ExitOnForwardFailure=yes -L {listen}:{forwarded_port}:{target}:{settings.port} user@server",
                            flush=True,
                        )
                    # Schedule only after lifespan readiness; never before a successful bind.
                    if settings.open_browser:
                        import asyncio
                        import webbrowser

                        def open_browser():
                            try:
                                if not webbrowser.open(settings.url):
                                    print(
                                        "ブラウザーを開けません。表示された URL を使用してください。",
                                        file=sys.stderr,
                                    )
                            except Exception:
                                print(
                                    "ブラウザーを開けません。表示された URL を使用してください。",
                                    file=sys.stderr,
                                )

                        asyncio.get_running_loop().call_later(0.2, open_browser)
                    try:
                        yield
                    finally:
                        # Cancelling to_thread does not stop a running SQLite
                        # operation. Wake the schedulers and drain their work.
                        stopping.set()
                        retention_stop.set()
                        try:
                            await asyncio.gather(jobs_task, retention_task, sender_task, maintenance_task)
                        finally:
                            try:
                                await asyncio.to_thread(supervisor.close)
                            except (sqlite3.Error, WebUIError) as exc:
                                code = getattr(exc, "sqlite_errorcode", None)
                                reason = f"SQLite code: {code}" if code is not None else getattr(exc, "code", "SQLite")
                                shutdown_error = WebUIError(
                                    "WEBUI_JOB_STORAGE",
                                    f"ジョブの停止記録を保存できませんでした（{reason}）。"
                                    "再起動後に実行履歴を確認してから再操作してください。",
                                )
                                print(f"{shutdown_error.code}: {shutdown_error}", file=sys.stderr)
                        shutdown_complete = True

                app.router.lifespan_context = lifespan
                config = uvicorn.Config(
                    guard,
                    host=settings.host,
                    port=settings.port,
                    loop="asyncio",
                    http="h11",
                    ws="none",
                    proxy_headers=False,
                    server_header=False,
                    access_log=False,
                    log_level="warning",
                    ssl_certfile=str(cert) if cert else None,
                    ssl_keyfile=str(key) if key else None,
                    timeout_graceful_shutdown=10,
                )
                try:
                    foreground_server(config).run(sockets=[sock])
                except KeyboardInterrupt:
                    # Uvicorn re-raises SIGINT after completing lifespan shutdown.
                    if not shutdown_complete:
                        raise
                if shutdown_error:
                    return 2
                if launch.prior and not launch.committed:
                    raise WebUIError("WEBUI_ENVIRONMENT", "起動が完了しませんでした。前環境で再起動してください。")
        return 0
    except (WebUIError, LockError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(
            f"WEBUI_STARTUP_FAILED: 起動できません。待受・保存先・権限を確認してください ({type(exc).__name__})。",
            file=sys.stderr,
        )
        return 2
