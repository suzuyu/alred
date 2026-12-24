"""Coordinate foreground HTTP shutdown with the WebUI's periodic readers."""

import asyncio
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import threading

from .config import WebUIError


_POLL = ContextVar("webui_poll", default=None)
_READS = {
    "/api/v1/ai/turns/{tid}": "ai_status",
    "/api/v1/ai/turns/{tid}/events": "ai_events",
    "/api/v1/ai/conversations": "ai_history",
    "/api/v1/ai/conversations/{ident}": "ai_history_detail",
    "/api/v1/activity": "activity",
}


def _operation(scope):
    method = scope.get("method")
    if method == "GET":
        return _READS.get(getattr(scope.get("route"), "path", None), "other_get")
    return "post" if method == "POST" else "other"


def _diagnostic_name(scope):
    operation = _operation(scope)
    if operation in _READS.values():
        return operation
    # Use only the registered handler name, never the request path or IDs.
    name = getattr(scope.get("endpoint"), "__name__", "")
    if name.isascii() and name.isidentifier():
        return f"{operation}({name})"
    return operation


def poll_checkpoint():
    # AnyIO copies context variables to the synchronous request thread.
    poll = _POLL.get()
    if poll and poll[0].is_set() and _operation(poll[1]) in _READS.values():
        raise WebUIError(
            "WEBUI_STOPPING",
            "WebUI を停止しています。質問を再送せず、再起動後に状態を確認してください。",
            503,
        )


class ShutdownGuard:
    def __init__(self, app):
        self.app = app
        self.stopping = threading.Event()
        self.wake = None
        self.inflight = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        task = asyncio.current_task()
        self.inflight[task] = scope
        token = _POLL.set((self.stopping, scope))
        try:
            return await self.app(scope, receive, send)
        finally:
            _POLL.reset(token)
            self.inflight.pop(task, None)

    @contextmanager
    def drain(self, tasks):
        self.stopping.set()
        if self.wake:
            self.wake()
        owner = asyncio.current_task()
        cancelled = set()

        def diagnostic(record):
            # Uvicorn 0.53 logs the timeout immediately before cancelling its
            # HTTP tasks. Leave h11's response/connection cleanup untouched.
            try:
                task = asyncio.current_task()
            except RuntimeError:
                return True
            if (
                task is owner
                and record.msg
                == "Cancel %s running task(s), timeout graceful shutdown exceeded"
            ):
                cancelled.update(tasks)
                counts = Counter(
                    _diagnostic_name(self.inflight.get(t, {})) for t in cancelled
                )
                record.msg = (
                    "HTTP の終了猶予を超えたため %s 件の処理を中断します（%s）。"
                )
                record.args = (
                    len(cancelled),
                    "、".join(f"{k} {v} 件" for k, v in counts.items())
                    or "接続終了待ち",
                )
                record.levelno = logging.WARNING
                record.levelname = "WARNING"
            elif (
                task in cancelled
                and record.exc_info
                and record.msg == "Exception in ASGI application\n"
            ):
                # Starlette may re-raise a second, message-less cancellation.
                exc = record.exc_info[1]
                for _ in range(4):
                    if not isinstance(exc, asyncio.CancelledError):
                        break
                    if exc.args == (
                        "Task cancelled, timeout graceful shutdown exceeded",
                    ):
                        return False
                    exc = exc.__context__
            return True

        logger = logging.getLogger("uvicorn.error")
        logger.addFilter(diagnostic)
        try:
            yield
        finally:
            # Lifespan can finish before Starlette has unwound its task group.
            pending = {task for task in cancelled if not task.done()}

            def finished(task):
                pending.discard(task)
                if not pending:
                    logger.removeFilter(diagnostic)

            if not pending:
                logger.removeFilter(diagnostic)
            for task in pending:
                task.add_done_callback(finished)
