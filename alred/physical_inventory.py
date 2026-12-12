"""Offline installation observations from immutable collection inputs."""

import csv
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat

import yaml

from .collection_catalog import CatalogError, encoded, sha
from .location_codec import DEFAULT_RULES, VERSION, evaluate, extract, validate_rules
from .operation import atomic_write_bytes
from .portable_evidence import load_collection_command_inputs
from .health.parsers import parse_nxos_command, ParserError
from .health.device_summary import _primary_serial
from .report_export import write_report

COLUMNS = [
    "DeviceID",
    "Hostname",
    "Region",
    "DataCenterName",
    "Floor",
    "Room",
    "Rack",
    "Start-Unit-Number",
    "End-Unit-Number",
    "Power-A",
    "Power-B",
    "SerialNumber",
    "Model",
    "Height-U",
    "LocationStatus",
    "SerialStatus",
    "ConfigObservedAt",
    "InventoryObservedAt",
]
FIELD_COLUMNS = dict(
    region="Region",
    dc="DataCenterName",
    floor="Floor",
    room="Room",
    rack="Rack",
    start="Start-Unit-Number",
    end="End-Unit-Number",
    powerA="Power-A",
    powerB="Power-B",
)


def fail(message):
    raise CatalogError("PHYSICAL_INVENTORY_INPUT", message)


