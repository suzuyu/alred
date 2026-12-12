"""Read-only saved NX-OS log diagnostics through the shared logging evaluator."""

from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
import csv
import io
import json
import shlex


from ..collection_catalog import CatalogError, encoded, sha
from ..log_command_index import command_body
from ..logging_check import (
    check_host_logging,
    reference_time,
    render_check_logging_report,
)
from ..project_collections import ProjectCollections
from .collection_exports import CollectionExports, read_confirmation, failure
from .config import atomic_private, private_directory, WebUIError


class LogDiagnostics(CollectionExports):
    kind = "saved-logging"
    permission = "secret_read"
    audit_prefix = "logging.analysis"

    def plan(self, service, rows, body):
        if body.source_job:
            from ..evidence_catalog import prepare_sources

            plan, _ = prepare_sources(service, self.selected_sources, rows=rows)
            snapshot = plan["snapshot"]
            snapshot["entries"] = [e for e in snapshot["entries"] if e["kind"] == "log"]
            snapshot["id"] = sha(
                encoded({k: v for k, v in snapshot.items() if k != "id"})
            )
        else:
            snapshot = service.catalog.snapshot(
                [service.device(r["hostname"]) for r in rows], kinds=("log",)
            )
        return dict(snapshot=snapshot, rows=rows, excluded=[])

    def prepare(self, token, project, body):
        if body.source_job:
            from .evidence_packages import selected_sources

            self.selected_sources = selected_sources(
                self.jobs, token, project, body.scope_id, body.source_job
            )
        reply = super().prepare(token, project, body)
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        service = ProjectCollections(payload["project_root"])
        if payload["source_bytes"] > 128 * 1024**2 or any(
            service.catalog.load(e["record_id"], verify_content=False)["object"]["size"]
            > 16 * 1024**2
            for e in payload["plan"]["snapshot"]["entries"]
            if e["record_id"]
        ):
            path.unlink()
            path.with_suffix(".plan").unlink(missing_ok=True)
            failure(
                "解析入力は各 16 MiB・合計 128 MiB までです。対象を分割してください。",
                413,
            )
        payload["logging"] = dict(
            source_job=body.source_job,
            severity=body.severity,
            window_hours=body.window_hours,
            include=body.include_patterns,
            exclude=body.exclude_patterns,
            reference_time=datetime.fromtimestamp(self.store.clock())
            .astimezone()
            .isoformat(),
        )
        atomic_private(path, encoded(fixed))
        reply.pop("cli", None)
        reply["conditions"] = payload["logging"]
        reply["hostnames"] = [r["hostname"] for r in payload["rows"]]
        reply["missing"] = [
            e["device_id"]
            for e in payload["plan"]["snapshot"]["entries"]
            if not e["record_id"]
        ]
        return reply


def cli(folder, conditions):
    args = [
        "alred",
        "check-logging",
        "--hosts",
        "hosts.yaml",
        "--output",
        ".",
        "--no-collect-raw-check",
        "--severity",
        str(conditions["severity"]),
        "--reference-time",
        conditions["reference_time"],
        "--check-string",
        "include.txt",
        "--uncheck-string",
        "exclude.txt",
    ]
    if conditions["window_hours"]:
        args += ["--last", str(conditions["window_hours"]), "hours"]
    return "cd " + shlex.quote(str(folder)) + " &&\n" + shlex.join(args)


