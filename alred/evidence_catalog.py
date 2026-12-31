"""Fixed per-device catalog inputs for the existing portable evidence writer."""

from datetime import datetime
import json
import hashlib
from pathlib import Path
import tempfile
import os
import stat

from .collection_catalog import CatalogError, encoded, sha, name, timestamp
from .inventory_export import select_rows
from .log_command_index import load as load_index
from .portable_evidence import create_evidence_package
from .project_collections import ProjectCollections
from .schema import validate_document


def fail(message):
    raise CatalogError("EVIDENCE_CATALOG_INPUT", message)


def prepare(service, *, rows=None, at_or_before=None, include_dci_boundaries=False):
    rows = select_rows(service.state) if rows is None else rows
    if not rows or any(service.rows.get(r["hostname"]) != r for r in rows):
        fail("公開台帳と対象機器が一致しません。")
    snapshot = service.catalog.snapshot(
        [service.device(r["hostname"]) for r in rows], at_or_before=at_or_before
    )
    plan = dict(
        schema_version=1,
        kind="EvidenceCatalogInput",
        scope_id=service.catalog.scope_id,
        inventory_revision=service.state["current"],
        rows=rows,
        snapshot=snapshot,
    )
    plan = dict(plan, id=sha(encoded(plan)))
    return with_dci_boundaries(service, plan) if include_dci_boundaries else plan


def with_dci_boundaries(service, plan):
    from .dci_portable import build

    value = dict(plan, dci_boundaries=build(
        service.state.get("dci_domains", []),
        [r["hostname"] for r in plan["rows"]],
        service.state["current"],
    ))
    value["id"] = sha(encoded({k: v for k, v in value.items() if k != "id"}))
    return value


def validate(service, plan):
    if (
        not isinstance(plan, dict)
        or set(plan) - {"dci_boundaries"}
        != {
            "schema_version",
            "kind",
            "scope_id",
            "inventory_revision",
            "rows",
            "snapshot",
            "id",
        }
        or plan["schema_version"] != 1
        or plan["kind"] != "EvidenceCatalogInput"
        or plan["scope_id"] != service.catalog.scope_id
        or plan["inventory_revision"] != service.state["current"]
        or plan["id"] != sha(encoded({k: v for k, v in plan.items() if k != "id"}))
    ):
        fail("固定入力の Project・台帳版・hash が一致しません。")
    rows = plan["rows"]
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            not isinstance(r, dict)
            or not isinstance(r.get("hostname"), str)
            or service.rows.get(r["hostname"]) != r
            for r in rows
        )
    ):
        fail("固定入力の台帳を確認してください。")
    if "dci_boundaries" in plan:
        from .dci_portable import build, validate as validate_boundaries
        from .project import ProjectError
        selected = [r["hostname"] for r in rows]
        try:
            validate_boundaries(plan["dci_boundaries"], selected)
            if plan["dci_boundaries"] != build(service.state.get("dci_domains", []), selected, service.state["current"]):
                fail("固定 DCI 境界と公開台帳版の登録内容が一致しません。")
        except ProjectError as exc:
            fail(str(exc))
    identities = {service.device(r["hostname"]) for r in rows}
    snapshot = plan["snapshot"]
    if (
        len(identities) != len(rows)
        or not isinstance(snapshot, dict)
        or set(snapshot)
        != {"schema_version", "scope_id", "at_or_before", "entries", "id"}
        or type(snapshot.get("schema_version")) is not int
        or snapshot["schema_version"] != 1
        or snapshot.get("scope_id") != service.catalog.scope_id
        or snapshot.get("id")
        != sha(encoded({k: v for k, v in snapshot.items() if k != "id"}))
    ):
        fail("固定 snapshot の対象・hash が一致しません。")
    entries = snapshot.get("entries", [])
    cutoff = timestamp(snapshot["at_or_before"])
    if not isinstance(entries, list) or any(
        not isinstance(e, dict)
        or set(e) != {"device_id", "kind", "record_id", "collected_at"}
        or not isinstance(e["device_id"], str)
        or not isinstance(e["kind"], str)
        for e in entries
    ):
        fail("固定 snapshot の entry 形式が不正です。")
    if len(entries) != 2 * len(identities) or {
        (e.get("device_id"), e.get("kind")) for e in entries
    } != {(i, k) for i in identities for k in ("config", "log")}:
        fail("固定 snapshot の対象・成果物種別が一致しません。")
    for e in entries:
        if e["record_id"] is None:
            if e["collected_at"] is not None:
                fail("未取得 entry に取得時刻は指定できません。")
            continue
        if not isinstance(e["record_id"], str) or not isinstance(
            e["collected_at"], str
        ):
            fail("固定 record と取得時刻の形式が不正です。")
        collected = timestamp(e["collected_at"])
        if cutoff and collected > cutoff:
            fail("固定 record が指定した基準時刻より新しくなっています。")
        record = service.catalog.load(e["record_id"])
        if (
            record["device_id"] != e["device_id"]
            or record["kind"] != e["kind"]
            or record["status"] != "success"
            or record["collected_at"] != e["collected_at"]
        ):
            fail("固定 snapshot の record が一致しません。")
    return plan


