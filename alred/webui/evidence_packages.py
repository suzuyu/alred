"""Evidence download jobs from fixed authorized Project catalog inputs."""

import re
import shlex
import json
import tempfile
from pathlib import Path
from datetime import datetime

from .collection_exports import CollectionExports, read_confirmation, failure
from .config import atomic_private, WebUIError
from .offline_analysis import publish
from ..collection_catalog import encoded, sha
from ..evidence_catalog import prepare, prepare_sources, create, with_dci_boundaries
from ..portable_evidence import EvidencePackageError
from ..project_collections import ProjectCollections


class EvidencePackages(CollectionExports):
    kind = "evidence-create"
    audit_prefix = "evidence.create"

    def plan(self, service, rows, body):
        if body.inventory_revision and body.inventory_revision != service.state["current"]:
            failure("台帳が変わりました。機器一覧を更新してください。")
        if body.source_jobs and not body.source_jobs.keys() <= {r["hostname"] for r in rows}:
            failure("選択範囲内の機器に収集結果を指定してください。", 403)
        selections = []
        if getattr(self, "selected_sources", None):
            value, selections = prepare_sources(
                service,
                self.selected_sources,
                rows=rows,
                supplement=body.supplement_missing,
            )
        else:
            value = prepare(service, rows=rows, at_or_before=body.at_or_before)
        if body.include_lab_groups and body.profile != "digital-twin":
            failure("所属情報は digital-twin のみ指定できます。")
        if body.include_dci_boundaries:
            value = with_dci_boundaries(service, value)
        result = dict(
            snapshot=value["snapshot"],
            rows=rows,
            excluded=[],
            evidence=value,
            source_selection=selections,
            display_names={service.device(r["hostname"]): r["hostname"] for r in rows},
        )
        if body.diagram_records is not None and (
            not body.inventory_revision or body.diagram_records != diagram_records(result, body)
        ):
            failure("構成図と作成対象の資料が一致しません。構成図を更新してください。")
        return result

    def source_size(self, service, plan):
        # Inspect provenance while reading the already authorized records for size.
        size = 0
        sources = set()
        for entry in plan["snapshot"]["entries"]:
            if not entry["record_id"]:
                continue
            record = service.catalog.load(entry["record_id"])
            size += record["object"]["size"]
            manifest = record.get("provenance", {}).get("manifest_sha256", "")
            sources.add((record["source_id"], manifest))
        plan["single_collection"] = len(sources) == 1 and bool(
            re.fullmatch(r"[0-9a-f]{64}", next(iter(sources))[1])
        )
        return size

    def resolve_sources(self, token, project, body):
        if body.source_jobs:
            if (not body.inventory_revision or body.profile != "digital-twin" or body.config_content != "sanitized"
                    or body.source_job or body.supplement_missing or body.at_or_before is not None):
                failure("機器別の収集指定はラボ用の台帳版と併用し、単一収集・補完・日時上限は外してください。", 422)
            assignments = {}
            for host, job in body.source_jobs.items():
                if not re.fullmatch(r"[a-f0-9]{32}", job):
                    failure("収集結果の ID を確認してください。", 422)
                assignments.setdefault(job, set()).add(host)
            if len(assignments) > 32:
                failure("一度に指定できる収集結果は 32 件までです。", 422)
            self.selected_sources = []
            for job, hosts in sorted(assignments.items()):
                for source in selected_sources(self.jobs, token, project, body.scope_id, job):
                    self.selected_sources.append(dict(source, assigned_hosts=hosts))
        elif body.source_job:
            if body.at_or_before is not None:
                failure(
                    "収集結果を指定する場合は、その完了時刻を補完の上限に使用します。任意時刻との併用はできません。",
                    422,
                )
            self.selected_sources = selected_sources(
                self.jobs, token, project, body.scope_id, body.source_job
            )
        elif body.supplement_missing:
            failure(
                "不足分の補完は、指定した収集結果から作成する場合に選択してください。",
                422,
            )
        if body.config_content == "verbatim":
            if not body.acknowledge_sensitive_config:
                failure("原文 Config の機密情報を含む取得を確認してください。")
            self.permission = "secret_export"

    def diagram(self, token, project, body, settings=None):
        from .reference_access import authorized
        if (body.profile != "digital-twin" or body.config_content != "sanitized"
                or not body.inventory_revision or body.include_dci_boundaries or body.include_lab_groups or body.diagram_records is not None):
            failure("ラボ作成用の台帳と保存資料を指定してください。", 422)
        with authorized(self.jobs, token) as auth:
            self.resolve_sources(token, project, body)
            fixed = self.fixed_input(token, project, body)
            payload = fixed[0]["payload"]
            if len(payload["rows"]) > 500 or payload["source_bytes"] > 64 * 1024**2:
                failure("構成図は 500 台・資料合計 64 MiB までです。一覧から選択してください。", 413)
            from .definition_editor import topology_definition, parse
            from ..project import Project

            registered = Project(payload["project_root"])
            definitions = {}
            for kind in ("roles", "sites"):
                content, _ = topology_definition(self.store, registered, settings, kind)
                definitions[kind] = parse(content.encode())
            data = selection_diagram(payload, body, definitions)
            auth.verify_projects()
            with self.store.transaction() as db:
                actor = auth.check(db)
                self.store.audit(db, actor["user_id"], "lab.selection", "success", project)
            return data

    def prepare(self, token, project, body):
        self.resolve_sources(token, project, body)
        reply = super().prepare(token, project, body)
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        from .audit_usage import require_capacity

        reply["working_bytes_estimate"] = payload["source_bytes"] * 3 + 64 * 1024**2
        try:
            require_capacity(self.store, additional_bytes=reply["working_bytes_estimate"])
        except WebUIError:
            path.with_suffix(".plan").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            raise
        payload["evidence_options"] = dict(
            profile=body.profile,
            include_lab_groups=body.include_lab_groups,
            config_content=body.config_content,
            disclosure_preset="protected-preserve"
            if body.profile == "digital-twin" or body.config_content == "verbatim"
            else "pseudonymized",
            acknowledge_sensitive_config=body.acknowledge_sensitive_config,
        )
        plan_path = path.with_suffix(".plan")
        atomic_private(plan_path, encoded(payload["plan"]["evidence"]))
        reply["cli"] = cli(
            payload, plan_path, Path(payload["project_root"]) / "evidence-packages"
        )
        times = [e["collected_at"] for e in reply["entries"] if e["collected_at"]]
        reference = payload["plan"]["snapshot"].get("at_or_before") or max(
            times, default=None
        )
        selections = {
            (v["device_id"], v["kind"]): v["origin"]
            for v in payload["plan"]["source_selection"]
        }
        reply["source_job"] = body.source_job
        reply["entries"] = [
            dict(
                e,
                hostname=payload["plan"]["display_names"][e["device_id"]],
                origin=selections.get((e["device_id"], e["kind"]), "latest"),
                older=bool(
                    reference
                    and e["collected_at"]
                    and e["collected_at"] < reference
                    and (
                        not body.source_job
                        or selections.get((e["device_id"], e["kind"])) == "supplement"
                    )
                ),
            )
            for e in reply["entries"]
        ]
        reply["reference_time"] = reference
        reply["single_collection"] = payload["plan"]["single_collection"]
        reply["missing"] = [e for e in reply["entries"] if not e["record_id"]]
        reply["profile"] = body.profile
        reply["config_content"] = body.config_content
        if body.include_dci_boundaries:
            reply["dci_boundary_domains"] = len(payload["plan"]["evidence"]["dci_boundaries"]["domains"])
        payload["evidence_selection"] = {
            key: reply[key] for key in ("source_job", "reference_time", "single_collection", "entries")
        }
        if body.source_jobs:
            reply["source_jobs"] = body.source_jobs
            payload["evidence_selection"]["source_jobs"] = body.source_jobs
        raw = encoded(fixed)
        if len(raw) > 4 * 1024**2:
            plan_path.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            failure("固定入力の上限 4 MiB を超えています。対象機器を絞ってください。", 413)
        atomic_private(path, raw)
        return reply