def execute(folder, payload, check):
    service = ProjectCollections(payload["project_root"])
    if service.state["current"] != payload["state"]["current"]:
        failure("公開台帳が変更されています。入力を再確認してください。")
    folder = Path(folder)
    conditions = payload["logging"]
    at = reference_time(conditions["reference_time"])
    window = (
        timedelta(hours=conditions["window_hours"])
        if conditions["window_hours"]
        else None
    )
    sources = {e["device_id"]: e for e in payload["plan"]["snapshot"]["entries"]}
    reports, items = [], []
    from ..inventory_export import render_export

    _, hosts_yaml = render_export(service.state, payload["rows"], "yaml")
    atomic_private(folder / "hosts.yaml", hosts_yaml)
    for name, field in [("include.txt", "include"), ("exclude.txt", "exclude")]:
        atomic_private(folder / name, ("\n".join(conditions[field]) + "\n").encode())
    for row in payload["rows"]:
        check()
        host = row["hostname"]
        source = sources[service.device(host)]
        record = None
        text, error = None, None
        try:
            if row["device_type"] != "nxos":
                failure("NX-OS 以外のログ解析には対応していません。")
            if not source["record_id"]:
                failure("成功した収集ログがありません。先に収集してください。")
            record = service.catalog.load(source["record_id"])
            if (
                record["device_id"] != service.device(host)
                or record["kind"] != "log"
                or record["status"] != "success"
            ):
                failure("固定したログの機器・種別・状態が一致しません。")
            if record["object"]["size"] > 16 * 1024**2:
                failure("解析入力が 16 MiB を超えています。")
            raw = service.catalog.content(record["id"])
            text = command_body(service.catalog, record, raw, "show_logging").decode(
                "utf-8"
            )
            from ..logging_check import extract_latest_show_logging_block

            wrapped = f"### COMMAND: show logging\n{host}# show logging\n" + text
            recovered, warnings = extract_latest_show_logging_block(
                host, wrapped, record["id"]
            )
            if warnings or recovered != "\n".join(text.splitlines()).strip("\n"):
                text = None
                failure(
                    "CLI 再現用ログの区間を一意に確認できません。原本を個別に確認してください。"
                )
            target = folder / "show_lists" / host
            private_directory(target)
            atomic_private(
                target / (host + "_shows.log"),
                (f"### COMMAND: show logging\n{host}# show logging\n" + text).encode(),
            )
        except (CatalogError, UnicodeError) as exc:
            text = None
            error = getattr(exc, "code", "LOG_ENCODING")
        except WebUIError as exc:
            text = None
            error = str(exc)
        result = check_host_logging(
            host,
            row["device_type"],
            source["record_id"] or "missing",
            text,
            at,
            window,
            conditions["severity"],
            conditions["include"],
            conditions["exclude"],
        )
        result.skipped = text is None
        reports.append(result)
        private_directory(folder / "hosts")
        atomic_private(
            folder / "hosts" / (host + ".json"),
            json.dumps(asdict(result), ensure_ascii=False, default=str).encode(),
        )
        state = (
            "UNKNOWN"
            if error or result.warnings or not result.total_records
            else "MATCH"
            if result.matched_records
            else "NO_MATCH"
        )
        items.append(
            dict(
                hostname=host,
                state=state,
                error=error,
                record_id=source["record_id"],
                collected_at=record["collected_at"] if record else None,
                raw_sha256=record["object"]["sha256"] if record else None,
                total=result.total_records,
                matched=result.matched_records,
                warnings=len(result.warnings),
            )
        )
        check()
    result_document = dict(conditions=conditions, hosts=items)
    atomic_private(
        folder / "logging-result.json",
        json.dumps(result_document, ensure_ascii=False, default=str).encode(),
    )
    report = render_check_logging_report(
        at,
        "raw",
        str(folder),
        "all" if not window else f"{conditions['window_hours']} hours",
        reports,
        window,
    )
    # Keep CLI rendering intact; the structured result explicitly distinguishes UNKNOWN.
    atomic_private(folder / "check-logging.txt", ("\n".join(report) + "\n").encode())
    table = io.StringIO()
    writer = csv.DictWriter(table, fieldnames=list(items[0]))
    writer.writeheader()
    writer.writerows(items)
    atomic_private(folder / "logging-summary.csv", table.getvalue().encode())
    from .offline_analysis import publish

    summary = dict(
        assessment="UNKNOWN"
        if any(i["state"] == "UNKNOWN" for i in items)
        else "MATCH"
        if any(i["matched"] for i in items)
        else "NO_MATCH",
        counts=dict(
            hosts=len(items),
            matched=sum(i["matched"] for i in items),
            unknown=sum(i["state"] == "UNKNOWN" for i in items),
        ),
    )
    return publish(
        folder, payload, check, "logging-result.json", cli(folder, conditions), summary
    )