def materialize(service, plan, directory, *, check=lambda: None):
    validate(service, plan)
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    entries = {(e["device_id"], e["kind"]): e for e in plan["snapshot"]["entries"]}
    hosts, times, missing = {}, [], []
    for row in plan["rows"]:
        check()
        host = name(row["hostname"])
        device = service.device(host)
        commands = {}
        for kind in ("log", "config"):
            entry = entries[device, kind]
            if entry["record_id"] is None:
                missing.append(dict(hostname=host, kind=kind))
                continue
            record = service.catalog.load(entry["record_id"])
            if kind == "config":
                ranges = [
                    dict(
                        id="running_config",
                        start=0,
                        end=record["object"]["size"],
                        sha256=record["object"]["sha256"],
                    )
                ]
            else:
                index = load_index(service.catalog, record)
                if index is None:
                    fail(
                        "ログの command 境界がありません。元 Manifest から再登録してください。"
                    )
                ranges = [
                    c
                    for c in index["commands"]
                    if c["status"] == "success" and c["id"] != "running_config"
                ]
            times.append(record["collected_at"])
            commands.update(
                _materialize_record(
                    service.catalog, record, ranges, root, host, check=check
                )
            )
        hosts[host] = dict(
            status="success" if commands else "failed",
            commands=commands,
            address=row["ip"],
            platform=row["device_type"],
        )
    if not times:
        fail("保存済みの成功データがありません。")
    manifest = dict(
        api_version="alred/v1",
        kind="CollectionManifest",
        metadata=dict(
            collection_id="catalog-" + plan["id"][:24],
            change_id="catalog-" + plan["id"][:24],
            phase="before",
            started_at=min(times),
            completed_at=max(times),
            timezone="UTC",
        ),
        spec=dict(profiles=[], hosts=hosts),
    )
    validate_document(manifest, kind="CollectionManifest")
    path = root / "collection-manifest.json"
    path.write_bytes(encoded(manifest))
    path.chmod(0o600)
    return path, missing


