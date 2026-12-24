"""Immutable topology jobs from the same catalog snapshot consumed by the CLI."""

import json
import shlex
import shutil

import yaml

from .collection_exports import CollectionExports, read_confirmation, failure
from .config import atomic_private, private_directory
from .offline_analysis import publish
from .evidence_packages import selected_sources
from .definition_editor import DEFAULTS, regular, source_lock, parse, validate
from ..evidence_catalog import prepare, prepare_sources, with_dci_boundaries
from ..collection_catalog import CatalogError, encoded
from ..device_identity import identity_issues
from ..project_collections import ProjectCollections


def enrich_connections(records, cable_report, mappings=None):
    from ..physical_cables import port
    from ..parsing import normalize_hostname

    def key(host, interface):
        return normalize_hostname(host, mappings or {}), port(interface)

    endpoint_details = {}
    for row in cable_report["confirmed"] + cable_report["candidates"]:
        for side in ("From", "To"):
            endpoint_details[key(row[side + "Hostname"], row[side + "Port"])] = dict(
                sfp=row[side + "SFP"], rated_gbps=row[side + "MaxGbps"],
                connector=row[side + "Connector"], observed_at=row[side + "InventoryObservedAt"],
                source="physical-cables.json", operational_speed=None,
            )
    for endpoint, details in cable_report.get("endpoint_observations", {}).items():
        host, interface = endpoint.split(":", 1)
        endpoint_details[key(host, interface)] = details
    def connection(link, kind):
        details = {}
        for endpoint in link["endpoints"]:
            host, interface = endpoint.split(":", 1)
            details[endpoint] = endpoint_details.get(key(host, interface), {})
        return dict(link, classification=kind, endpoint_details=details)

    return [connection(link, kind) for kind, links in records for link in links]


