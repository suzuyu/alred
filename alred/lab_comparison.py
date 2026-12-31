"""Compare one authorized, fixed Lab inspection against its published generation."""

import difflib
import json
import re
import time

from .collection_catalog import CatalogError, encoded, sha
from .collection_export import sanitize_log
from .collection_hook import read_local
from .lab_project_diff import read_generation, _config_bytes, MAX_CONFIG_VIEW
from .lab_runtime_bindings import checked
from .log_command_index import load as load_index
from .parsing import (
    load_mappings,
    normalize_link_records,
    parse_nxos_lldp_detail,
    record_key,
)
from .project import fail, digest, encoded as canonical
from .project_collections import ProjectCollections
from .schema import validate_document


def invalid():
    fail(
        "同じ公開世代・稼働先で取得した点検と共通保存の整合を確認してください。",
        "PROJECT_LAB_INSPECTION",
    )


def pin(project, binding_id, plan_id, sources, *, job_id=None, actor="cli"):
    binding, state = checked(project, expected_id=binding_id)
    if not binding_id or state["current"] != plan_id:
        invalid()
    service = ProjectCollections(project.root)
    hosts = {}
    for source in sources:
        manifest = source["manifest"]
        validate_document(manifest, kind="CollectionManifest")
        meta = manifest["metadata"]
        if meta["phase"] != "before":
            invalid()
        raw_hash = sha(encoded(manifest))
        source_id = sha(
            encoded(
                [
                    source["source_store_id"],
                    meta["collection_id"],
                    meta["phase"],
                    raw_hash,
                ]
            )
        )
        for name, record in manifest["spec"]["hosts"].items():
            row = service.rows.get(name)
            if (
                name in hosts
                or not row
                or row["ip"] != record["address"]
                or row["device_type"] != "nxos"
                or record["platform"] != "nxos"
                or len(row["fabric_ids"]) != 1
            ):
                invalid()
            device = service.device(name)
            records = {}
            for kind in ("config", "log"):
                ident = sha(
                    encoded([service.catalog.scope_id, device, source_id, kind])
                )
                if service.catalog.path(f"records/{ident}.json").exists():
                    saved = service.catalog.load(ident)
                    if (
                        saved["hostname"] != name
                        or saved.get("provenance", {}).get("manifest_sha256")
                        != raw_hash
                        or kind == "config"
                        and saved["provenance"].get("job_id") != job_id
                    ):
                        invalid()
                    records[kind] = dict(id=ident, sha256=sha(encoded(saved)))
            hosts[name] = dict(
                device_id=device,
                fabric_id=row["fabric_ids"][0],
                manifest_sha256=raw_hash,
                collection_id=meta["collection_id"],
                completed_at=meta["completed_at"],
                records=records,
            )
    if not hosts or not any(v["records"] for v in hosts.values()):
        invalid()
    value = dict(
        schema_version=1,
        project_id=state["project"]["id"],
        plan_id=plan_id,
        generation_id=state["lab"]["generation_id"],
        binding_id=binding["id"],
        job_id=job_id,
        hosts=hosts,
    )
    raw = encoded(value)
    if len(raw) > 16 * 1024**2:
        invalid()
    ident = sha(raw)
    path = f".alred/lab-inspections/{ident}.json"
    with project.locked() as db:
        from .lab_runtime_bindings import active

        current = project._inspect(db)
        if (
            current["current"] != plan_id
            or current["pending"]
            or current["drift"]
            or active(project) != binding
        ):
            invalid()
        if project.path(path).exists():
            if read_local(project.path(path), 16 * 1024**2) != raw:
                invalid()
        else:
            project.capacity(len(raw) + 65536)
            project.write(path, raw.decode())
        if not db.execute(
            "SELECT 1 FROM audit WHERE action='lab.inspection' AND plan_id=?", (ident,)
        ).fetchone():
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)",
                (time.time(), actor, "lab.inspection", ident),
            )
            db.commit()
    return ident