def diagram_records(plan, body):
    records = {device: [] for device in plan["display_names"]}
    for entry in plan["snapshot"]["entries"] + plan["source_selection"]:
        records[entry["device_id"]].append(entry)
    return {host: sha(encoded([body.scope_id, plan["evidence"]["scope_id"], body.inventory_revision,
                               ["assigned", body.source_jobs.get(host)] if body.source_jobs else body.source_job,
                               body.supplement_missing, body.at_or_before, records[device]]))
            for device, host in plan["display_names"].items()}


def selection_diagram(payload, body, definitions):
    from ..evidence_catalog import materialize

    plan = payload["plan"]
    service = ProjectCollections(payload["project_root"])
    metadata = dict(records=diagram_records(plan, body), model=None, missing_config=[], missing_lldp=[],
                    unresolved=[], links=[], pairs=[], message="")
    observations = {name: dict(config=None, lldp=None) for name in metadata["records"]}
    metadata["observations"] = observations
    if not any(e["record_id"] and e["kind"] == "config" for e in plan["snapshot"]["entries"]):
        metadata.update(missing_config=sorted(metadata["records"]), message="Config がありません。一覧で対象を確認してください。")
        return metadata
    with tempfile.TemporaryDirectory(prefix="alred-lab-selection-") as temp:
        manifest, _ = materialize(service, plan["evidence"], temp)
        hosts = json.loads(manifest.read_bytes())["spec"]["hosts"]
        commands = {host: {key: (Path(temp) / record["file"]).read_bytes()
                           for key, record in value["commands"].items()
                           if key in {"running_config", "lldp_neighbors_detail"}}
                    for host, value in sorted(hosts.items())}
    for entry in plan["snapshot"]["entries"]:
        host = plan["display_names"][entry["device_id"]]
        if entry["kind"] == "config":
            observations[host]["config"] = entry["collected_at"]
        elif entry["kind"] == "log" and commands[host].get("lldp_neighbors_detail") and commands[host].get("running_config"):
            observations[host]["lldp"] = entry["collected_at"]
    return physical_selection(plan["rows"], commands, metadata, definitions)


