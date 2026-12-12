"""Sanitized full table exports using the same canonical rows as the Web view."""

import os
import shlex
from pathlib import Path
import tempfile
import time
from urllib.parse import quote

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .artifact_views import verified, authorize
from .audit_usage import require_capacity
from .config import WebUIError, private_directory
from .download_policy import read as download_policy
from ..report_export import write_report
from ..collection_catalog import CatalogError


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
    temporary = tempfile.TemporaryDirectory(prefix="report-", dir=directory)
    output = Path(temporary.name) / filename
    size, budget, last = 0, 0, time.monotonic()
    try:
        require_capacity(reader.store, additional_bytes=1024**2)
        with (
            output.open("xb") as target,
            verified(reader, token, ident, source, entry) as stream,
        ):
            os.chmod(output, 0o600)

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
            target.flush()
            os.fsync(target.fileno())
        authorize(reader, token, ident)
        with reader.store.transaction() as db:
            actor, _ = reader.access(db, token, ident)
            reader.store.audit(
                db, actor["user_id"], "collection.report.generated", "success", ident
            )
    except CatalogError as exc:
        temporary.cleanup()
        raise WebUIError(
            "WEBUI_ARTIFACT_VIEW",
            str(exc),
            413 if exc.code.endswith("LIMIT") else 422,
        ) from exc
    except BaseException:
        temporary.cleanup()
        raise

    def chunks():
        try:
            with output.open("rb") as stream:
                while chunk := stream.read(1024**2):
                    authorize(reader, token, ident)
                    yield chunk
        finally:
            temporary.cleanup()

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
        background=BackgroundTask(temporary.cleanup),
    )
