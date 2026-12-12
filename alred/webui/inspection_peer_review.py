"""Recheck outage peers after publication of server trunk classifications."""

from datetime import datetime
import re

from ..collection_catalog import CatalogError
from ..config_body import ConfigBodyError, extract_nxos_config
from ..health.maintenance import bindings, session_signature
from ..health.overlay import parse_overlay_running_config
from ..project_collections import ProjectCollections
from ..project_port_history import server_trunk_ancestors
from ..runtime_locks import LockError
from ..project import ProjectError, digest, encoded
from .collection_catalog import saved_configs


def _config_body(text, host):
    body = extract_nxos_config(text.encode(), hostname=host).body.decode()
    if re.findall(r"^hostname (\S+)\s*$", body, re.M) != [host]:
        raise ConfigBodyError("Config の hostname を一意に確認できません。")
    return body


def _bgp_sections(body):
    sections = []
    selected = False
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith("!"):
            continue
        if not line[0].isspace():
            selected = line.startswith("router bgp ")
        if selected:
            sections.append(line.rstrip())
    return sections


def _same_bgp(catalog, host, original, current, body):
    if not original:
        return False
    if original == current:
        return True
    try:
        raw = catalog.read(catalog.object_path(original), 16 * 1024**2)
        if digest(raw) != original:
            return False
        old = _bgp_sections(_config_body(raw.decode(), host))
    except (CatalogError, ConfigBodyError, OSError, UnicodeError):
        return False
    return bool(old) and old == _bgp_sections(body)


def source_hash(sources):
    return digest(
        encoded(
            {
                h: [s["device_id"], s["record_id"], s["sha256"]]
                for h, s in sources.items()
            }
        )
    )


def current_source_hash(collections, generation):
    """Freeze all current NX-OS record IDs together, including failed attempts."""
    state = collections.state
    if state["pending"] or state["drift"] or state["current"] != generation:
        return None
    sources = {}
    catalog = collections.catalog
    with catalog.lock.guard(), catalog.db() as db:
        for row in state["rows"]:
            if row["device_type"] != "nxos":
                continue
            host = row["hostname"]
            device = collections.device(host)
            record = catalog._latest(
                db, device, "config", False, None, verify_content=True
            )
            if (
                not record
                or record["status"] != "success"
                or record["hostname"] != host
            ):
                return None
            sources[host] = dict(
                device_id=device,
                record_id=record["id"],
                sha256=record["object"]["sha256"],
            )
    return source_hash(sources)


def peer_reviews(service, state, records, targets, stamp):
    if state["pending"] or state["drift"] or not state["plan"]:
        return {}
    generation = state["current"]
    registry = state["plan"]["device_registry"]["bindings"]
    relevant = [
        r
        for r in records
        if r["generation"] != generation
        and not r.get("ended_at")
        and r["start"] <= stamp
        and (not r["end"] or stamp < r["end"])
        and registry.get(r["host"]) == r["device_id"]
        and any(link["host"] in targets for link in r["links"])
    ]
    if not relevant:
        return {}
    ancestors = server_trunk_ancestors(service, state["plan"], {r["generation"] for r in relevant})
    relevant = [r for r in relevant if r["generation"] in ancestors]
    if not relevant:
        return {}
    rows = [r for r in state["rows"] if r["device_type"] == "nxos"]
    configs, sources = saved_configs(service, rows, {})
    if any(
        row["hostname"] not in configs
        or sources.get(row["hostname"], {}).get("device_id")
        != registry[row["hostname"]]
        for row in rows
    ):
        return {}
    try:
        configs = {h: _config_body(c, h) for h, c in configs.items()}
        collections = ProjectCollections(service.root)
        fixed_sources = source_hash(sources)
        if fixed_sources != current_source_hash(collections, generation):
            return {}
        catalog = collections.catalog
    except (ConfigBodyError, CatalogError, ProjectError, LockError, OSError):
        return {}
    reviews = {}
    processes = {}
    for record in relevant:
        host = record["host"]
        evidence = record.get("evidence", {})
        if host not in sources or evidence.get(host) != sources[host]["sha256"]:
            continue
        if datetime.fromisoformat(
            sources[host]["collected_at"]
        ) > datetime.fromisoformat(record["start"]):
            continue
        current = bindings(configs, host)
        if len(current) != len(record["links"]) or any(
            link not in current for link in record["links"]
        ):
            continue
        visible = [h for h in targets if any(link["host"] == h for link in current)]
        if not all(
            _same_bgp(catalog, h, evidence.get(h), sources[h]["sha256"], configs[h])
            for h in {link["host"] for link in current}
        ):
            continue
        signatures = {}
        for link in current:
            name, peer = link["host"], link["peer"]
            if name in visible:
                if name not in processes:
                    parsed = parse_overlay_running_config(configs[name])
                    processes[name] = parsed["bgp_neighbor_config"]["processes"]
                signatures.setdefault(name, {})[peer] = session_signature(
                    processes[name], peer
                )
        if any(not value for peers in signatures.values() for value in peers.values()):
            continue
        reviews[record["id"]] = {
            "registered_generation": record["generation"],
            "generation": generation,
            "record_hash": digest(encoded(record)),
            "source_hash": fixed_sources,
            "signatures": signatures,
        }
    return reviews


def before_peer_registrations(project, state, records, bodies, stamp):
    """Bind the reviewed outage registrations to sessions in the fresh Before Configs."""
    from ..schema import canonical_sha256

    reviews = peer_reviews(project, state, records, bodies, stamp)
    matched = {}
    processes = {}
    for record in records:
        proof = reviews.get(record["id"])
        if not proof:
            continue
        expected = {(link["host"], link["peer"]) for link in record["links"] if link["host"] in bodies}
        observed = {(host, addr) for host, peers in proof["signatures"].items() for addr in peers}
        if not expected or expected != observed:
            continue
        for host, peers in proof["signatures"].items():
            if host not in bodies:
                break
            if host not in processes:
                processes[host] = parse_overlay_running_config(bodies[host])["bgp_neighbor_config"]["processes"]
            if any(session_signature(processes[host], addr) != signature for addr, signature in peers.items()):
                break
        else:
            matched[record["id"]] = canonical_sha256([record, state["current"]])
    return matched
