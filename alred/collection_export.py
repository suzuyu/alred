"""Fixed-source Config/log ZIP export, sanitized by default, shared by CLI and Web."""

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import zipfile

from .collection_catalog import CatalogError, encoded, sha, name as safe_name
from .config_body import project_config
from .inventory_export import select_rows
from .project_collections import ProjectCollections
from .schema import validate_document, DocumentValidationError, UnsupportedSchemaError


MAX_MANIFEST = 16 * 1024**2


def fail(message):
    raise CatalogError("COLLECTION_EXPORT_INVALID", message)


def sanitize_log(raw, record_id):
    try:
        decoded = raw.decode("utf-8")
    except UnicodeError as exc:
        raise CatalogError(
            "COLLECTION_EXPORT_INVALID", "収集ログが UTF-8 ではありません。"
        ) from exc
    from .collection_log_export import scan

    findings = scan(io.BytesIO(raw))
    if any(f.confidence != "high" for f in findings):
        fail("統合ログの秘密値除去を確認できません。")
    starts = {f.line: f for f in findings}
    output, skip_until = [], 0
    for number, line in enumerate(decoded.splitlines(), 1):
        if number <= skip_until:
            continue
        finding = starts.get(number)
        if finding:
            line = "! REDACTED " + finding.rule_id
            skip_until = finding.end_line or finding.line
        output.append(line)
    content = ("\n".join(output).rstrip() + "\n").encode("utf-8")
    if scan(io.BytesIO(content)):
        fail("統合ログの秘密値除去を確認できません。")
    return content


def prepare(
    service, *, rows=None, include="all", with_device_summary=False, on_missing="error", config_content="sanitized"
):
    if include not in {"all", "config", "logs"} or on_missing not in {
        "error",
        "skip-host",
    }:
        fail("取得対象と欠損時の扱いを確認してください。")
    if with_device_summary and include != "config":
        fail("機器一覧の同梱は include=config で指定してください。")
    if config_content not in {"sanitized", "verbatim"} or (config_content == "verbatim" and include == "logs"):
        fail("原文取得は Config を含む場合に指定してください。")
    rows = rows if rows is not None else select_rows(service.state)
    if not rows:
        fail("対象機器がありません。")
    kinds = (
        ("config", "log")
        if include == "all"
        else ("config",)
        if include == "config"
        else ("log",)
    )
    identities = {service.device(row["hostname"]): row for row in rows}
    snapshot = service.catalog.snapshot(list(identities), kinds=kinds)
    missing = {
        entry["device_id"]
        for entry in snapshot["entries"]
        if entry["record_id"] is None
    }
    if missing and on_missing == "error":
        fail(
            "未取得の必要成果物があります。収集・登録するか skip-host を明示してください。"
        )
    selected = [row for ident, row in identities.items() if ident not in missing]
    if not selected:
        fail("必要成果物のある機器がありません。")
    return dict(
        api_version="alred/v1",
        kind="CollectionExportPlan",
        schema_version=1,
        scope_id=service.catalog.scope_id,
        inventory_revision=service.state["current"],
        snapshot=snapshot,
        rows=selected,
        summary_rows=list(identities.values()),
        excluded=[identities[ident]["hostname"] for ident in sorted(missing)],
        include=include,
        config_content=config_content,
        with_device_summary=with_device_summary,
        on_missing=on_missing,
    )


def load_plan(service, path):
    target = Path(path).absolute()
    if any(p.is_symlink() for p in (target, *target.parents)):
        fail("source snapshot に symlink は使用できません。")
    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MANIFEST:
            fail("source snapshot の形式・サイズを確認してください。")
        raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            fail("source snapshot が大きすぎます。")
    plan = json.loads(raw, object_pairs_hook=unique_object)
    validate_plan(service, plan)
    return plan


