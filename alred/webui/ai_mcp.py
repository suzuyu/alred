"""Exact /mcp boundary. No Cookie/session fallback. Load the SDK only on use."""

import asyncio
import json
import re
import secrets
from starlette.responses import JSONResponse, Response
from .. import __version__
from . import ai_usage
from .ai_store import denied
from .ai_tokens import authenticate, digest
from .ai_tools import INPUTS, dispatch, mcp_busy_guard
from .config import WebUIError


def admit(jobs, hashed, method):
    store = jobs.store
    from .audit_usage import require_capacity

    require_capacity(store, additional_bytes=65536)
    now = store.clock()
    with mcp_busy_guard(), store.transaction() as db:
        s, c = authenticate(jobs, db, hashed)
        db.execute("DELETE FROM ai_request_log WHERE at<?", (now - 86400,))
        count, busy, total = db.execute(
            """SELECT count(*) FILTER(WHERE subject=? AND at>?),
        count(*) FILTER(WHERE subject=? AND outcome='active'),count(*) FILTER(WHERE outcome='active')
        FROM ai_request_log WHERE at>?""",
            (s.user, now - 60, s.user, now - 90),
        ).fetchone()
        if count >= 30 or busy >= 2 or total >= 8:
            denied("AI_BUSY", 429)
        rid = secrets.token_hex(16)
        db.execute(
            "INSERT INTO ai_request_log VALUES(?,?,?,?,?,?)",
            (rid, s.user, c["id"], now, method, "active"),
        )
        store.audit(
            db,
            s.user,
            "ai.mcp.accept",
            "success",
            json.dumps([rid, c["id"], c["tid"], method]),
        )
        ai_usage.begin(
            db,
            rid,
            s,
            now,
            method,
            dict(
                client=c["id"],
                credential=c["tid"],
                scope=s.scope,
                tools=int(method.startswith("tools/call")),
                disclosure="external",
            ),
        )
        return s, c, rid


def finish(jobs, hashed, s, c, rid, ok):
    with mcp_busy_guard(), jobs.store.transaction() as db:
        if ok:
            try:
                current, _ = authenticate(jobs, db, hashed)
                ok = current == s
            except WebUIError:
                ok = False
        if ok:
            db.execute(
                "UPDATE ai_token SET last_used=? WHERE id=?",
                (jobs.store.clock(), c["tid"]),
            )
        outcome = "success" if ok else "denied"
        db.execute("UPDATE ai_request_log SET outcome=? WHERE id=?", (outcome, rid))
        ai_usage.finish(db, rid, jobs.store.clock(), outcome)
        jobs.store.audit(db, s.user, "ai.mcp.finish", outcome, rid)
    return ok


async def serve(jobs, request, hashed, s, c):
    import mcp_types as types
    from mcp.server import Server
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    allowed = set(json.loads(c["tools"]))

    async def listing(ctx, params):
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=name,
                    inputSchema=dto.model_json_schema(),
                    annotations=types.ToolAnnotations(
                        readOnlyHint=True, destructiveHint=False, openWorldHint=False
                    ),
                )
                for name, dto in INPUTS.items()
                if name in allowed
            ]
        )

    def invoke(name, args):
        with mcp_busy_guard(), jobs.store.read_snapshot() as db:
            if authenticate(jobs, db, hashed)[0] != s or name not in allowed:
                denied()
        result = dispatch(jobs, s, name, args)
        if len(json.dumps(result).encode()) > 30000:
            denied("AI_LIMIT", 422)
        return result

    failed = False

    async def call(ctx, params):
        nonlocal failed
        try:
            payload = await asyncio.to_thread(
                invoke, params.name, params.arguments or {}
            )
        except WebUIError as exc:
            failed = True
            return types.CallToolResult(
                isError=True, content=[types.TextContent(text=exc.code)]
            )
        return types.CallToolResult(
            content=[types.TextContent(text=json.dumps(payload))],
            structuredContent=payload,
        )

    server = Server(
        "alred",
        version=__version__,
        on_list_tools=listing,
        on_call_tool=call,
        get_tool_input_schema=lambda n: (
            INPUTS[n].model_json_schema() if n in INPUTS and n in allowed else None
        ),
    )
    manager = StreamableHTTPSessionManager(
        server, json_response=True, stateless=True, max_request_body_size=16384
    )
    chunks = []
    status = 500

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        else:
            chunks.append(message.get("body", b""))

    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return await request.receive()
        sent = True
        return {
            "type": "http.request",
            "body": await request.body(),
            "more_body": False,
        }

    async with manager.run():
        await asyncio.wait_for(
            manager.handle_request(request.scope, receive, send), timeout=5
        )
    if sum(map(len, chunks)) > 65536:
        return Response(status_code=413), True
    return Response(b"".join(chunks), status, media_type="application/json"), failed