def receipt(project, ident):
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{64}", ident):
        invalid()
    with project.locked(readonly=True) as db:
        if not db.execute(
            "SELECT 1 FROM audit WHERE action='lab.inspection' AND plan_id=?", (ident,)
        ).fetchone():
            invalid()
        raw = read_local(
            project.path(f".alred/lab-inspections/{ident}.json"), 16 * 1024**2
        )
        if sha(raw) != ident:
            invalid()
        value = json.loads(raw)
        if (
            value.get("schema_version") != 1
            or value["project_id"] != project.meta(db)["id"]
        ):
            invalid()
        return value


def _body(service, host, source, kind, command="lldp_neighbors_detail", cache=None):
    entry = source["records"].get(kind)
    if not entry:
        return None
    catalog = service.catalog
    key = entry["id"]
    if cache is None:
        cache = {}
    if key not in cache:
        record = catalog.load(key)
        cache[key] = (record, load_index(catalog,record) if kind == "log" and record.get("object") else None)
    record,index = cache[key]
    if (
        sha(encoded(record)) != entry["sha256"]
        or record["hostname"] != host
        or record["kind"] != kind
        or record["device_id"] != service.device(host)
        or record["provenance"]["manifest_sha256"] != source["manifest_sha256"]
    ):
        invalid()
    if not record.get("object"):
        return None
    if kind == "config" and record["status"] != "success":
        return None
    obj = record["object"]
    path = catalog.object_path(obj["sha256"])
    if kind == "config":
        raw = read_local(path, MAX_CONFIG_VIEW)
        if sha(raw) != obj["sha256"]:
            invalid()
        return raw
    if not index:
        return None
    hits = [item for item in index["commands"] if item["id"] == command]
    if command != "lldp_neighbors_detail" and len(hits) != 1:
        return None
    for item in hits:
        if item["status"] == "success":
            size = item["end"] - item["start"]
            if size > MAX_CONFIG_VIEW:
                if command != "lldp_neighbors_detail":
                    return None
                invalid()
            from .health_result_source import opened

            with opened(path) as stream:
                stream.seek(item["start"])
                raw = stream.read(size)
            if len(raw) != size or sha(raw) != item["sha256"]:
                invalid()
            return raw
    return None


def links(confirmed, observed, hosts, mappings):
    def pair(a, b):
        return tuple(sorted((a, b)))

    def ends(record):
        a, b, c, d = record_key(record)
        return (a, b), (c, d)

    plan = {
        pair(*ends(row))
        for row in normalize_link_records(confirmed, mappings)
        if row["src_node"] in hosts and row["dst_node"] in hosts
    }
    actual = {
        ends(row)
        for row in normalize_link_records(observed, mappings)
        if row["src_node"] in hosts
    }
    seen = {pair(a, b) for a, b in actual}
    peers = {}
    for a, b in seen:
        peers.setdefault(a, set()).add(b)
        peers.setdefault(b, set()).add(a)
    result = []
    for a, b in sorted(plan | seen):
        if (a, b) in plan and (peers.get(a, set()) - {b} or peers.get(b, set()) - {a}):
            status = "CONFLICT"
        elif (a, b) not in plan:
            status = "EXTRA" if (a, b) in actual and (b, a) in actual else "ONE_WAY"
        elif (a, b) in actual and (b, a) in actual:
            status = "MATCH"
        elif (a, b) in seen:
            status = "ONE_WAY"
        elif all(hosts[h]["lldp"] == "OBSERVED" for h in (a[0], b[0])):
            status = "NOT_OBSERVED"
        else:
            status = "UNKNOWN"
        result.append(dict(left=a, right=b, planned=(a, b) in plan, status=status))
    return result


def _interfaces(raw):
    from .health.parsers import parse_nxos_command, ParserError

    if not raw:
        return {}
    try:
        common, _ = parse_nxos_command("interface_status", raw.decode())
    except (UnicodeError, ParserError):
        return {}
    result = {}
    for name, attributes in common["interfaces"].items():
        match = re.fullmatch(r"(?:Ethernet|Eth|Et)1/([1-9]|[1-5]\d|6[0-4])", name, re.I)
        if match:
            port = "Ethernet1/" + match[1]
            result[port] = attributes if port not in result else None
    return {k: v for k, v in result.items() if v is not None}


