"""Verify a virtual vPC peer-link when retiring both placements of a created VLAN."""

from datetime import datetime

from .allocation_observation import config_resources
from .allocation_vpc import virtual_peer_endpoint as _endpoint, virtual_peers_match
from .desired_state import effective, fail
from .desired_transit_origin import _creation, _sources, _svi
from .health.commands import normalize_command
from .health.manifest import generation_hashes
from .health.parsers import parse_nxos_command
from .health.route_leak_sources import _read_source
from .schema import canonical_sha256


def _operational(snapshot, path, host, endpoint, vlan, *, present):
    row = (
        snapshot.get("hosts", {}).get(host, {}).get("sources", {}).get("vpc_brief", {})
    )
    try:
        if not snapshot.get("collection_id") or row.get("parse_status") != "parsed":
            raise ValueError("missing collection")
        generation_hashes(snapshot, path, {host: ["running_config", "vpc_brief"]}, managed_before=True)
        raw, _ = _read_source(
            row,
            path,
            host,
            lambda command: normalize_command(command) == "show vpc brief",
        )
        vpc = parse_nxos_command("vpc_brief", raw)[0]["vpc"]
    except (KeyError, ValueError, OSError, TypeError):
        fail(
            f"{host}: show vpc brief の固定原本を照合できません。", "DESIRED_INCOMPLETE"
        )
    links = vpc.get("peer_links") or []
    if (
        not vpc.get("healthy")
        or (vpc.get("keepalive_status") or "").lower() != "peer is alive"
        or vpc.get("domain_id") != endpoint["domain"]
        or len(links) != 1
        or links[0]["port"] != endpoint["port"]
        or links[0]["status"] != "up"
        or (vlan in links[0]["active_vlans"]) != present
    ):
        fail(
            f"{host}: vPC peer-link と VLAN {vlan} の稼働証跡が一致しません。",
            "DESIRED_INCOMPLETE",
        )
    return dict(
        collection_id=snapshot["collection_id"],
        source_sha256=row["sha256"],
        collected_at=row["collected_at"],
        active_vlans_sha256=canonical_sha256(links[0]["active_vlans"]),
    )


def _resources(host, body):
    try:
        return config_resources(body, "nxos")
    except ValueError:
        fail(f"{host}: 固定した Config から VLAN／VNI を一意に確認できません。", "DESIRED_INCOMPLETE")


def review(store, candidate, bodies, *, before=None, before_path=None):
    if len(candidate["changes"]) != 1:
        return {}
    change = candidate["changes"][0]
    kind, old = change["kind"], change["before"]
    if kind not in {"l3vnis", "l2vnis"} or not old or change["after"] is not None:
        return {}
    hosts = sorted(old["targets"]["devices"])
    if len(hosts) != 2 or any(h not in bodies for h in hosts):
        return {}
    states = [effective(old, h) for h in hosts]
    vlan, vni = states[0].get("vlan"), states[0]["vni"]
    if not vlan or (states[1].get("vlan"), states[1]["vni"]) != (vlan, vni):
        return {}
    ends = [_endpoint(bodies[h]) for h in hosts]
    if not virtual_peers_match(*ends):
        return {}
    with store._read() as db:
        works = (
            [_creation(store, db, old, h, kind) for h in hosts]
            if db is not None
            else []
        )
    if not works or not all(works) or works[0]["operation"] != works[1]["operation"]:
        return {}
    proofs = {}
    for host, endpoint, work in zip(hosts, ends, works):
        sources = _sources(store, work, host)
        checks = {}
        for phase, (body, shot, path) in sources.items():
            if _endpoint(body) != endpoint:
                return {}
            resources = _resources(host, body)
            if phase == "before":
                if (
                    vlan in resources["vlans"]
                    or vni in resources["vnis"]
                    or _svi(body, vlan) is not None
                ):
                    return {}
            elif resources["vlan_vni"].get(vlan) != vni:
                return {}
            checks[phase] = _operational(
                shot, path, host, endpoint, vlan, present=phase == "after"
            )
        if _resources(host, bodies[host])["vlan_vni"].get(vlan) != vni:
            return {}
        if before is not None:
            if before.get("phase") != "before" or not before_path:
                fail("撤去作業の新しい Before が必要です。", "DESIRED_INCOMPLETE")
            checks["removal_before"] = _operational(
                before, before_path, host, endpoint, vlan, present=True
            )
        ordered = [
            checks[p] for p in ("before", "after", "removal_before") if p in checks
        ]
        times = [datetime.fromisoformat(probe["collected_at"]) for probe in ordered]
        if (
            any(t.tzinfo is None for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))
            or len({p["collection_id"] for p in ordered}) != len(ordered)
        ):
            fail(
                "作成前・作成後・撤去前の独立した観測順序を確認できません。",
                "DESIRED_STALE",
            )
        proofs[old["id"], host] = dict(
            hostname=host,
            device_id=old["targets"]["devices"][host]["device_id"],
            resource=old["id"],
            vlan=vlan,
            vni=vni,
            port=endpoint["port"],
            config_sha256=endpoint["config_sha256"],
            creation_candidate=work["candidate"],
            observations=checks,
        )
    for phase in checks:
        left, right = [proofs[old["id"], h]["observations"][phase] for h in hosts]
        if (left["collection_id"], left["active_vlans_sha256"]) != (
            right["collection_id"],
            right["active_vlans_sha256"],
        ):
            fail(
                "両 Leaf の peer-link の観測世代・active VLAN 集合が一致しません。",
                "DESIRED_INCOMPLETE",
            )
    return proofs