def read_rules(path, validator=validate_rules):
    from .project import load_text

    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail("location 規則に symlink は使用できません。")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                fail("location 規則は通常ファイルにしてください。")
            raw = stream.read(65537)
        if len(raw) > 65536:
            fail("location 規則は 64 KiB 以下にしてください。")
        if any(
            isinstance(
                t,
                (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken),
            )
            for t in yaml.scan(raw)
        ):
            fail("規則の YAML に alias・anchor・tag は使用できません。")
        return validator(load_text(raw.decode("utf-8")))
    except yaml.YAMLError as exc:
        raise CatalogError(
            "PHYSICAL_INVENTORY_INPUT", "規則の YAML 構文を確認してください。"
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise CatalogError(
            "PHYSICAL_INVENTORY_INPUT",
            "location 規則の保存先・権限・UTF-8 を確認してください。",
        ) from exc


def observations(source, identities, rules=DEFAULT_RULES, *, check=lambda: None):
    validate_rules(rules)
    manifest = yaml.safe_load(source.collection_manifest.read_text())
    inputs = load_collection_command_inputs(
        source, {"running_config", "inventory", "show_version"}
    )
    if set(manifest["spec"]["hosts"]) != set(identities) or len(
        set(identities.values())
    ) != len(identities):
        fail("設置情報の対象と固定台帳の機器 ID が一致しません。")
    rows, pending = [], []
    for host, device in sorted(identities.items()):
        check()
        metadata = manifest["spec"]["hosts"][host]
        config = inputs["running_config"].get(host)
        invalid_encoding = False
        try:
            text = (
                config.decode("utf-8", errors="strict") if config is not None else None
            )
        except UnicodeError:
            text, invalid_encoding = None, True
        value = extract(text)
        supported = metadata.get("platform", metadata.get("device_type")) in {
            "nxos",
            "cisco_nxos",
        }
        if not supported:
            value["status"] = "unsupported"
        elif (
            invalid_encoding
            or text is not None
            and (
                not re.search(r"^hostname\s+\S+", text, re.MULTILINE)
                or not re.search(r"^version\s+\S+", text, re.MULTILINE)
            )
        ):
            value["status"] = "config_unrecognized"
        row = {column: "UNKNOWN" for column in COLUMNS}
        row.update(
            DeviceID=device,
            Hostname=host,
            LocationStatus=value["status"],
            SerialStatus="not_collected",
        )
        row["provenance"] = dict(
            config=metadata.get("commands", {}).get("running_config"),
            inventory=metadata.get("commands", {}).get("inventory"),
            location_line_numbers=value["line_numbers"],
            parser_version=VERSION,
        )
        for column, command in (
            ("ConfigObservedAt", "running_config"),
            ("InventoryObservedAt", "inventory"),
        ):
            row[column] = (
                metadata.get("commands", {}).get(command, {}).get("collected_at")
                or "UNKNOWN"
            )
        common = {}
        if not supported:
            row["SerialStatus"] = "unsupported"
        for command in ("show_version", "inventory") if supported else ():
            body = inputs[command].get(host)
            if body is not None:
                try:
                    parsed, _ = parse_nxos_command(command, body.decode("utf-8"))
                    common.update(parsed)
                    if command == "inventory":
                        row["SerialStatus"] = "parsed"
                except (ParserError, UnicodeError):
                    if command == "inventory":
                        row["SerialStatus"] = "unrecognized"
        row["Model"] = common.get("system", {}).get("model") or "UNKNOWN"
        row["SerialNumber"] = _primary_serial(common)
        if row["SerialStatus"] == "parsed" and row["SerialNumber"] == "UNKNOWN":
            row["SerialStatus"] = "unresolved"
        rows.append(row)
        if value["status"] == "pending":
            pending.append((row, value["value"]))
    for start in range(0, len(pending), 1000):
        batch = pending[start : start + 1000]
        result = evaluate(rules, [value for _, value in batch], check=check)
        for (row, _), item in zip(batch, result, strict=True):
            row["LocationStatus"] = item["status"]
            row["provenance"]["rule_id"] = item["rule_id"]
            if item["status"] == "parsed":
                row.update({FIELD_COLUMNS[k]: v for k, v in item["fields"].items()})
                row["Height-U"] = row["End-Unit-Number"] - row["Start-Unit-Number"] + 1
    # These are potential overlaps: front/rear placement has not been confirmed.
    racks, warnings = {}, []
    for row in rows:
        if row["LocationStatus"] == "parsed":
            rack = tuple(
                row[k] for k in ("Region", "DataCenterName", "Floor", "Room", "Rack")
            )
            for other in racks.setdefault(rack, []):
                if max(row["Start-Unit-Number"], other["Start-Unit-Number"]) <= min(
                    row["End-Unit-Number"], other["End-Unit-Number"]
                ):
                    warnings.append(
                        dict(
                            code="LOCATION_U_OVERLAP",
                            devices=[other["DeviceID"], row["DeviceID"]],
                            message="同じラックの U 範囲が重複しています。設置面・実位置を確認してください。",
                        )
                    )
            racks[rack].append(row)
    return dict(
        schema_version=1,
        parser_version=VERSION,
        rules_sha256=sha(encoded(rules)),
        source_manifest_sha256=sha(source.collection_manifest.read_bytes()),
        rows=rows,
        warnings=warnings,
        status="complete"
        if all(
            r["LocationStatus"] == "parsed" and r["SerialStatus"] == "parsed"
            for r in rows
        )
        and not warnings
        else "partial",
    )


def write_observations(directory, report, *, check=lambda: None):
    root = Path(directory)
    if any(p.is_symlink() for p in (root, *root.parents)):
        fail("帳票保存先に symlink は使用できません。")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = io.StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow(COLUMNS)
    writer.writerows([r[c] for c in COLUMNS] for r in report["rows"])
    raw = data.getvalue().encode()
    for suffix, format in (("csv", "csv"), ("md", "markdown")):
        check()
        output = io.BytesIO()
        write_report(
            io.BytesIO(raw),
            output,
            input_format="csv",
            format=format,
            check=lambda _: check(),
        )
        atomic_write_bytes(
            root, root / ("physical-locations." + suffix), output.getvalue()
        )
    atomic_write_bytes(root, root / "physical-locations.json", encoded(report))
    return root


def run_extract(args):
    from types import SimpleNamespace
    from .topology_catalog import initialize
    from .runtime_locks import LockRoot
    from .runtime_capacity import inspect_capacity

    root = Path(args.output_dir).absolute()
    if any(p.is_symlink() for p in (root, *root.parents)):
        fail("帳票保存先に symlink は使用できません。")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def check():
        getattr(args, "_physical_checkpoint", lambda: None)()
        if inspect_capacity(root, 64 * 1024**2)["status"] not in {"ok", "warning"}:
            raise CatalogError(
                "RUNTIME_CAPACITY_HOLD", "帳票生成の空き容量を確保してください。"
            )

    check()
    rules = DEFAULT_RULES
    source = Path(args.location_rules or "location-rules.yaml")
    if args.location_rules or source.exists() or source.is_symlink():
        rules = read_rules(source)
    lease = LockRoot(root / ".locks").acquire(
        ["output:physical-inventory"], "offline-analysis"
    )
    try:
        ident = secrets.token_hex(16)
        folder = root / "generations" / ident
        if any(p.is_symlink() for p in (folder, *folder.parents)):
            fail("帳票保存先に symlink は使用できません。")
        folder.mkdir(mode=0o700, parents=True)
        fixed = SimpleNamespace(
            project_dir=args.project_dir,
            source_snapshot=args.source_snapshot,
            latest_per_device=args.latest_per_device,
            target_hosts=args.target_hosts,
            target_hosts_match=args.target_hosts_match,
            at_or_before=args.at_or_before,
            output_dir=str(folder),
        )
        initialize(fixed, check=check)
        plan = json.loads(Path(fixed._catalog_snapshot).read_text())
        from .project_collections import ProjectCollections

        project = ProjectCollections(args.project_dir)
        identities = {
            r["hostname"]: project.device(r["hostname"]) for r in plan["rows"]
        }
        report = observations(fixed._catalog_source, identities, rules, check=check)
        write_observations(folder, report, check=check)
        check()
        atomic_write_bytes(
            folder,
            folder / "location-rules.yaml",
            yaml.safe_dump(rules, allow_unicode=True).encode(),
        )
        artifacts = {
            name: sha((folder / name).read_bytes())
            for name in (
                "physical-locations.csv",
                "physical-locations.md",
                "physical-locations.json",
                "location-rules.yaml",
            )
        }
        if args.physical_command == "render-location-config":
            from .location_plan import (
                prepare as prepare_location,
                write as write_location,
                read_csv,
            )

            rows = read_csv(args.locations)
            generated = prepare_location(
                fixed._catalog_source,
                identities,
                rows,
                rules,
                rule_id=args.location_output_rule,
                check=check,
            )
            written = write_location(folder, generated, check=check)
            for name in [
                "location-plan.json",
                "location-config.zip",
                "location-rollback.zip",
                *written["files"],
            ]:
                artifacts[name] = sha((folder / name).read_bytes())
            report["status"] = "complete"
        pointer = dict(
            schema_version=1,
            generation=ident,
            status=report["status"],
            artifacts=artifacts,
        )
        check()
        atomic_write_bytes(root, root / "current.json", encoded(pointer))
        print(json.dumps(dict(pointer, directory=str(folder)), ensure_ascii=False))
        return 0 if report["status"] == "complete" else 1
    finally:
        lease.release()


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "physical-inventory",
        help="Generate installation observations from saved inputs; no device access",
    )
    commands = parser.add_subparsers(dest="physical_command", required=True)
    for name, help_text in (
        ("extract", "Extract versioned location CSV, Markdown and JSON"),
        (
            "render-location-config",
            "Generate per-host location Config and separate rollback ZIP; no device access",
        ),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--project-dir", required=True)
        sources = command.add_mutually_exclusive_group(required=True)
        sources.add_argument("--source-snapshot")
        sources.add_argument("--latest-per-device", action="store_true")
        command.add_argument("--target-hosts", nargs="+")
        command.add_argument(
            "--target-hosts-match", choices=["exact", "contains"], default=None
        )
        command.add_argument("--at-or-before")
        command.add_argument("--location-rules")
        command.add_argument(
            "--output-dir",
            default="output/physical-inventory"
            if name == "extract"
            else "output/location-plan",
        )
        if name == "render-location-config":
            command.add_argument(
                "--locations",
                required=True,
                help="Planned CSV: DeviceID,Hostname and nine location fields",
            )
            command.add_argument("--location-output-rule")
        command.set_defaults(func=run_extract)