def physical_selection(rows, commands, metadata, definitions=None):
    from ..lab_ports import parse
    from ..parsing import load_mappings, load_description_rules, normalize_hostname, normalize_interface_name
    from ..portable_evidence import evidence_links
    from ..render import build_topology_layout
    from ..topology import detect_node_role, detect_node_site, get_role_priority, is_network_device_type
    from ..topology_view import interactive_view

    mappings = load_mappings(None)
    inventory, names, peers = {}, {}, {}
    for row in rows:
        name = row["hostname"]
        key = normalize_hostname(name, mappings)
        if key in names:
            failure("機器名の正規化結果が重複します。一覧で確認してください。")
        names[key] = name
        if "running_config" not in commands[name]:
            metadata["missing_config"].append(name)
            continue
        if not commands[name].get("lldp_neighbors_detail"):
            metadata["missing_lldp"].append(name)
        inventory[name] = row
        if row["device_type"] == "nxos":
            observation = parse(commands[name]["running_config"].decode())
            if observation["vpc_domain"]:
                peers[name] = (observation["vpc_domain"], {
                    normalize_interface_name(port, mappings, "nxos")
                    for port, data in observation["ports"].items()
                    if data["status"] == "PARSED" and data["effective"].get("vpc_peer_link")
                })
    _, _, ambiguous, confirmed, candidates = evidence_links(
        ((name, commands[name]) for name in sorted(inventory)), inventory, mappings, load_description_rules(None))
    unresolved = set()
    for item in ambiguous:
        local = names.get(item.get("local_node"))
        if local in inventory:
            unresolved.add(local)
    links, pairs, lines, possible = set(), set(), [], []
    for collection, rendered in [(confirmed, lines), (candidates, possible)]:
        for entry in collection:
            left, right = (names.get(entry[k]) for k in ("src_node", "dst_node"))
            if left not in inventory or right not in inventory or left == right:
                unresolved.update(n for n in (left, right) if n in inventory)
                continue
            pair = tuple(sorted((left, right)))
            links.add(pair)
            rendered.append(dict(endpoints=[left + ":" + entry["src_if"], right + ":" + entry["dst_if"]]))
            if (rendered is lines and left in peers and right in peers
                    and peers[left][0] == peers[right][0]
                    and entry["src_if"] in peers[left][1] and entry["dst_if"] in peers[right][1]
                    and set(inventory[left]["fabric_ids"]).intersection(inventory[right]["fabric_ids"])):
                pairs.add(pair)
    metadata.update(unresolved=sorted(unresolved), links=sorted(links), pairs=sorted(pairs))
    if len(lines) + len(possible) > 1000:
        metadata.update(message="1,000 結線を超えたため一覧で選択してください。")
        return metadata
    # Include missing devices as selectable inventory nodes only, never as link evidence.
    inventory = {row["hostname"]: row for row in rows}
    if definitions is None:
        from .definition_editor import DEFAULTS
        definitions = DEFAULTS
    roles = definitions["roles"].get("role_detection") or {}
    sites = definitions["sites"].get("site_detection") or {}
    site_map = {}
    for name, row in inventory.items():
        site = (row.get("site") or "").strip() or detect_node_site(normalize_hostname(name, mappings), sites)
        if site:
            site_map[name] = site
    layout = build_topology_layout(lines, roles, inventory, {}, detect_node_role, get_role_priority,
        is_network_device_type, "TD", True, False, "ラボ対象の選択", candidate_links=possible,
        sites=sites, group_by_site=bool(site_map), node_site_map=site_map,
        extra_node_names=sorted(inventory), node_role_map={name: row["role"] for name, row in inventory.items()})
    metadata["model"] = interactive_view(layout)
    return metadata