def _materialize_record(catalog, record, ranges, root, host, *, check):
    """Verify the whole object and selected command bodies with bounded memory."""
    obj = record["object"]
    path = catalog.object_path(obj["sha256"])
    catalog.safe(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    commands = {}
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.getuid()
            or before.st_mode & 0o077
            or before.st_size != obj["size"]
            or before.st_size > catalog.MAX_OBJECT
        ):
            fail("原本の形式・所有者・容量が一致しません。")
        digest = hashlib.sha256()
        position = 0

        def copy_until(end, output=None, body_digest=None):
            nonlocal position
            while position < end:
                check()
                chunk = source.read(min(1024**2, end - position))
                if not chunk:
                    fail("読取中に原本が短くなりました。")
                position += len(chunk)
                digest.update(chunk)
                if output is not None:
                    output.write(chunk)
                    body_digest.update(chunk)

        for entry in ranges:
            cid = name(entry["id"])
            copy_until(entry["start"])
            target = root / "raw" / host / (cid + ".txt")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            body_digest = hashlib.sha256()
            with os.fdopen(
                os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as output:
                copy_until(entry["end"], output, body_digest)
            if body_digest.hexdigest() != entry["sha256"]:
                fail("コマンド本文と境界情報の hash が一致しません。")
            commands[cid] = dict(
                status="success",
                collected_at=record["collected_at"],
                file=target.relative_to(root).as_posix(),
                sha256=entry["sha256"],
            )
        copy_until(obj["size"])
        after = os.fstat(source.fileno())
        if (
            source.read(1)
            or digest.hexdigest() != obj["sha256"]
            or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        ):
            fail("処理中に原本が変更されたか、hash が一致しません。")
    check()
    return commands


def create(
    service,
    plan,
    *,
    profile,
    output_dir,
    include_lab_groups=False,
    config_content="sanitized",
    disclosure_preset=None,
    acknowledge_sensitive_config=False,
    created_at=None,
    check=lambda: None,
):
    from .runtime_capacity import inspect_capacity

    validate(service, plan)
    groups = None
    if include_lab_groups:
        from .lab_groups import grouping
        groups = grouping(plan["rows"], service.state["plan"]["definitions"])
    parent = Path(output_dir).absolute()
    if any(p.is_symlink() for p in [parent, *parent.parents]):
        fail("出力先と親 directory に symlink は使用できません。")
    while not parent.exists():
        parent = parent.parent
    if not parent.is_dir():
        fail("出力先の親は directory にしてください。")
    source_bytes = sum(
        service.catalog.load(e["record_id"])["object"]["size"]
        for e in plan["snapshot"]["entries"]
        if e["record_id"]
    )

    def capacity(required=1024**2):
        check()
        if inspect_capacity(parent, required)["status"] not in {"ok", "warning"}:
            raise CatalogError(
                "EVIDENCE_CATALOG_CAPACITY",
                "出力先の作業容量・inode が保護下限を下回るか、容量を検査できません。",
            )

    capacity(source_bytes * 3 + 64 * 1024**2)
    with tempfile.TemporaryDirectory(
        prefix=".alred-evidence-catalog-", dir=parent
    ) as scratch:
        manifest, missing = materialize(service, plan, scratch, check=capacity)
        capacity()
        result = create_evidence_package(
            collection_manifest=manifest,
            raw_root=scratch,
            profile=profile,
            output_dir=output_dir,
            config_content=config_content,
            disclosure_preset=disclosure_preset,
            acknowledge_sensitive_config=acknowledge_sensitive_config,
            created_at=created_at or datetime.now().astimezone(),
            check=capacity,
            dci_boundaries=plan.get("dci_boundaries"),
            lab_groups=groups,
        )
        capacity()
        return dict(
            result,
            source_selection="catalog-snapshot",
            source_snapshot=plan["id"],
            missing=missing,
        )


def load_plan(service, source_snapshot):
    path = Path(source_snapshot).absolute()
    if any(p.is_symlink() for p in [path, *path.parents]):
        fail("固定入力には 16 MiB 以下の通常ファイルを指定してください。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024**2:
            fail("固定入力には 16 MiB 以下の通常ファイルを指定してください。")
        raw = stream.read(16 * 1024**2 + 1)
        if len(raw) > 16 * 1024**2:
            fail("固定入力が大きすぎます。")
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise CatalogError(
            "EVIDENCE_CATALOG_INPUT", "固定入力の JSON 形式を確認してください。"
        ) from exc
    return validate(service, document)


def from_args(args):
    service = ProjectCollections(args.project_dir)
    if args.source_snapshot:
        plan = load_plan(service, args.source_snapshot)
        if getattr(args, "include_dci_boundaries", False) and "dci_boundaries" not in plan:
            fail("固定入力に DCI 境界がありません。境界を含めて入力を再確認してください。")
    else:
        rows = select_rows(
            service.state, targets=args.target_hosts, match_mode=args.target_hosts_match
        )
        plan = prepare(service, rows=rows, at_or_before=args.at_or_before,
                       include_dci_boundaries=getattr(args, "include_dci_boundaries", False))
    return create(
        service,
        plan,
        profile=args.profile,
        include_lab_groups=getattr(args,"include_lab_groups",False),
        output_dir=args.output_dir,
        config_content=args.config_content,
        disclosure_preset=args.disclosure_preset,
        acknowledge_sensitive_config=args.acknowledge_sensitive_config,
    )


def prepare_sources(service, sources, *, rows, supplement=False):
    """Freeze records belonging to specified manifests, optionally filling only gaps.

    The caller authorizes the manifests and rows. This service has no Web dependency.
    Later observations never supplement an earlier source selection.
    """
    if not sources:
        fail("指定した収集結果に Collection Manifest がありません。")
    candidates = {}
    times = []
    selected_hosts = {r["hostname"] for r in rows}
    for source in sources:
        manifest = source["manifest"]
        validate_document(manifest, kind="CollectionManifest")
        metadata = manifest["metadata"]
        times.append(timestamp(metadata["completed_at"]))
        manifest_hash = sha(encoded(manifest))
        source_id = sha(
            encoded(
                [
                    source["source_store_id"],
                    metadata["collection_id"],
                    metadata["phase"],
                    manifest_hash,
                ]
            )
        )
        assigned = source.get("assigned_hosts", selected_hosts)
        for host in selected_hosts & assigned & set(manifest["spec"]["hosts"]):
            device = service.device(host)
            for kind in ("config", "log"):
                ident = sha(
                    encoded([service.catalog.scope_id, device, source_id, kind])
                )
                if not service.catalog.path("records/" + ident + ".json").exists():
                    with service.catalog.db() as db:
                        indexed = db.execute(
                            "SELECT 1 FROM records WHERE id=?", (ident,)
                        ).fetchone()
                    if indexed:
                        fail(
                            "指定収集の record が欠損しています。別世代へ補完せず、catalog を修復してください。"
                        )
                    continue
                record = service.catalog.load(ident)
                if record["status"] != "success":
                    continue
                if (
                    record["device_id"] != device
                    or record["hostname"] != host
                    or record["kind"] != kind
                    or record.get("provenance", {}).get("manifest_sha256")
                    != manifest_hash
                ):
                    fail("収集結果と共通 catalog の機器・取得元が一致しません。")
                key = (device, kind)
                prior = candidates.get(key)
                if (
                    prior
                    and prior["collected_at"] == record["collected_at"]
                    and prior["object"] != record["object"]
                ):
                    fail(
                        "同じ機器・時刻の成果物が複数あり内容が異なります。収集範囲を分けて確認してください。"
                    )
                if prior is None or (record["collected_at"], record["id"]) > (
                    prior["collected_at"],
                    prior["id"],
                ):
                    candidates[key] = record
    cutoff = max(times)
    plan = prepare(service, rows=rows, at_or_before=cutoff)
    selections = []
    for entry in plan["snapshot"]["entries"]:
        record = candidates.get((entry["device_id"], entry["kind"]))
        origin = "supplement" if supplement and entry["record_id"] else "missing"
        if record:
            if record["collected_at"] > cutoff:
                fail(
                    "指定した収集の完了時刻より新しい成果物があります。Manifest を確認してください。"
                )
            entry.update(record_id=record["id"], collected_at=record["collected_at"])
            origin = "selected"
        elif not supplement:
            entry.update(record_id=None, collected_at=None)
        selections.append(
            dict(device_id=entry["device_id"], kind=entry["kind"], origin=origin)
        )
    plan["snapshot"]["id"] = sha(
        encoded({k: v for k, v in plan["snapshot"].items() if k != "id"})
    )
    plan["id"] = sha(encoded({k: v for k, v in plan.items() if k != "id"}))
    validate(service, plan)
    return plan, selections