class TopologyGenerations(CollectionExports):
    kind = "topology-generate"
    permission = "secret_read"
    audit_prefix = "topology.generate"

    def __init__(self, inventory, jobs, settings=None):
        super().__init__(inventory, jobs)
        self.settings = settings

    def source_size(self, service, plan):
        if "package" not in plan: return super().source_size(service,plan)
        from ..topology_package_supplement import source_bytes
        return plan['package']['size']+(source_bytes(service,plan['supplement']) if 'supplement' in plan else 0)

    def plan(self, service, rows, body):
        issues = identity_issues(service.state["plan"], rows)
        if issues:
            host = next(iter(issues))
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                f"機器 ID 未確定 {len(issues)} 台（{host}）。{issues[host]} "
                "対象から外すか、機器台帳で対応を確認して公開後に再収集してください。",
            )
        if self.package:
            from .topology_package import plan
            return plan(service, rows, self.package, supplement=body.supplement_missing)
        if self.sources:
            fixed, origins = prepare_sources(
                service, self.sources, rows=rows, supplement=body.supplement_missing
            )
        else:
            fixed, origins = prepare(service, rows=rows), []
        fixed = with_dci_boundaries(service, fixed)
        return dict(
            snapshot=fixed["snapshot"],
            rows=rows,
            excluded=[],
            evidence=fixed,
            origins=origins,
            display_names={service.device(r["hostname"]): r["hostname"] for r in rows},
            source_paths={
                e["record_id"]: str(
                    service.catalog.object_path(
                        service.catalog.load(e["record_id"], verify_content=False)[
                            "object"
                        ]["sha256"]
                    )
                )
                for e in fixed["snapshot"]["entries"]
                if e["record_id"]
            },
        )

    def prepare(self, token, project, body):
        cable_plan = getattr(body, "cable_plan_csv", None)
        if cable_plan is not None:
            from ..cable_plan import parse as parse_cable_plan
            parse_cable_plan(cable_plan.encode())
        self.package = None
        if body.package_job:
            if body.source_job:
                failure("Package と収集結果は併用できません。", 422)
            from .topology_package import select
            self.package = select(self.jobs, token, project, body.package_job, body.acknowledge_sensitive_config)
        self.sources = (
            selected_sources(self.jobs, token, project, body.scope_id, body.source_job)
            if body.source_job
            else []
        )
        if body.supplement_missing and not (self.sources or self.package):
            failure("不足分の補完は収集結果または Package を指定した場合だけ選択できます。", 422)
        reply = super().prepare(token, project, body)
        path = self.root / (reply["confirmation"] + ".json")
        try:
            fixed = read_confirmation(path)
            payload = fixed["payload"]
            payload["topology_options"] = dict(
                direction=body.direction, min_confidence=body.min_confidence,
                include_logical_views=body.include_logical_views,
                include_overlay_service=body.include_overlay_service,
                include_materials=body.include_materials,
                materials_include_nodes=body.materials_include_nodes,
            )
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                if not self.jobs.permitted(db, actor["user_id"], payload):
                    failure("対象範囲の計画作成と機密情報閲覧の権限が必要です。", 403)
                _, project_service = self.inventory.registered(db, project)
            payload["project_hostnames"] = [r["hostname"] for r in project_service.inspect()["rows"]]
            definitions, definition_sources = {}, {}
            for kind, filename in (
                ("roles", "roles"),
                ("sites", "sites"),
                ("mappings", "mappings"),
                ("description_rules", "description-rules"),
                ("location_rules", "location-rules"),
                ("transceiver_catalog", "transceiver-catalog"),
                ("cable_colors", "cable-colors"),
            ):
                # Match the definition editor's persisted Project filename.
                project_filename = {
                    "location_rules": "location-rules",
                    "transceiver_catalog": "transceiver-catalog",
                    "cable_colors": "CableColor",
                }.get(kind, kind)
                source = project_service.path(f"settings/{project_filename}.yaml")
                with source_lock(self.store, source):
                    raw = regular(source)
                if raw is None and self.settings and kind in self.settings.definitions:
                    source = self.settings.definitions[kind]
                    with source_lock(self.store, source):
                        raw = regular(source)
                if raw is not None:
                    validate(kind, parse(raw))
                definitions[filename] = (
                    raw.decode("utf-8")
                    if raw is not None
                    else yaml.safe_dump(DEFAULTS[kind])
                )
                from .definition_editor import digest

                definition_sources[kind] = dict(
                    path=str(source) if raw is not None else None,
                    sha256=digest(definitions[filename].encode()),
                    builtin=raw is None,
                )
            if self.package:
                from .collection_exports import sha
                for name, raw in self.package["definitions"].items():
                    definitions[name] = raw
                    kind = name.replace("-", "_")
                    definition_sources[kind] = dict(package_id=self.package["package_id"], sha256=sha(raw.encode()), builtin=False, path=None)
            if cable_plan is not None:
                payload["cable_plan_csv"] = cable_plan
            payload["topology_definitions"] = definitions
            payload["topology_definition_sources"] = definition_sources
            reference = payload["plan"]["snapshot"]["at_or_before"]
            origins = {
                (v["device_id"], v["kind"]): v["origin"]
                for v in payload["plan"]["origins"]
            }
            payload["topology_selection"] = dict(
                reference_time=reference,
                entries=[
                    dict(
                        e,
                        hostname=payload["plan"]["display_names"][e["device_id"]],
                        source_path=payload["plan"]["source_paths"].get(e["record_id"]),
                        origin=origins.get((e["device_id"], e["kind"]), "latest"),
                        older=bool(
                            reference
                            and e["collected_at"]
                            and e["collected_at"] < reference
                            and origins.get((e["device_id"], e["kind"])) == "supplement"
                        ),
                    )
                    for e in reply["entries"]
                ],
            )
            folder = self.workspace_root / (reply["confirmation"] + ".workspace")
            from .audit_usage import require_capacity

            require_capacity(
                self.store, additional_bytes=payload["source_bytes"] * 4 + 64 * 1024**2
            )
            raw = encoded(fixed)
            if len(raw) > 4 * 1024**2:
                failure("固定 Package 入力が確認データ上限 4 MiB を超えています。", 413)
            write_inputs(folder, payload)
            atomic_private(path, raw)
            reply.update(
                cli=command(folder, payload, folder / "diagram"),
                hostnames=[r["hostname"] for r in payload["rows"]],
                missing=[e for e in reply["entries"] if not e["record_id"]],
                source_job=body.source_job,
                package_job=body.package_job,
                selection=payload["topology_selection"],
                definition_sources=definition_sources,
            )
            boundary = payload["plan"].get("dci_boundaries",payload["plan"].get("package", {}).get("dci_boundaries"))
            if boundary is None:
                boundary = payload["plan"].get("evidence", {}).get("dci_boundaries")
            if boundary is not None:
                reply["dci_boundary_domains"] = len(boundary["domains"])
            return reply
        except Exception:
            path.unlink(missing_ok=True)
            path.with_suffix(".plan").unlink(missing_ok=True)
            workspace = self.workspace_root / (reply["confirmation"] + ".workspace")
            if workspace.is_dir() and not workspace.is_symlink():
                shutil.rmtree(workspace)
            raise