def validate_plan(service, plan):
    try:
        validate_document(plan, kind="CollectionExportPlan")
    except (DocumentValidationError, UnsupportedSchemaError) as exc:
        raise CatalogError(
            "COLLECTION_EXPORT_INVALID", "source snapshot schema が不正です。"
        ) from exc
    if plan.get("config_content", "sanitized") == "verbatim" and plan["include"] == "logs":
        fail("原文取得は Config を含む場合に指定してください。")
    snapshot = plan["snapshot"]
    if (
        plan["scope_id"] != service.catalog.scope_id
        or snapshot["scope_id"] != plan["scope_id"]
        or plan["inventory_revision"] != service.state["current"]
        or snapshot["id"]
        != sha(encoded({k: v for k, v in snapshot.items() if k != "id"}))
    ):
        fail("source snapshot の Project・公開台帳・hash が一致しません。")
    rows = plan["summary_rows"]
    if any(service.rows.get(row["hostname"]) != row for row in rows):
        fail("source snapshot の機器台帳が一致しません。")
    identities = {service.device(row["hostname"]): row for row in rows}
    kinds = (
        {"config", "log"}
        if plan["include"] == "all"
        else {"config"}
        if plan["include"] == "config"
        else {"log"}
    )
    entries = {
        (entry["device_id"], entry["kind"]): entry for entry in snapshot["entries"]
    }
    if (
        len(identities) != len(rows)
        or len(entries) != len(snapshot["entries"])
        or set(entries) != {(ident, kind) for ident in identities for kind in kinds}
    ):
        fail("source snapshot の対象機器・成果物種別が一致しません。")
    missing = {
        identities[e["device_id"]]["hostname"]
        for e in entries.values()
        if e["record_id"] is None
    }
    expected = [row for row in rows if row["hostname"] not in missing]
    if (
        plan["rows"] != expected
        or set(plan["excluded"]) != missing
        or (missing and plan["on_missing"] != "skip-host")
    ):
        fail("source snapshot の欠損機器・取得対象が一致しません。")
    if plan["with_device_summary"] and plan["include"] != "config":
        fail("機器一覧は Config と同梱してください。")


def members(service, plan, staging, max_bytes, check=lambda: None):
    validate_plan(service, plan)
    allowed = {service.device(row["hostname"]): row for row in plan["rows"]}
    result, sources = {}, []
    total = 0

    def put(path, data):
        nonlocal total
        total += len(data)
        if total > max_bytes:
            fail("ZIP の非圧縮サイズが上限を超えています。")
        target = staging / path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        result[path] = target

    for entry in plan["snapshot"]["entries"]:
        check()
        if entry["device_id"] not in allowed:
            continue
        record = service.catalog.load(entry["record_id"])
        if (
            record["device_id"] != entry["device_id"]
            or record["kind"] != entry["kind"]
            or record["status"] != "success"
            or record["collected_at"] != entry["collected_at"]
            or record["hostname"] != allowed[entry["device_id"]]["hostname"]
        ):
            fail("固定した参照と成果物が一致しません。")
        hostname = allowed[record["device_id"]]["hostname"]
        if record["kind"] == "config":
            raw = service.catalog.content(record["id"])
            content = project_config(raw, hostname=hostname, mode=plan.get("config_content", "sanitized")).content
            path = "config/" + hostname + ".cfg"
            put(path, content)
        else:
            from .collection_log_view import export_log

            path = "logs/" + hostname + ".txt"
            target = staging / path
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            service.catalog.safe(
                service.catalog.object_path(record["object"]["sha256"])
            )
            total += export_log(service.catalog, record, target, check=check)["size"]
            if total > max_bytes:
                fail("ZIP の非圧縮サイズが上限を超えています。")
            result[path] = target
        sources.append(
            dict(
                member=path,
                device_id=record["device_id"],
                hostname=hostname,
                record_id=record["id"],
                collected_at=record["collected_at"],
                source_id=record["source_id"],
                raw_sha256=record["object"]["sha256"],
            )
        )
    if plan["with_device_summary"]:
        fields = [
            "Hostname",
            "ManagementIP",
            "Infrastructure",
            "Fabric",
            "Site",
            "Role",
            "ConfigCollectedAt",
            "ConfigRecordID",
            "ConfigStatus",
        ]
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(fields)
        markdown = [
            "| " + " | ".join(fields) + " |",
            "| " + " | ".join(["---"] * len(fields)) + " |",
        ]
        for row in plan.get("summary_rows", plan["rows"]):
            source = next(
                (value for value in sources if value["hostname"] == row["hostname"]),
                None,
            )
            values = [
                row["hostname"],
                row["ip"],
                row["infrastructure"],
                ",".join(row["fabric_ids"]),
                row["site"],
                row["role"],
                source["collected_at"] if source else "",
                source["record_id"] if source else "",
                "included" if source else "missing",
            ]
            # Spreadsheet consumers must never interpret a field as a formula.
            values = [
                "'" + value if value.startswith(("=", "+", "-", "@")) else value
                for value in values
            ]
            writer.writerow(values)
            markdown.append(
                "| "
                + " | ".join(
                    value.replace("|", "\\|").replace("\n", " ") for value in values
                )
                + " |"
            )
        put("device-summary.csv", stream.getvalue().encode())
        put("device-summary.md", ("\n".join(markdown) + "\n").encode())
    put(
        "README.txt",
        (b"Sensitive verbatim Config; logs remain sanitized. " if plan.get("config_content", "sanitized") == "verbatim" else b"Sanitized saved data. ") + b"Per-device collection times may differ. No device access was performed.\n",
    )
    manifest = dict(
        api_version="alred/v1",
        kind="CollectionExportManifest",
        schema_version=1,
        scope_id=plan["scope_id"],
        inventory_revision=plan["inventory_revision"],
        source_snapshot=plan["snapshot"],
        excluded=plan["excluded"],
        sources=sources,
        sanitized=plan.get("config_content", "sanitized") == "sanitized",
        config_content=plan.get("config_content", "sanitized"),
        files={
            path: dict(size=data.stat().st_size, sha256=file_digest(data))
            for path, data in sorted(result.items())
        },
    )
    validate_document(manifest, kind="CollectionExportManifest")
    return result, manifest


