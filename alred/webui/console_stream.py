"""Bounded SSE transport over the durable console journal, never an executor."""

import asyncio
from collections import Counter
from contextlib import contextmanager
import json
import threading
import time

from starlette.concurrency import run_in_threadpool

from .config import WebUIError
from .console_journal import page
from .jobs import TERMINAL


class StreamLimits:
    def __init__(self):
        self.users = Counter()
        self.mutex = threading.Lock()

    @contextmanager
    def hold(self, user):
        with self.mutex:
            allowed = self.users[user] < 2 and self.users.total() < 32
            if allowed:
                self.users[user] += 1
        try:
            yield allowed
        finally:
            if allowed:
                with self.mutex:
                    self.users[user] -= 1
                    if not self.users[user]:
                        del self.users[user]


def frame(kind, value, cursor=None):
    prefix = f"id: {cursor}\n" if cursor is not None else ""
    return (
        prefix
        + f"event: {kind}\ndata: "
        + json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        + "\n\n"
    )


def read(jobs, token, ident, offset):
    value = page(jobs, token, ident, offset)
    with jobs.store.transaction() as db:
        _, job = jobs.access(db, token, ident)
        value["state"] = job["state"]
    return value


async def stream(jobs, token, ident, offset, user, limits, disconnected):
    with limits.hold(user) as allowed:
        if not allowed:
            yield frame(
                "stream-error",
                dict(
                    code="WEBUI_STREAM_LIMIT",
                    message="コンソール接続上限です。他の表示を閉じて開き直してください。",
                ),
            )
            return
        yield "retry: 1500\n\n"
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if await disconnected():
                return
            try:
                value = await run_in_threadpool(read, jobs, token, ident, offset)
            except WebUIError as exc:
                yield frame("stream-error", dict(code=exc.code, message=str(exc)))
                return
            offset = value["next_offset"]
            yield frame("console", value, offset)
            # A partial page may be size-limited: drain until an empty read before
            # closing a terminal job. Reconnect resumes by byte cursor.
            if not value["items"] and value["state"] in TERMINAL:
                yield frame("complete", dict(state=value["state"]), offset)
                return
            await asyncio.sleep(0.05 if value["items"] else 1)

        # Signal planned transport rotation before EventSource reconnects.
        yield frame("renew", dict(reason="transport_rotation"), offset)
