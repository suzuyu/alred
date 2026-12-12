"""Pinned per-device inputs for the existing diagram pipeline; no Web dependency."""

from pathlib import Path
import secrets
import yaml

from .collection_catalog import encoded
from .evidence_catalog import load_plan, prepare, materialize
from .inventory_export import select_rows
from .portable_evidence import EvidenceCollectionSource
from .project_collections import ProjectCollections
from .runtime_capacity import inspect_capacity
from .collection_catalog import CatalogError


def selected(args):
    return bool(
        getattr(args, "source_snapshot", None)
        or getattr(args, "latest_per_device", False)
    )


def initialize(args, check=lambda: None):
    supplement=bool(getattr(args,"supplement_missing",False))
    if (supplement or getattr(args,"supplement_source_snapshot",None)) and not (supplement and getattr(args,"evidence_package",None) and getattr(args,"project_dir",None)):
        raise CatalogError("TOPOLOGY_CATALOG_INPUT", "Package 補完には --evidence-package、--supplement-missing、--project-dir が必要です。")
    if getattr(args, "include_dci_boundaries", False) and not selected(args):
        if not getattr(args, "evidence_package", None):
            raise CatalogError("TOPOLOGY_CATALOG_INPUT", "DCI 境界は保存済み Project 入力または検証済み Evidence Package から生成してください。")
        from .portable_evidence import resolve_imported_dci_boundaries, resolve_imported_collection_source
        document, path = resolve_imported_dci_boundaries(
            args.evidence_package, acknowledge_sensitive_config=getattr(args, "acknowledge_sensitive_config", False), required=True
        )
        _, identities = resolve_imported_collection_source(
            args.evidence_package, acknowledge_sensitive_config=getattr(args, "acknowledge_sensitive_config", False)
        )
        args._dci_boundary_domains = document["domains"]
        args._dci_boundary_selected_hosts = sorted(identities)
        args._dci_boundary_source = str(path)
        args._dci_observations = []
    if getattr(args,'evidence_package',None) and (supplement or getattr(args,'target_hosts',None) is not None or getattr(args,'target_hosts_match',None) is not None):
        from .topology_package_selection import initialize as initialize_package
        initialize_package(args,check)
        return
    if not selected(args):
        if any(
            getattr(args, k, None)
            for k in ("project_dir", "target_hosts", "target_hosts_match", "at_or_before")
        ):
            raise CatalogError(
                "TOPOLOGY_CATALOG_INPUT",
                "catalog 用オプションには --latest-per-device または --source-snapshot を指定してください。",
            )
        return
    if getattr(args, "_catalog_source", None):
        return
    if not args.project_dir or any(
        getattr(args, k, None)
        for k in (
            "input",
            "input_candidates",
            "hosts",
            "link_diagnostics",
            "evidence_package",
            "running_config_import",
            "latest_operation",
            "change_id",
        )
    ):
        raise CatalogError(
            "TOPOLOGY_CATALOG_INPUT",
            "catalog 入力には --project-dir が必要です。他の入力元と併用できません。",
        )
    service = ProjectCollections(args.project_dir)
    if args.source_snapshot:
        if args.target_hosts or getattr(args, "target_hosts_match", None) is not None or args.at_or_before:
            raise CatalogError(
                "TOPOLOGY_CATALOG_INPUT",
                "固定 snapshot と対象・時刻の再指定は併用できません。",
            )
        plan = load_plan(service, args.source_snapshot)
    else:
        rows = select_rows(
            service.state, targets=args.target_hosts, match_mode=args.target_hosts_match
        )
        plan = prepare(service, rows=rows, at_or_before=args.at_or_before,
                       include_dci_boundaries=getattr(args, "include_dci_boundaries", False))
    output = Path(args.output_dir).absolute()
    if any(p.is_symlink() for p in (output, *output.parents)):
        raise CatalogError(
            "TOPOLOGY_CATALOG_INPUT", "出力先に symlink は使用できません。"
        )
    size = sum(
        service.catalog.load(e["record_id"])["object"]["size"]
        for e in plan["snapshot"]["entries"]
        if e["record_id"]
    )
    parent = output
    while not parent.exists():
        parent = parent.parent

    def capacity():
        check()
        if inspect_capacity(parent, size * 3 + 64 * 1024**2)["status"] not in {
            "ok",
            "warning",
        }:
            raise CatalogError(
                "TOPOLOGY_CATALOG_CAPACITY", "構成図作成の作業容量を確保できません。"
            )

    capacity()
    source = output / "sources" / secrets.token_hex(16)
    source.mkdir(parents=True, mode=0o700)
    manifest, missing = materialize(service, plan, source, check=capacity)
    fixed = source / "source-snapshot.json"
    fixed.write_bytes(encoded(plan))
    fixed.chmod(0o600)
    hosts = {
        r["hostname"]: dict(
            ansible_host=r["ip"],
            device_type=r["device_type"],
            group=r["role"],
            site=r["site"],
        )
        for r in plan["rows"]
    }
    inventory = source / "hosts.yaml"
    inventory.write_text(yaml.safe_dump(dict(all=dict(hosts=hosts))), encoding="utf-8")
    inventory.chmod(0o600)
    args._catalog_source = EvidenceCollectionSource(
        manifest, source, "catalog-snapshot"
    )
    args._catalog_snapshot = str(fixed)
    args._catalog_inventory = str(inventory)
    args._catalog_missing = missing
    if getattr(args,'include_dci_boundaries',False):
        args._dci_boundary_domains=plan['dci_boundaries']['domains'] if 'dci_boundaries' in plan else service.state.get('dci_domains',[])
        args._dci_boundary_selected_hosts=[r['hostname'] for r in plan['rows']]
        args._dci_observations=[]
        boundary=source/'dci-boundaries.json'
        boundary.write_bytes(encoded(dict(inventory_revision=service.state['current'],domains=args._dci_boundary_domains)))
        boundary.chmod(0o600)
        args._dci_boundary_source=str(boundary)
