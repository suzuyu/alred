"""Sanitized full table exports using the same canonical rows as the Web view."""

import os
import shlex
import tempfile
import time
from urllib.parse import quote

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .artifact_views import verified, authorize
from .audit_usage import require_capacity
from .config import WebUIError, private_directory
from .download_policy import read as download_policy
from .storage_error import timed_stage
from ..report_export import write_report
from ..collection_catalog import CatalogError

MEMORY_LIMIT = 256 * 1024


def report(reader, token, ident, artifact, format, *, info=False):
    if format not in {"csv", "markdown"}:
        raise WebUIError(
            "WEBUI_ARTIFACT_VIEW", "CSV または Markdown を指定してください。", 422
        )
    # Uses the table allowlist and authorization; rejects raw disguised as a report.
    _, _, _, entry, source = reader.report_entry(token, ident, artifact)
    policy = download_policy(reader.store.state)
    limit = policy["max_artifact_bytes"] or 1024**3
    filename = source.stem + "-sanitized." + ("csv" if format == "csv" else "md")
    if info:
        return dict(
            filename=filename,
            size=entry["size"],
            size_estimated=True,
            cli="cd "
            + shlex.quote(str(reader.iam.workspace))
            + "\n"
            + shlex.join(
                [
                    "alred",
                    "collection-export",
                    "report",
                    "--input",
                    str(source),
                    "--input-format",
                    "csv" if source.suffix.lower() == ".csv" else "health-result",
                    "--expected-sha256",
                    entry["sha256"],
                    "--format",
                    format,
                    "--output",
                    ident[:12] + "-" + filename,
                ]
            ),
            size_warning=entry["size"] >= policy["warning_bytes"],
        )
    directory = reader.store.state / "saved-report-staging"
    private_directory(directory)
    budget, last = 0, time.monotonic()
    target = tempfile.SpooledTemporaryFile(max_size=MEMORY_LIMIT, dir=directory)
    try:
        require_capacity(reader.store, additional_bytes=1024**2)
        with verified(reader, token, ident, source, entry) as stream:
            def check(chunk_size):
                nonlocal budget, last
                if chunk_size > budget:
                    budget = max(8 * 1024**2, chunk_size + 1024**2)
                    require_capacity(reader.store, additional_bytes=budget)
                if time.monotonic() - last >= 1:
                    authorize(reader, token, ident)
                    require_capacity(
                        reader.store, additional_bytes=chunk_size + 1024**2
                    )
                    last = time.monotonic()
                budget -= chunk_size

                # A single encoded row can exceed the in-memory budget.
                offset = target.tell()
                if offset <= MEMORY_LIMIT < offset + chunk_size:
                    target.rollover()

            with timed_stage("report_write"):
                result = write_report(
                    stream,
                    target,
                    input_format="csv"
                    if source.suffix.lower() == ".csv"
                    else "health-result",
                    format=format,
                    max_bytes=limit,
                    check=check,
                )
                size = result["size"]
                if size > MEMORY_LIMIT:
                    target.flush()
                    os.fsync(target.fileno())
                target.seek(0)
        authorize(reader, token, ident)
        with reader.store.transaction("report_audit") as db:
            actor, _ = reader.access(db, token, ident)
            reader.store.audit(
                db, actor["user_id"], "collection.report.generated", "success", ident
            )
        return _response(reader, token, ident, target, size, format, filename)
    except CatalogError as exc:
        target.close()
        raise WebUIError(
            "WEBUI_ARTIFACT_VIEW",
            str(exc),
            413 if exc.code.endswith("LIMIT") else 422,
        ) from exc
    except BaseException:
        target.close()
        raise


def _response(reader, token, ident, target, size, format, filename):
    def chunks():
        try:
            while chunk := target.read(1024**2):
                authorize(reader, token, ident)
                yield chunk
        finally:
            target.close()

    return StreamingResponse(
        chunks(),
        media_type="text/csv; charset=utf-8"
        if format == "csv"
        else "text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(filename, safe=""),
            "Content-Length": str(size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(target.close),
    )
