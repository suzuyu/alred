"""Authorized host-log previews and bounded-memory native TXT downloads."""

import hashlib
import os
import shlex
from pathlib import Path
import tempfile
import time
from urllib.parse import quote

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from ..collection_catalog import CatalogError
from ..collection_log_view import export_log
from ..project_collections import ProjectCollections
from ..project import ProjectError
from .device_configs import read_config
from .config import WebUIError
from .audit_usage import require_capacity
from .large_files import opened


def read_log(
    inventory,
    jobs,
    token,
    project,
    hostname,
    scope,
    mode,
    *,
    download=False,
    record_id=None,
    before=None,
    after=None,
    command_id=None,
    presentation="readable",
    comparison_offset=0,
    selection_only=False,
):
    def authorize():
        return read_config(
            inventory,
            jobs,
            token,
            project,
            hostname,
            scope,
            mode,
            download=download,
            kind="log",
            authorization_only=True,
        )

    authorized = authorize()
    temporary = None
    delegated = False
    try:
        service = ProjectCollections(authorized["root"])
        if service.state["current"] != authorized["current"]:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "公開台帳が変更されています。再取得してください。",
                409,
            )
        if selection_only:
            if download or command_id is not None:
                raise WebUIError(
                    "WEBUI_INPUT", "候補確認と取得・比較実行は分けてください。", 422
                )
            from ..log_comparison import selection

            selected = after or record_id
            if not selected:
                latest = service.latest(hostname, kind="log")
                selected = latest["id"] if latest else None
            result = (
                selection(service, hostname, selected, before, mode=mode)
                if selected
                else None
            )
            current = authorize()
            if (
                current["root"] != authorized["root"]
                or current["current"] != authorized["current"]
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "参照範囲が変更されました。再取得してください。",
                    409,
                )
            with jobs.store.transaction() as db:
                actor = jobs.access(db, token)
                jobs.store.audit(
                    db,
                    actor["user_id"],
                    "device.log.comparison.candidates",
                    "success",
                    project,
                )
            return dict(available=result is not None, selection=result)

        from ..config_history import history, compare

        revisions = history(service, hostname, kind="log") if not download else []
        difference = None
        comparison = None
        if command_id is not None and not before:
            raise WebUIError(
                "WEBUI_INPUT", "コマンド比較には比較元・比較先を指定してください。", 422
            )
        if before is not None or after is not None:
            if not before or not after or download:
                raise WebUIError(
                    "WEBUI_INPUT",
                    "比較元・比較先を両方指定し、表示で比較してください。",
                    422,
                )
            compared = compare(
                service,
                hostname,
                before,
                after,
                kind="log",
                mode=mode,
                command_id=command_id,
                comparison_offset=comparison_offset,
            )
            difference = compared["diff"]
            comparison = compared["comparison"]
        displayed_record = after if before and after else record_id
        record = (
            service.catalog.load(displayed_record)
            if displayed_record
            else service.latest(hostname, kind="log")
        )
        if record is None:
            return dict(
                available=False,
                hostname=hostname,
                message="成功した収集ログが未登録です。機器収集または CLI の collection-index sync を実行してください。",
            )
        if (
            record["device_id"] != service.device(hostname)
            or record["kind"] != "log"
            or record["status"] != "success"
        ):
            raise WebUIError(
                "WEBUI_SCOPE_NOT_FOUND", "対象機器の成功したログがありません。", 404
            )
        from ..log_command_index import load as load_commands

        command_warning = None
        commands = []
        if not download:
            try:
                index = load_commands(service.catalog, record)
                commands = index["commands"] if index else []
                if index is None:
                    command_warning = (
                        "この世代のコマンド境界は未登録です。全文比較は利用できます。"
                    )
            except CatalogError:
                command_warning = "この世代のコマンド境界情報を検証できません。全文比較は利用できます。"
        original = service.catalog.object_path(record["object"]["sha256"])
        service.catalog.safe(original)
        require_capacity(
            jobs.store,
            path=service.catalog.root,
            additional_bytes=record["object"]["size"] + 1024**2,
        )
        directory = tempfile.TemporaryDirectory(
            prefix="log-view-", dir=service.catalog.path("staging")
        )
        temporary = directory
        target = Path(directory.name) / "view.txt"
        last = [0.0]

        def check():
            if time.monotonic() - last[0] >= 1:
                current = authorize()
                if (
                    current["root"] != authorized["root"]
                    or current["current"] != authorized["current"]
                ):
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "参照範囲が変更されました。再取得してください。",
                        409,
                    )
                require_capacity(
                    jobs.store, path=service.catalog.root, additional_bytes=2 * 1024**2
                )
                last[0] = time.monotonic()

        projection = export_log(
            service.catalog,
            record,
            target,
            mode=mode,
            presentation=presentation,
            check=check,
        )
        with opened(target) as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            content = (
                stream.read(4 * 1024**2).decode("utf-8", errors="ignore")
                if not download
                else None
            )
        last[0] = 0.0
        check()
        cli = [
            "alred",
            "collection-index",
            "diff" if difference is not None else "history",
            "--project-dir",
            str(service.project.root),
            "--target-host",
            hostname,
            "--kind",
            "log",
        ]
        if difference is not None:
            cli += [
                "--before-record",
                before,
                "--after-record",
                after,
                "--content",
                mode,
            ]
        if command_id is not None:
            cli += ["--command-id", command_id]
        result = dict(
            available=True,
            presentation=projection["presentation"],
            presentation_warning="この世代は表示用の収集情報を確認できないため、従来形式を表示します。"
            if presentation == "readable" and projection["presentation"] != "readable"
            else None,
            revisions=revisions,
            commands=[dict(id=c["id"], status=c["status"]) for c in commands],
            command_warning=command_warning,
            diff=difference,
            comparison=comparison,
            cli="cd "
            + shlex.quote(str(service.project.root))
            + " &&\n"
            + shlex.join(cli),
            hostname=hostname,
            record_id=record["id"],
            collected_at=record["collected_at"],
            content=content,
            source_path=str(original),
            raw_sha256=record["object"]["sha256"],
            content_sha256=digest,
            truncated=target.stat().st_size > 4 * 1024**2,
            **authorized["permissions"],
        )
        with jobs.store.transaction() as db:
            actor = jobs.access(db, token)
            jobs.store.audit(
                db,
                actor["user_id"],
                "device.log.download" if download else "device.log.read",
                "success",
                project,
            )
        if not download:
            return result

        def body():
            try:
                with opened(target) as stream:
                    while chunk := stream.read(1024**2):
                        check()
                        yield chunk
            finally:
                directory.cleanup()

        response = StreamingResponse(
            body(),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(f"{hostname}.{mode}.log.txt", safe=""),
                "Content-Length": str(target.stat().st_size),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(directory.cleanup),
        )
        delegated = True
        return response
    except (CatalogError, ProjectError) as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
    except (OSError, UnicodeError) as exc:
        raise WebUIError(
            "WEBUI_CONFIG_STORAGE", "ログの保存先・形式・容量を確認してください。", 409
        ) from exc
    finally:
        if temporary is not None and not delegated:
            temporary.cleanup()