def write_inputs(folder, payload, check=lambda: None):
    private_directory(folder)
    if "package" in payload["plan"]:
        from .topology_package import copy
        copy(folder, payload["plan"]["package"], check)
        if "supplement" in payload["plan"]:
            atomic_private(folder / "supplement-snapshot.json", encoded(payload["plan"]["supplement"]))
    else:
        atomic_private(folder / "source-snapshot.json", encoded(payload["plan"]["evidence"]))
    if payload["topology_options"].get("include_materials"):
        hosts = {r["hostname"]: dict(ansible_host=r["ip"], device_type=r["device_type"],
                                    group=r["role"], site=r["site"])
                 for r in payload["rows"]}
        atomic_private(folder / "materials-hosts.yaml", yaml.safe_dump(dict(all=dict(hosts=hosts))).encode())
    if "cable_plan_csv" in payload:
        atomic_private(folder / "cable-plan.csv", payload["cable_plan_csv"].encode())
    atomic_private(folder / "underlay-display.yaml", yaml.safe_dump(dict(logical_default_vrf=True, target_roles=sorted({r["role"] for r in payload["rows"]}))).encode())
    for name, content in payload["topology_definitions"].items():
        atomic_private(folder / (name + ".yaml"), content.encode())


def argv(folder, payload, output):
    options = payload["topology_options"]
    package = payload["plan"].get("package")
    source = (["--evidence-package", str(folder / "evidence" / package["package_id"])] +
              (["--acknowledge-sensitive-config"] if package["sensitive"] else []) +
              (["--target-hosts", *[r["hostname"] for r in payload["rows"]]] if "supplement" in payload["plan"] or {r["hostname"] for r in payload["rows"]} != set(package["hostnames"]) else []) +
              (["--supplement-missing","--project-dir",payload["project_root"],"--supplement-source-snapshot",str(folder/"supplement-snapshot.json")] if "supplement" in payload["plan"] else [])) if package else [
                  "--project-dir", payload["project_root"], "--source-snapshot", str(folder / "source-snapshot.json")]
    return [
        "generate-network-diagram",
        *source,
        *(['--include-dci-boundaries'] if not package or 'dci_boundaries' in package else []),
        "--output-dir",
        str(output),
        "--direction",
        options["direction"],
        "--min-confidence",
        options["min_confidence"],
        *(["--include-logical-topology"] if options.get("include_logical_views") else []),
        *([] if options.get("include_logical_views") or options.get("include_overlay_service") else ["--physical-only"]),
        "--underlay-config", str(folder / "underlay-display.yaml"),
        "--physical-inventory-only",
        "--include-vni-map",
        "--include-cables",
        *(["--cable-plan", str(folder / "cable-plan.csv")] if "cable_plan_csv" in payload else []),
        *(["--overlay-detail-limit", "20", "--overlay-detail-format", "markdown,drawio", "--all-graph", "--directions", options["direction"]] if options.get("include_overlay_service") else ["--no-overlay-service"]),
        "--log-file",
        str(folder / "generation.log"),
        *[
            v
            for name in payload["topology_definitions"]
            if not package or name not in {"mappings", "description-rules", "roles", "sites"}
            for v in ("--" + name, str(folder / (name + ".yaml")))
        ],
    ]