def compare(project, ident):
    value = receipt(project, ident)
    binding, state = checked(project, expected_id=value["binding_id"])
    lab = state["lab"]
    if (
        state["current"] != value["plan_id"]
        or lab["generation_id"] != value["generation_id"]
    ):
        invalid()
    service = ProjectCollections(project.root)
    fixed = read_generation(project, lab["lab_id"], lab["generation_id"])
    if digest(canonical(fixed["state"])) != lab["generation_sha256"]:
        invalid()
    mappings = load_mappings(None)
    name = (
        "evidence/" + fixed["source"]["package_id"] + "/policy/mappings.resolved.yaml"
    )
    if name in fixed["source"]["files"]:
        mappings = load_mappings(
            str(
                project.path(
                    f"labs/{lab['lab_id']}/generations/{lab['generation_id']}/inputs/"
                    + name
                )
            )
        )
    from .lab_results import source_reader, compare_inputs
    from .lab_build import generation
    root = project.path(f"labs/{lab['lab_id']}/generations/{lab['generation_id']}")
    read = source_reader(root / "inputs",fixed["source"])
    build = generation(root,fixed)
    nodes = {}
    directions = []
    remaining = 1024**2
    for host, entry in sorted(fixed["configs"].items()):
        source = value["hosts"].get(host)
        item = dict(
            config="OUT_OF_SCOPE",
            lldp="OUT_OF_SCOPE",
            diff="",
            truncated=False,
            expected_sha256=entry["sha256"],
        )
        nodes[host] = item
        if not source:
            continue
        if source["device_id"] != service.device(host) or service.rows[host][
            "fabric_ids"
        ] != [source["fabric_id"]]:
            invalid()
        item.update(source, config="MISSING", lldp="MISSING")
        running = _body(service, host, source, "config")
        cache = {}
        def log(command):
            return _body(service, host, source, "log", command,cache)
        planned = _config_bytes(entry) if entry["size"] <= MAX_CONFIG_VIEW else None
        item["elements"] = compare_inputs(read(host,"running_config"),planned,running,
            lambda key: read(host,key),log)
        if planned and running and running.strip():
            old = sanitize_log(planned, "startup").decode()
            new = sanitize_log(running, "running").decode()
            item["config"] = "MATCH" if old == new else "DIFFERENT"
            item["observed_sha256"] = sha(running)
            parts = []
            for line in difflib.unified_diff(
                old.splitlines(True),
                new.splitlines(True),
                fromfile="startup",
                tofile="running",
            ):
                size = len(line.encode())
                if size > remaining:
                    item["truncated"] = True
                    break
                remaining -= size
                parts.append(line)
            item["diff"] = "".join(parts)
        from .health.parsers import parser_provenance
        item["interfaces"] = _interfaces(log("interface_status"))
        item["interface_parser"] = parser_provenance("interface_status")
        raw = log("lldp_neighbors_detail")
        if raw and raw.strip():
            records = parse_nxos_lldp_detail(raw.decode(), host, mappings)
            item["lldp"] = "OBSERVED" if records else "UNKNOWN"
            directions.extend(records)
    result = links(fixed["links"], directions, nodes, mappings)
    if checked(project, expected_id=value["binding_id"])[0] != binding:
        invalid()
    comparison = dict(
        inspection_id=ident,
        plan_id=value["plan_id"],
        binding_id=value["binding_id"],
        generation_id=value["generation_id"],
        observed_at=binding["record"]["observation"]["observed_at"],
        nodes=nodes,
        links=result,
        build=build,
        generation_sha256=lab["generation_sha256"],
        communication="UNKNOWN",
        live_state_verified=False,
        applies_changes=False,
    )
    comparison["comparison_sha256"] = digest(canonical(comparison))
    return comparison
