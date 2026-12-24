"""Strict inputs for the three read-only projections. No user-supplied paths."""

from contextlib import contextmanager
import sqlite3
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from .ai_health import handle, lookup, checklist
from .ai_store import denied, key


class ScopeList(BaseModel):
    limit: int = Field(20, ge=1, le=50)
    cursor: str | None = Field(default=None, pattern=r"^[0-9]{1,5}-[a-f0-9]{64}$")
    model_config = ConfigDict(strict=True, extra="forbid")


class HealthList(ScopeList):
    scope: str = Field(pattern="^[a-f0-9]{64}$")


class HealthRows(ScopeList):
    ref: str = Field(pattern="^[a-f0-9]{64}$")
    status: Literal["PASS", "FAIL", "WARN", "UNKNOWN", "NOT_APPLICABLE"] | None = None


INPUTS = {"scope_list": ScopeList, "health_list": HealthList, "health_rows": HealthRows}


@contextmanager
def mcp_busy_guard():
    try:
        yield
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if isinstance(code, int) and code & 255 in (
            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
        ):
            denied("AI_BUSY", 429)
        raise


def dispatch(jobs, s, name, args):
    # Reserve the last second of the MCP call for the response. All projections
    # in a scope listing share one audit wait budget, including warm cache hits.
    with mcp_busy_guard():
        return _project(jobs, s, name, args, time.monotonic() + 4)


def _project(jobs, s, name, args, deadline):
    if name not in INPUTS:
        denied("AI_TOOL_INVALID", 422)
    try:
        data = INPUTS[name].model_validate(args)
    except ValidationError:
        denied("AI_TOOL_INVALID", 422)
    opaque = handle(key(jobs.store), s, "scope")
    truncated = False
    if name == "scope_list":
        # Never enumerate inventory outside the synthetic release set.
        results, truncated = lookup(jobs, s, synthetic=True)
        devices = set()
        for r in results[:3]:
            devices.update(
                item["device"] for item in checklist(jobs, s, r["ref"], synthetic=True, audit_deadline=deadline)
            )
        truncated |= len(results) > 3
        items = [
            dict(scope=opaque, device=d, label=f"Device {i}")
            for i, d in enumerate(sorted(devices), 1)
        ] or [{"scope": opaque, "label": "Scope 1"}]
    elif name == "health_list":
        if data.scope != opaque:
            denied()
        results, truncated = lookup(jobs, s, synthetic=True)
        items = [
            dict(ref=r["ref"], observed_at=r["observed_at"], freshness="unknown")
            for r in results
        ]
    else:
        rows = checklist(jobs, s, data.ref, synthetic=True, audit_deadline=deadline)
        items = [r for r in rows if r["status"] == data.status] if data.status else rows

    def cursor(offset):
        return (
            str(offset)
            + "-"
            + handle(
                key(jobs.store),
                s,
                name,
                data.model_dump(exclude={"cursor"}),
                # A row reference binds the subject, entry, generation, epoch,
                # and all rows. Do not serialize the entire report for each page.
                len(items) if name == "health_rows" else items,
                offset,
            )
        )

    start = 0
    if data.cursor:
        start = int(data.cursor.split("-")[0])
        if data.cursor != cursor(start) or start >= len(items):
            denied("AI_STALE", 409)
    end = start + data.limit
    page = items[start:end]
    if name == "health_rows":
        page = [
            dict(
                device=r["device"],
                check=r["check"],
                status=r["status"],
                evidence=r["row_ref"],
            )
            for r in page
        ]
    return dict(
        version=1,
        items=page,
        next=cursor(end) if end < len(items) else None,
        truncated=truncated or len(items) > end,
    )