def materials_argv(folder, payload, output):
    options = payload["topology_options"]
    return [
        "generate-doc", "--input", str(output / "links_confirmed.csv"),
        "--link-diagnostics", str(output / "link-diagnostics.yaml"),
        "--hosts", str(folder / "materials-hosts.yaml"),
        "--roles", str(folder / "roles.yaml"), "--mappings", str(folder / "mappings.yaml"),
        "--direction", options["direction"], "--min-confidence", options["min_confidence"],
        *(["--include-nodes"] if options.get("materials_include_nodes") else []),
        "--output-clab", str(output / "materials" / "topology.clab.yaml"),
        "--output-md", str(output / "materials" / "topology-graph.md"),
        "--log-file", str(folder / "materials-generation.log"),
    ]


def command(folder, payload, output):
    commands = [shlex.join(["alred", *argv(folder, payload, output)])]
    if payload["topology_options"].get("include_materials"):
        commands.append(shlex.join(["alred", *materials_argv(folder, payload, output)]))
    return "cd " + shlex.quote(payload["project_root"]) + " &&\n" + " &&\n".join(commands)


def execute(folder, payload, check):
    from ..cli import (
        build_parser,
        prepare_topology_diagram_context,
        setup_logging,
        detect_node_role,
        get_role_priority,
        is_network_device_type,
        resolve_effective_site_grouping,
    )
    from ..render import build_topology_layout
    from ..topology_view import interactive_view
    from ..schema import source_sha256

    check()
    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("台帳が変更されています。入力を再確認してください。")
    private = folder / "private-inputs"
    write_inputs(private, payload, check)
    output = private / "diagram"
    args = build_parser().parse_args(argv(private, payload, output))
    # Common generator uses the same pinned raw data and policy files as replay CLI.
    args._topology_checkpoint = check
    from ..parsing import normalize_hostname
    mapping = yaml.safe_load(payload["topology_definitions"].get("mappings", "{}")) or {}
    selected_names = {normalize_hostname(r["hostname"], mapping) for r in payload["rows"]}
    known_names = {normalize_hostname(h, mapping) for h in payload.get("project_hostnames", selected_names)}
    external = []
    external_seen = set()
    def observed(lldp, descriptions):
        for source, records in (("lldp", lldp), ("description", descriptions)):
            for r in records:
                key = (source, r["src_node"], r["src_if"], r["dst_node"], r["dst_if"])
                if r["src_node"] in selected_names and r["dst_node"] not in known_names and key not in external_seen:
                    external_seen.add(key)
                    external.append(dict(endpoints=[r["src_node"] + ":" + r["src_if"], r["dst_node"] + ":" + (r["dst_if"] or "UNKNOWN")],
                                         classification="candidate", source=source, observed_host=r["src_node"]))
    args._topology_observations = observed
    args.func(args)
    check()
    materials = None
    if payload["topology_options"].get("include_materials"):
        private_directory(output / "materials")
        doc_args = build_parser().parse_args(materials_argv(private, payload, output))
        doc_args.func(doc_args)
        check()
        clab = yaml.safe_load((output / "materials/topology.clab.yaml").read_text())
        topology = clab["topology"]
        materials = dict(options=payload["topology_options"], nodes=topology.get("nodes", {}),
                         kinds=topology.get("kinds", {}), links=topology.get("links", []), files=[])
        for name in ("topology.clab.yaml", "topology-graph.md"):
            path = output / "materials" / name
            materials["files"].append(dict(path="report/materials/" + name, sha256=source_sha256(path)))
    args.output = str(output / "topology-graph.md")
    context = prepare_topology_diagram_context(
        args, setup_logging(args.log_file, False)
    )
    fields = (
        "rendered_links",
        "roles",
        "normalized_inventory_map",
        "normalized_mgmt_ip_map",
        "title",
        "extra_node_names",
        "node_address_map",
        "node_address_label_map",
        "node_address_lines_map",
        "link_label_map",
        "node_interface_label_map",
        "node_role_map",
        "node_site_map",
        "sites",
    )
    layout = build_topology_layout(
        **{k: context[k] for k in fields},
        candidate_links=context["rendered_candidate_links"],
        detect_node_role_func=detect_node_role,
        get_role_priority_func=get_role_priority,
        is_network_device_type_func=is_network_device_type,
        direction=args.direction,
        group_by_role=args.group_by_role,
        group_by_site=bool(context["node_site_map"]),
        add_comments=False,
    )
    model = interactive_view(layout)
    from ..cli import _effective_run_texts
    from ..topology_details import device_details
    details = device_details(_effective_run_texts(args), mapping)
    from ..logical_topology import catalog
    logical_catalog = catalog(_effective_run_texts(args), mapping)
    for entry in payload['topology_selection'].get('entries', []):
        host = normalize_hostname(entry['hostname'], mapping)
        if host in logical_catalog and entry.get('kind') in {'config', 'running_config'}:
            logical_catalog[host]['collected_at'] = entry.get('collected_at')
    bgp_sessions = []
    models = {"physical": model}
    logical_files = {}
    overlay_details = {}
    overlay_detail_files = {}
    overlay_detail_omitted = 0
    if payload["topology_options"].get("include_logical_views") or payload["topology_options"].get("include_overlay_service"):
        from copy import deepcopy
        from .topology_read import project_model, scoped_render_context
        from ..render import serialize_drawio_layout
        from ..cli import render_mermaid_context
        requested_views = (["underlay", "evpn", "logical-l3", "logical-l2"] if payload["topology_options"].get("include_logical_views") else [])
        if payload["topology_options"].get("include_overlay_service"):
            requested_views.append("overlay-service")
        for view in requested_views:
            check()
            view_args = deepcopy(args)
            view_args.view = view
            view_args.underlay = view == "underlay"
            view_context = prepare_topology_diagram_context(view_args, setup_logging(args.log_file, False))
            if view == "evpn":
                from ..topology_details import visible_bgp_sessions
                bgp_sessions = visible_bgp_sessions(view_context['evpn_model']['spec']['sessions'], selected_names)
                stamps = {normalize_hostname(e['hostname'], mapping): e.get('collected_at')
                          for e in payload['topology_selection'].get('entries', [])
                          if e.get('kind') == 'bgp_l2vpn_evpn_summary'}
                for session in bgp_sessions:
                    for observation in session['observations']:
                        if not observation.get('configured'):
                            observation['observed_at'] = stamps.get(observation['observer'])
            if view != "overlay-service":
                view_context = scoped_render_context(view_context, selected_names)
            view_group_by_site = (resolve_effective_site_grouping(args, context, setup_logging(args.log_file, False))
                                  if view == "overlay-service" else bool(view_context["node_site_map"]))
            view_layout = build_topology_layout(
                **{k: view_context[k] for k in fields},
                candidate_links=view_context["rendered_candidate_links"],
                detect_node_role_func=detect_node_role,
                get_role_priority_func=get_role_priority,
                is_network_device_type_func=is_network_device_type,
                direction=args.direction,
                group_by_role=args.group_by_role,
                group_by_site=view_group_by_site,
                add_comments=False,
                node_layout_rank_map=view_context.get("node_layout_rank_map"),
                align_role_nodes_with_direction=view == "overlay-service",
            )
            rendered = interactive_view(view_layout)
            if view == "overlay-service":
                rendered["logical_scope_hosts"] = sorted(r["hostname"] for r in payload["rows"])
                rendered["logical_display_hosts"] = sorted(selected_names)
                for node in rendered["nodes"]:
                    if node["data"]["hostname"] is not None:
                        node["data"]["logical_resource"] = True
            models[view] = project_model(rendered, selected_names, authorization_hosts={r["hostname"] for r in payload["rows"]}, require_logical_scope=view == "overlay-service")
            filename = view.replace("-", "_")
            logical_files[f"topology_{filename}.drawio"] = "\n".join(serialize_drawio_layout(view_layout)) + "\n"
            logical_files[f"topology_{filename}.md"] = "\n".join(render_mermaid_context(
                view_args, view_context, group_by_site=view_group_by_site,
            )) + "\n"
    if payload["topology_options"].get("include_overlay_service"):
        from ..overlay_service import overlay_service_detail_render_context, service_detail_filename
        from ..overlay_service_layout import build_overlay_service_detail_layout
        canonical = view_context["overlay_service_model"]["spec"]
        services = {str(item["service_id"]): item for item in canonical["services"]}
        selected = sorted(view_context["overlay_selected_ids"])
        overlay_detail_omitted = max(len(selected) - 20, 0)
        for service_id in selected[:20]:
            check()
            detail_context = overlay_service_detail_render_context(services[service_id], canonical["route_leaks"])
            detail_layout = build_overlay_service_detail_layout(
                detail_context, direction=args.direction,
                detect_node_role_func=detect_node_role,
                get_role_priority_func=get_role_priority,
                is_network_device_type_func=is_network_device_type,
            )
            detail_model = interactive_view(detail_layout)
            detail_model["logical_scope_hosts"] = sorted(r["hostname"] for r in payload["rows"])
            detail_model["logical_display_hosts"] = sorted(selected_names)
            for node in detail_model["nodes"]:
                if node["data"]["hostname"] is not None:
                    node["data"]["logical_resource"] = True
            overlay_details[service_id] = project_model(detail_model, selected_names,
                authorization_hosts={r["hostname"] for r in payload["rows"]}, require_logical_scope=True)
            for suffix in (".md", ".drawio"):
                filename = "overlay-services/" + service_detail_filename(service_id, suffix)
                overlay_detail_files[filename] = output / filename
    report = folder / "report"
    private_directory(report)
    # Logical files use the same projected context as the interactive view.
    # Raw input and unprojected model artifacts remain private.
    for name, text in logical_files.items():
        check()
        atomic_private(report / name, text.encode("utf-8"))
    if overlay_detail_files:
        private_directory(report / "overlay-services")
    artifacts = list(overlay_detail_files) + [
        "topology-graph.md",
        "topology-graph-all.drawio" if payload["topology_options"].get("include_overlay_service") else "topology-graph.drawio",
        "links_confirmed.csv",
        "links_candidates.csv",
        "mismatch-links.md",
        "link-diagnostics.yaml",
        "vni_gateway_map.csv",
        "vni_gateway_map.md",
        "physical-locations.csv",
        "physical-locations.md",
        "physical-locations.json",
        "physical-cables-confirmed.csv",
        "physical-cables-confirmed.md",
        "physical-cables-candidates.csv",
        "physical-cables-candidates.md",
        "physical-cables.json",
    ]
    if materials is not None:
        private_directory(report / "materials")
        artifacts += ["materials/topology.clab.yaml", "materials/topology-graph.md"]
    for name in artifacts:
        check()
        source = output / name
        shutil.copyfile(source, report / name)
        (report / name).chmod(0o600)
    diagnostics = yaml.safe_load((report / "link-diagnostics.yaml").read_text())
    from ..link_diagnostics import _recommended_check

    locations = json.loads((report / "physical-locations.json").read_text())
    cable_report = json.loads((report / "physical-cables.json").read_text())

    from ..topology_operational import read as read_operational
    operational_source = getattr(args, '_catalog_source', None)
    if not operational_source and getattr(args, 'evidence_package', None):
        from ..portable_evidence import resolve_imported_collection_source
        operational_source, _ = resolve_imported_collection_source(args.evidence_package, acknowledge_sensitive_config=bool(getattr(args, 'acknowledge_sensitive_config', False)))
    operational = read_operational(operational_source, mapping) if operational_source else {}
    if not bgp_sessions:
        from ..cli import _effective_evpn_summary_texts
        from ..evpn_diagram import build_evpn_control_plane_model
        from ..topology_details import visible_bgp_sessions
        summaries = _effective_evpn_summary_texts(args)
        if summaries:
            canonical_bgp = build_evpn_control_plane_model(
                {normalize_hostname(h, mapping): text for h,text in _effective_run_texts(args).items()},
                operational_summaries={normalize_hostname(h, mapping): text for h,text in summaries.items()})
            bgp_sessions = visible_bgp_sessions(canonical_bgp['spec']['sessions'], selected_names)

    from ..topology_details import ip_link_details
    value = dict(
        logical_catalog={h: v for h, v in logical_catalog.items() if h in selected_names},
        operational={h: v for h,v in operational.items() if h in selected_names},
        bgp_sessions=bgp_sessions,
        ip_links=ip_link_details(context["rendered_links"] + context["rendered_candidate_links"], details, mapping),
        location_config_supported="package" not in payload["plan"],
        locations=dict(status=locations["status"], warnings=locations["warnings"]),
        definition_sources=payload["topology_definition_sources"],
        selection=payload["topology_selection"],
        model=model,
        device_details={h: d for h, d in details.items() if h in selected_names},
        models=models,
        hosts=[dict(hostname=normalize_hostname(r["hostname"], mapping), fabric_ids=r["fabric_ids"]) for r in payload["rows"]],
        external_connections=enrich_connections((("candidate", external),), cable_report, mapping),
        connections=enrich_connections((
            ("confirmed", context["rendered_links"]),
            ("candidate", [link for link in context["rendered_candidate_links"] if not link.get("boundary_reference")]),
        ), cable_report, mapping),
        diagnostics=diagnostics,
        diagnostic_reviews=[
            dict(d, recommended_check=_recommended_check(d["code"]))
            for d in diagnostics["spec"]["diagnostics"]
        ],
        sources=payload["plan"]["snapshot"],
        source_manifest_sha256=source_sha256(output / "network-diagram-manifest.yaml"),
        limitations=[
            ("選択範囲の機器間の物理接続と、全参加機器を含む登録 DCI の管理外 PE・閉域参照です。破線の登録参照は物理接続の確認ではありません。"
             if context.get('boundary_references') else "選択範囲の機器間の物理接続です。境界の表示には全参加機器の選択と DCI transport 登録が必要です。Evidence Package を使う場合は境界定義の収録も確認してください。"),
            ("論理ビューは同じ保存済み入力の表示・取得です。Overlay Service 概要は生成対象の全機器を含む表示範囲で確認できます。物理接続・現在の疎通を保証しません。"
             if len(models) > 1 else "Underlay／EVPN／Overlay Service 概要は一括更新で追加生成できます。"),
        ],
    )
    value["overlay_service_details"] = overlay_details
    value["overlay_detail_omitted"] = overlay_detail_omitted
    value["materials"] = materials
    from .topology_models import TOPOLOGY_VIEW_BYTES
    from .topology_read import view_limit
    result_bytes = encoded(value)
    if len(result_bytes) > TOPOLOGY_VIEW_BYTES:
        view_limit()
    atomic_private(report / "topology.json", result_bytes)
    check()
    return publish(
        folder,
        payload,
        check,
        "report/topology.json",
        command(private, payload, private / "diagram-cli"),
        dict(topology=dict(nodes=len(layout.nodes), links=len(model["edges"]))),
    )