def create(
    service, plan, output, *, max_bytes=1024**3, dry_run=False, check=lambda: None
):
    with tempfile.TemporaryDirectory(
        prefix="export-", dir=service.catalog.path("staging")
    ) as staging:
        return _create(service, plan, output, Path(staging), max_bytes, dry_run, check)


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _create(service, plan, output, staging, max_bytes, dry_run, check):
    check()
    if max_bytes <= 0:
        fail("サイズ上限は正の整数で指定してください。")
    estimate = sum(
        service.catalog.load(entry["record_id"])["object"]["size"]
        for entry in plan["snapshot"]["entries"]
        if entry["record_id"]
    )
    service.catalog.capacity(min(estimate, max_bytes) * 2 + 65536)
    result, manifest = members(service, plan, staging, max_bytes, check)
    metadata = encoded(manifest)
    total = sum(raw.stat().st_size for raw in result.values()) + len(metadata)
    if max_bytes <= 0 or total > max_bytes or len(metadata) > MAX_MANIFEST:
        fail("ZIP の非圧縮サイズまたは manifest の上限を超えています。")
    if dry_run:
        return dict(
            manifest=manifest, source_bytes=total, incomplete=bool(plan["excluded"])
        )
    destination = Path(output).absolute()
    if (
        destination.suffix.lower() != ".zip"
        or destination.exists()
        or any(path.is_symlink() for path in [destination, *destination.parents])
    ):
        fail("出力は既存 file と重複しない .zip path にしてください。")
    service.catalog.capacity(total * 2 + 65536)
    usage = __import__("shutil").disk_usage(destination.parent)
    if usage.free - total * 2 <= max(1024**3, int(usage.total * 0.02)):
        fail("ZIP 出力先の保護空き容量を確保できません。")
    fd, temporary = tempfile.mkstemp(prefix=".alred-export-", dir=destination.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            metadata_path = staging / "manifest.json"
            metadata_path.write_bytes(metadata)
            metadata_path.chmod(0o600)
            for path, data in sorted(
                {**result, "manifest.json": metadata_path}.items()
            ):
                item = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_DEFLATED
                item.external_attr = (stat.S_IFREG | 0o600) << 16
                with data.open("rb") as source, archive.open(item, "w") as member:
                    while chunk := source.read(1024 * 1024):
                        check()
                        service.catalog.capacity(2 * 1024**2)
                        member.write(chunk)
        if Path(temporary).stat().st_size > max_bytes:
            fail("完成 ZIP が上限を超えています。")
        verify(temporary, max_bytes=max_bytes, check=check)
        with open(temporary, "rb") as stream:
            os.fsync(stream.fileno())
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        # Atomic no-clobber publication; temporary is removed immediately.
        check()
        os.link(temporary, destination)
        Path(temporary).unlink()
        directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return dict(
            output=str(destination),
            sha256=digest,
            source_bytes=total,
            incomplete=bool(plan["excluded"]),
        )
    finally:
        Path(temporary).unlink(missing_ok=True)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("ZIP manifest に重複したキーがあります。")
        result[key] = value
    return result


def verify_sources(manifest):
    snapshot = manifest["source_snapshot"]
    digest_input = {key: value for key, value in snapshot.items() if key != "id"}
    if (
        snapshot["scope_id"] != manifest["scope_id"]
        or sha(encoded(digest_input)) != snapshot["id"]
    ):
        fail("固定 snapshot の scope または hash が一致しません。")
    entries = {}
    for entry in snapshot["entries"]:
        key = (entry["device_id"], entry["kind"])
        if key in entries:
            fail("固定 snapshot に機器・種別の重複があります。")
        entries[key] = entry
    seen = set()
    for source in manifest["sources"]:
        hostname = safe_name(source["hostname"])
        member = source["member"]
        kind = (
            "config"
            if member == f"config/{hostname}.cfg"
            else "log"
            if member == f"logs/{hostname}.txt"
            else None
        )
        entry = entries.get((source["device_id"], kind))
        if (
            kind is None
            or member in seen
            or member not in manifest["files"]
            or source["hostname"] in manifest["excluded"]
            or entry is None
            or entry["record_id"] != source["record_id"]
            or entry["collected_at"] != source["collected_at"]
        ):
            fail("ZIP の機器・参照世代・member が一致しません。")
        seen.add(member)
    expected = {
        member
        for member in manifest["files"]
        if member.startswith(("config/", "logs/"))
    }
    if not seen or seen != expected:
        fail("ZIP member の取得元が不足しています。")


def verify(path, *, max_bytes=1024**3, check=lambda: None):
    check()
    if max_bytes <= 0:
        fail("サイズ上限は正の整数で指定してください。")
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [item.filename for item in infos]
        if (
            len(names) != len(set(names))
            or len(names) > 30005
            or sum(item.file_size for item in infos) > max_bytes
        ):
            fail("ZIP の重複 member・件数・サイズ上限を確認してください。")
        if (
            "manifest.json" not in names
            or archive.getinfo("manifest.json").file_size > MAX_MANIFEST
        ):
            fail("ZIP manifest がありません。")
        for item in infos:
            if (
                Path(item.filename).is_absolute()
                or ".." in Path(item.filename).parts
                or "\\" in item.filename
                or item.is_dir()
                or stat.S_ISLNK(item.external_attr >> 16)
            ):
                fail("ZIP member path が不正です。")
        manifest = json.loads(
            archive.read("manifest.json"), object_pairs_hook=unique_object
        )
        try:
            validate_document(manifest, kind="CollectionExportManifest")
        except (DocumentValidationError, UnsupportedSchemaError) as exc:
            raise CatalogError(
                "COLLECTION_EXPORT_INVALID", "ZIP manifest schema が不正です。"
            ) from exc
        if (
            manifest.get("kind") != "CollectionExportManifest"
            or manifest.get("schema_version") != 1
            or manifest.get("sanitized") != (manifest.get("config_content", "sanitized") == "sanitized")
            or not isinstance(manifest.get("files"), dict)
        ):
            fail("ZIP manifest schema が不正です。")
        if set(names) != set(manifest["files"]) | {"manifest.json"}:
            fail("ZIP member と manifest が一致しません。")
        verify_sources(manifest)
        for name, metadata in manifest["files"].items():
            check()
            if (
                len(Path(name).parts) > 2
                or not isinstance(metadata, dict)
                or set(metadata) != {"size", "sha256"}
            ):
                fail("ZIP member metadata が不正です。")
            allowed = (
                name in {"README.txt", "device-summary.csv", "device-summary.md"}
                or name.startswith("config/")
                and name.endswith(".cfg")
                or name.startswith("logs/")
                and name.endswith(".txt")
            )
            if not allowed:
                fail("未対応の ZIP member です。")
            digest = hashlib.sha256()
            total = 0
            with archive.open(name) as stream:
                while chunk := stream.read(1024**2):
                    check()
                    total += len(chunk)
                    if total > max_bytes:
                        fail("ZIP member が上限を超えています。")
                    digest.update(chunk)
            if total != metadata["size"] or digest.hexdigest() != metadata["sha256"]:
                fail("ZIP member の hash が一致しません。")
            if name.startswith("logs/") or name.startswith("config/") and manifest["sanitized"]:
                from .collection_log_export import scan

                with archive.open(name) as stream:
                    if scan(stream, check=check):
                        fail("ZIP 内に秘密値候補があります。")
        return manifest


def run(args):
    import sys
    from .project import ProjectError
    from .config_body import ConfigBodyError
    from .runtime_locks import LockError

    try:
        if args.collection_export_action in {"inspect", "verify"}:
            manifest = verify(args.input, max_bytes=args.max_export_size_mib * 1024**2)
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
            return 0
        service = ProjectCollections(args.project_dir)
        if args.source_snapshot:
            if (
                args.target_hosts is not None
                or args.include is not None
                or args.with_device_summary
                or args.on_missing is not None
                or args.config_content is not None
            ):
                fail("source snapshot の対象・取得内容・欠損方針は上書きできません。")
            plan = load_plan(service, args.source_snapshot)
        else:
            targets = (
                args.target_hosts.split(",") if args.target_hosts is not None else None
            )
            rows = select_rows(
                service.state, targets=targets, match_mode=args.target_hosts_match
            )
            plan = prepare(
                service,
                rows=rows,
                include=args.include or "all",
                config_content=args.config_content or "sanitized",
                with_device_summary=args.with_device_summary,
                on_missing=args.on_missing or "error",
            )
        if not args.output and not args.dry_run:
            fail("--output または --dry-run を指定してください。")
        result = create(
            service,
            plan,
            args.output,
            max_bytes=args.max_export_size_mib * 1024**2,
            dry_run=args.dry_run,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["incomplete"]:
            raise SystemExit(1)
        return 0
    except (CatalogError, ProjectError, ConfigBodyError, LockError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    except (OSError, zipfile.BadZipFile, UnicodeError, json.JSONDecodeError):
        print(
            "COLLECTION_EXPORT_INVALID: 入出力 file の形式・権限・容量を確認してください。",
            file=sys.stderr,
        )
        raise SystemExit(2) from None


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "collection-export",
        help="Export saved Configs and per-host logs (sanitized by default) without device access",
    )
    commands = parser.add_subparsers(dest="collection_export_action", required=True)
    from .report_export import add_parser as add_report_parser

    add_report_parser(commands)
    create_parser = commands.add_parser("create")
    source = create_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--latest", action="store_true")
    source.add_argument("--source-snapshot")
    create_parser.add_argument("--project-dir", required=True)
    create_parser.add_argument("--config-content", choices=["sanitized", "verbatim"], help="Config content mode (default: sanitized; verbatim may contain secrets)")
    create_parser.add_argument("--include", choices=["all", "config", "logs"])
    create_parser.add_argument("--target-hosts")
    create_parser.add_argument(
        "--target-hosts-match", choices=["exact", "contains"], default=None
    )
    create_parser.add_argument("--with-device-summary", action="store_true")
    create_parser.add_argument("--on-missing", choices=["error", "skip-host"])
    create_parser.add_argument("--output")
    create_parser.add_argument("--dry-run", action="store_true")
    for command in [
        create_parser,
        commands.add_parser("inspect"),
        commands.add_parser("verify"),
    ]:
        if command is not create_parser:
            command.add_argument("--input", required=True)
        command.add_argument("--max-export-size-mib", type=int, default=1024)
        command.set_defaults(func=run)