def _enabled(store):
    with mcp_busy_guard(), store.read_snapshot() as db:
        return db.execute("SELECT mcp FROM ai_settings").fetchone()[0]


async def endpoint(jobs, request, origins):
    try:
        if not await asyncio.to_thread(_enabled, jobs.store):
            return Response(status_code=404)
        return await _handle(jobs, request, origins)
    except WebUIError as e:
        return JSONResponse(
            {"error": e.code},
            status_code=e.status,
            headers={"Retry-After": "60"} if e.status == 429 else {},
        )


async def _handle(jobs, request, origins):
    h = request.headers
    if any(
        len(h.getlist(name)) > 1
        for name in (
            "host",
            "origin",
            "content-type",
            "mcp-protocol-version",
            "mcp-method",
            "mcp-name",
        )
    ):
        return Response(status_code=400)
    if (
        request.method != "POST"
        or request.url.scheme != "https"
        or "cookie" in h
        or ("origin" in h and h["origin"] not in origins)
    ):
        return Response(status_code=403)
    if h.get("content-type", "").split(";")[0] != "application/json":
        return Response(status_code=415)
    if len(h.getlist("authorization")) != 1 or not re.fullmatch(
        r"Bearer [a-zA-Z0-9_-]{43}", h["authorization"]
    ):
        return Response(status_code=401)
    hashed = digest(h["authorization"][7:])
    data = bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data) > 16384:
            return Response(status_code=413)
    request._body = bytes(data)
    try:
        from .ai_disclosure import strict_json

        body = strict_json(data)
        method = body.get("method") if isinstance(body, dict) else None
        if method not in (
            "tools/list",
            "tools/call",
            "initialize",
            "notifications/initialized",
            "server/discover",
            "ping",
        ):
            return Response(status_code=400)
        params = body.get("params", {})
        if not isinstance(params, dict):
            return Response(status_code=400)
        version = h.get("mcp-protocol-version")
        if version == "2026-07-28":
            meta = params.get("_meta")
            if (
                h.get("mcp-method") != method
                or not isinstance(meta, dict)
                or meta.get("io.modelcontextprotocol/protocolVersion") != version
                or (method == "tools/call" and h.get("mcp-name") != params.get("name"))
            ):
                return Response(status_code=400)
        if method == "initialize" and (
            version not in {None, "2025-11-25"}
            or params.get("protocolVersion") != "2025-11-25"
        ):
            return Response(status_code=400)
        if method == "tools/call" and (
            not isinstance(params.get("name"), str)
            or not isinstance(params.get("arguments", {}), dict)
        ):
            return Response(status_code=400)
        if version not in ("2026-07-28", "2025-11-25") and not (
            version is None
            and method == "initialize"
            and isinstance(body.get("params"), dict)
            and body["params"].get("protocolVersion") == "2025-11-25"
        ):
            return Response(status_code=400)
    except (ValueError, RecursionError):
        return Response(status_code=400)
    s, c, rid = await asyncio.to_thread(
        admit,
        jobs,
        hashed,
        method
        + ":"
        + str(version)
        + (
            ":" + params["name"]
            if method == "tools/call" and params["name"] in INPUTS
            else ""
        ),
    )
    ok = False
    try:
        if method == "tools/call":
            from pydantic import ValidationError

            name = params["name"]
            try:
                if name not in INPUTS or name not in json.loads(c["tools"]):
                    raise ValueError
                INPUTS[name].model_validate(params.get("arguments", {}))
            except (ValueError, ValidationError):
                rid_in = body.get("id")
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": rid_in if type(rid_in) in (int, str) else None,
                        "error": {"code": -32602, "message": "Invalid tool arguments"},
                    },
                    status_code=400,
                )
        response, failed = await serve(jobs, request, hashed, s, c)
        ok = (
            not failed
            and response.status_code < 300
            and not await request.is_disconnected()
            and (not response.body or b'"error":' not in response.body)
        )
    except TimeoutError:
        return Response(status_code=504)
    finally:
        valid = await asyncio.to_thread(finish, jobs, hashed, s, c, rid, ok)
    if ok and not valid:
        return Response(status_code=403)
    return response
