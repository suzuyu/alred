"""Report planned peer outages in a device inspection, preserving its raw Checklist."""

import json
from collections import Counter, defaultdict
from datetime import datetime
from ipaddress import ip_interface

from .overlay import (
    parse_evpn_control_plane_running_config,
    parse_overlay_running_config,
)


def sessions(config, processes=None):
    """Explicit static IPv4 endpoints in default VRF with one primary update source."""
    if processes is None:
        processes = parse_overlay_running_config(config)["bgp_neighbor_config"][
            "processes"
        ]
    if not processes:
        return set()
    interfaces = parse_evpn_control_plane_running_config(config)["interfaces"]
    links = set()
    for process in processes.values():
        scope = process["vrfs"].get("default", {})
        if scope.get("resolution_status") != "resolved":
            continue
        for peer, fields in scope["neighbors"].items():
            interface = interfaces.get(fields.get("update_source", "").lower(), {})
            if (
                interface.get("vrf") != "default"
                or fields.get("resolution_status") != "resolved"
            ):
                continue
            primary = set(interface["addresses"]) - set(
                interface["secondary_addresses"]
            )
            if len(primary) != 1 or "/" in peer:
                continue
            local = ip_interface(primary.pop()).ip
            for family in {"l2vpn-evpn", "ipv4-unicast"} & fields[
                "address_families"
            ].keys():
                links.add((family, str(local), peer))
    return links


def session_signature(processes, peer):
    """Identify the configured peer in a single resolved default-VRF BGP process."""
    from ..schema import canonical_sha256

    matches = {}
    for asn, process in processes.items():
        scope = process.get("vrfs", {}).get("default", {})
        fields = scope.get("neighbors", {}).get(peer)
        if fields:
            if scope.get("resolution_status") != "resolved" or fields.get("resolution_status") != "resolved":
                return None
            matches[asn] = fields
    return canonical_sha256(matches) if len(matches) == 1 else None


def bindings(configs, stopped):
    by_host = {host: sessions(config) for host, config in configs.items()}
    owners = defaultdict(set)
    for host, links in by_host.items():
        for family, local, peer in links:
            owners[family, local, peer].add(host)
    result = []
    for family, remote, local in sorted(by_host.get(stopped, ())):
        locals_ = owners[family, local, remote]
        if (
            owners[family, remote, local] == {stopped}
            and len(locals_) == 1
            and stopped not in locals_
        ):
            result.append(
                dict(host=next(iter(locals_)), family=family, local=local, peer=remote)
            )
    return result


def within(stamp, window):
    try:
        moment = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    return (
        moment.tzinfo is not None
        and datetime.fromisoformat(window["start"]) <= moment
        and (window["end"] is None or moment < datetime.fromisoformat(window["end"]))
    )


def review(data, snapshot, windows, local_sessions):
    affected = []
    counts = Counter(data["counts"])
    results = []
    for check in data["checks"]:
        raw = check["result"]
        current = raw
        resource = check.get("resource")
        host = check["host"]
        state = snapshot["hosts"].get(host, {})
        if (
            raw == "FAIL"
            and resource in {"bgp/evpn", "routing/bgp-ipv4"}
            and host in local_sessions
        ):
            family, command = (
                ("l2vpn-evpn", "bgp_l2vpn_evpn_summary")
                if resource == "bgp/evpn"
                else ("ipv4-unicast", "bgp_ipv4_summary")
            )
            source = state.get("sources", {}).get(command, {})
            scope = check.get("after", {})
            tables = (
                {"default": scope}
                if family == "l2vpn-evpn"
                else scope.get("summary", scope).get("vrfs", {})
            )
            expected = {
                (item["vrf"], item["address"])
                for item in scope.get("configured_neighbors", [])
            }
            observed = {
                (vrf, peer)
                for vrf, table in tables.items()
                for peer in table.get("neighbors", {})
            }
            # The EVPN summary check is based on observed rows. A replacement
            # row must not compensate for a missing configured neighbor.
            evpn_configured = set()
            if family == "l2vpn-evpn":
                for process in (
                    state.get("common", {})
                    .get("routing_neighbor_config", {})
                    .get("processes", {})
                    .values()
                ):
                    peers = (
                        process.get("vrfs", {}).get("default", {}).get("neighbors", {})
                    )
                    evpn_configured.update(
                        ("default", address)
                        for address, fields in peers.items()
                        if family in fields.get("address_families", {})
                    )
            complete = (
                source.get("parse_status") == "parsed"
                and source.get("status") == "success"
                and (expected | evpn_configured) <= observed
                and all(
                    table.get("configured_peers") == len(table.get("neighbors", {}))
                    for table in tables.values()
                )
            )
            excluded = []
            remaining = []
            for vrf, peer in sorted(expected or observed):
                status = (
                    tables.get(vrf, {}).get("neighbors", {}).get(peer, {}).get("state")
                )
                matches = []
                if (
                    complete
                    and vrf == "default"
                    and status in {"Idle", "Active"}
                    and source.get("collected_at")
                ):
                    matches = [
                        window
                        for window in windows
                        if within(source["collected_at"], window)
                        and any(
                            link["host"] == host
                            and link["family"] == family
                            and link["peer"] == peer
                            and (family, link["local"], peer) in local_sessions[host]
                            and ("session_hash" not in link or link["session_hash"] == session_signature(
                                state.get("common", {}).get("routing_neighbor_config", {}).get("processes", {}), peer))
                            for link in window["links"]
                        )
                    ]
                if len(matches) == 1:
                    excluded.append(
                        dict(peer=peer, state=status, window=matches[0]["id"])
                    )
                else:
                    remaining.append(status)
            if excluded:
                if not remaining:
                    current = "NOT_APPLICABLE"
                elif all(status == "Established" for status in remaining):
                    current = "PASS"
                affected.append(
                    dict(
                        host=host,
                        family=family,
                        raw=raw,
                        result=current,
                        peers=excluded,
                    )
                )
        counts[raw.lower()] -= 1
        counts[current.lower()] += 1
        results.append({"result": current})
    from .evaluator import _overall

    overall = _overall(results)
    if overall in {"PASS", "WARN", "NOT_APPLICABLE"} and any(
        item["profile_result"] == "UNKNOWN" for item in data.get("unexecuted_hosts", [])
    ):
        overall = "UNKNOWN"
    return dict(result=overall, counts=dict(counts), checks=affected)


def inspection_review(report, data, windows):
    snapshot = json.loads(report.with_name("snapshot.json").read_text())
    hosts = {link["host"] for window in windows for link in window["links"]}
    local_sessions = {
        host: {tuple(link) for link in state["common"].get("bgp_session_endpoints", [])}
        for host, state in snapshot["hosts"].items()
        if host in hosts
        and state["sources"].get("running_config", {}).get("parse_status") == "parsed"
        and state["sources"]["running_config"].get("status") == "success"
    }
    return review(data, snapshot, windows, local_sessions)
