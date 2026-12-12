"""Recheck the forwarding observations sealed with an active communication plan."""

from ipaddress import ip_address

from .desired_state import DesiredError, fail
from .health import forwarding, route_leak_adjacency, route_leak_modules, route_leak_nve
from .health.overlay import parse_overlay_running_config
from .health.route_leak_forwarding import assess
from .schema import canonical_sha256


def _identities(assessment):
    """Compare selected routes and neighbors, ignoring row order, uptime and age."""
    rows = []
    for finding in assessment["findings"]:
        evidence = finding["evidence"]
        fib = evidence.get("forwarding", evidence)
        row = dict(module=fib["module"], prefixes=[e["prefix"] for e in fib["entries"]])
        if "path" in evidence:
            path = evidence["path"]
            row["path"] = [path[k] for k in ("action", "interface", "next_hop", "vni")]
        if "adjacency" in evidence:
            row["mac"] = evidence["adjacency"]["entries"][0]["mac"]
        if "nve" in evidence:
            nve = evidence["nve"]
            row["interface"] = nve["interface"]
            row["peer"] = {k: v for k, v in nve["peer"].items() if k != "uptime"}
            row["vni"] = nve["vni"]
            row["underlay"] = _identities(nve["underlay"])
        rows.append(canonical_sha256(row))
    return sorted(rows)


def verify(host, observations, config, read):
    """Read each required command once per host; no caller-supplied command text."""
    families = {row["target"]["af"] for row in observations}
    tunnels = [
        p
        for row in observations
        for p in row["target"]["paths"]
        if p.get("underlay_paths")
    ]
    families.update(f"ipv{ip_address(p['next_hop']).version}" for p in tunnels)
    fib, neighbors, nve = [], [], {"sources": []}
    interfaces = {
        name: info["vrf"]
        for name, info in parse_overlay_running_config(config)["interfaces"].items()
    }
    try:
        modules = route_leak_modules.required(
            route_leak_modules.parse(read("show module"))
        )
        for af in sorted(families):
            fib.append(
                forwarding.parse(
                    read(forwarding.COMMANDS[f"forwarding_{af}_all_vrfs"]), af
                )
            )
            key = "arp_all_vrfs" if af == "ipv4" else "ipv6_neighbor_all_vrfs"
            neighbors.append(
                route_leak_adjacency.parse(read(route_leak_adjacency.COMMANDS[key]), af)
            )
        if tunnels:
            for key, cmd in route_leak_nve.COMMANDS.items():
                nve.update(route_leak_nve.parse(key, read(cmd)))
    except DesiredError:
        raise
    except ValueError as exc:
        fail(
            f"{host}: 投入前の module・FIB・隣接情報を解析できません。{exc}",
            "DESIRED_INCOMPLETE",
        )
    for row in observations:
        target = row["target"]
        if target["modules"] != modules:
            fail(f"{host}: 転送 module が作業 Before と異なります。", "DESIRED_STALE")
        result = assess(
            target,
            forwarding=fib,
            adjacency=neighbors,
            interface_vrfs=interfaces,
            nve=nve,
        )
        if result["result"] == "UNKNOWN":
            fail(
                f"{host} / {target['vrf']} / {target['address']}: 投入前の転送根拠が不足しています。",
                "DESIRED_INCOMPLETE",
            )
        if result["result"] != "PASS" or _identities(row["assessment"]) != _identities(
            result
        ):
            fail(
                f"{host} / {target['vrf']} / {target['address']}: 転送経路または隣接が作業 Before から変わりました。",
                "DESIRED_STALE",
            )