def cli(payload, plan, output):
    options = payload["evidence_options"]
    words = [
        "alred",
        "evidence-package",
        "create",
        "--project-dir",
        payload["project_root"],
        "--source-snapshot",
        str(plan),
        "--profile",
        options["profile"],
        "--config-content",
        options["config_content"],
        "--disclosure-preset",
        options["disclosure_preset"],
        "--output-dir",
        str(output),
        "--keep-latest-packages",
        "0",
    ]
    if options.get("include_lab_groups"):
        words.append("--include-lab-groups")
    if options["acknowledge_sensitive_config"]:
        words.append("--acknowledge-sensitive-config")
    if "dci_boundaries" in payload["plan"]["evidence"]:
        words.append("--include-dci-boundaries")
    return "cd " + shlex.quote(payload["project_root"]) + " &&\n" + shlex.join(words)


def execute(folder, payload, check):
    service = ProjectCollections(payload["project_root"])
    fixed = Path(folder) / "evidence-source.json"
    atomic_private(fixed, encoded(payload["plan"]["evidence"]))
    try:
        result = create(
            service,
            payload["plan"]["evidence"],
            output_dir=Path(folder) / "packages",
            created_at=datetime.now().astimezone(),
            check=check,
            **payload["evidence_options"],
        )
    except EvidencePackageError as exc:
        raise WebUIError(
            "EVIDENCE_CATALOG_INPUT",
            "Evidence Package を作成できません。Config の欠損、入力 hash、秘密値除去の結果を確認してください。",
            409,
        ) from exc
    value = {k: str(v) if isinstance(v, Path) else v for k, v in result.items()}
    value["selection"] = payload.get("evidence_selection")
    value["config_content"] = payload["evidence_options"]["config_content"]
    # Only package outputs and nonsecret source metadata are published, never staging raw files.
    atomic_private(Path(folder) / "evidence-result.json", encoded(value))
    return publish(
        folder,
        payload,
        check,
        "evidence-result.json",
        cli(payload, fixed, Path(payload["project_root"]) / "evidence-packages"),
        dict(profile=payload["evidence_options"]["profile"], missing=result["missing"]),
    )


def selected_sources(jobs, token, project, scope, ident):
    from .saved_results import SavedResults
    from .artifact_views import resolve, verified
    from .artifact_sources import path_for
    from ..project_collections import parse_manifest
    from .project_inventory import ProjectInventory

    reader = SavedResults(jobs, project, scope)
    source, _, manifest, _, _ = resolve(reader, token, ident)
    if source.get("input_source") != "device":
        failure("共通 catalog に登録した機器収集の結果を選択してください。")
    phase = (
        source.get("purpose")
        if source.get("purpose") in {"after", "rollback"}
        else "before"
    )
    entries = [
        e
        for e in manifest["files"]
        if (
            e["path"].startswith("operations/")
            or (
                len(Path(e["path"]).parts) > 3
                and Path(e["path"]).parts[0] == "fabrics"
                and Path(e["path"]).parts[2] == "operations"
            )
        )
        and e["path"].endswith("/health/" + phase + "/collection-manifest.yaml")
    ]
    if not entries or len(entries) > 1000:
        failure(
            "収集 Manifest を確認できません。共通 catalog の登録状態を確認してください。"
        )
    inventory = ProjectInventory(jobs.iam, jobs)
    with jobs.store.transaction() as db:
        _, registered = inventory.registered(db, project)
    service = ProjectCollections(registered.root)
    from .reference_access import CURRENT
    authorization = CURRENT.get()
    if authorization is not None and authorization.store is jobs.store:
        authorization.project_state(registered, service.state)
    if source["state"]["current"] != service.state["current"]:
        failure(
            "指定した収集結果と現在の公開台帳版が異なります。対象機器を確認してください。"
        )
    folder = jobs.folder(ident, source)
    sources = []
    for entry in entries:
        if entry["size"] > 16 * 1024**2:
            failure("収集 Manifest の上限 16 MiB を超えています。", 413)
        with verified(reader, token, ident, path_for(folder, entry), entry) as stream:
            document = parse_manifest(stream.read(16 * 1024**2 + 1))
        sources.append(
            dict(manifest=document, source_store_id="web-" + service.catalog.scope_id)
        )
    return sources
