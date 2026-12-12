"""Authorized latest-state SSE snapshots; device execution stays in the worker."""

import asyncio
import time

from starlette.concurrency import run_in_threadpool

from ..collection_catalog import encoded, sha
from .config import WebUIError
from .console_stream import frame
from .jobs import TERMINAL


def read(jobs, token, ident):
    # Connecting is audited by the HTTP adapter. Repeated status reads are not
    # user operations and must not create one audit row per second per viewer.
    value = jobs.detail(token, ident, audit=False)
    return value, sha(encoded(value))


async def stream(jobs, token, ident, cursor, user, limits, disconnected):
    with limits.hold(user) as allowed:
        if not allowed:
            yield frame("stream-error", dict(code="WEBUI_STREAM_LIMIT", message="状態配信の接続上限です。他の実行画面を閉じてください。"))
            return
        yield "retry: 2000\n\n"
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if await disconnected():
                return
            try:
                value, revision = await run_in_threadpool(read, jobs, token, ident)
            except WebUIError as exc:
                yield frame("stream-error", dict(code=exc.code, message=str(exc)))
                return
            if revision != cursor:
                yield frame("job", value, revision)
                cursor = revision
            else:
                yield ": heartbeat\n\n"
            if value['state'] in TERMINAL:
                yield frame('complete', dict(state=value['state']), revision)
                return
            # Only active jobs need live delivery. Completed views revalidate
            # on focus/visibility and every artifact request, without occupying
            # a stream slot or restarting execution.
            await asyncio.sleep(1)
