"""Prove an existing VRF's import filter is independent of a new transit VRF."""

import re

from .route_leak_config import graph, project
from .schema import canonical_sha256
from .transform import split_config_sections


def _policy(body, name, vni, *, created):
    asns = re.findall(r"^router bgp (\d+)$", body, re.M)
    if len(asns) != 1 or len(asns[0]) > 5 or not 0 < int(asns[0]) <= 65535:
        return None
    own = f"{asns[0]}:{vni}"
    try:
        model = graph(body)
        relations, unresolved = project(body)
    except ValueError:
        return None
    if unresolved or not relations:
        return None
    references = set()
    for row in relations:
        if (
            row["policy"]["type"] != "import"
            or name in {row["vrf"]["name"], row["peer_vrf"]["name"]}
            or own in row["source_rts"]
        ):
            return None
        references.add(
            (
                row["vrf"]["name"],
                row["address_family"],
                row["policy"]["import_route_map"],
            )
        )
    resource = model["vrfs"].get(name)
    if created:
        if not resource or resource["vni"] != vni or not resource["afs"]:
            return None
        for af in resource["afs"].values():
            if af["export_rts"] != [own] or af["export_evpn"] != [own]:
                return None
    elif resource:
        return None
    mentioned = {
        n for row in relations for n in (row["vrf"]["name"], row["peer_vrf"]["name"])
    }
    definitions, bindings, seen = [], set(), set()
    for section in split_config_sections(body):
        if not section:
            continue
        header = section[0].strip()
        lines = [line for line in section if line.strip()]
        if header.startswith(
            (
                "route-map ",
                "ip prefix-list ",
                "ipv6 prefix-list ",
                "ip extcommunity-list ",
            )
        ):
            definitions.append(lines)
        if not header.startswith("vrf context "):
            continue
        vrf = header.removeprefix("vrf context ")
        if vrf in seen:
            return None
        seen.add(vrf)
        if vrf in mentioned:
            definitions.append(lines)
        family = None
        for raw in lines[1:]:
            line = raw.strip()
            if line.startswith("address-family "):
                match = re.fullmatch(r"address-family (ipv[46]) unicast", line)
                if not match:
                    return None
                family = match[1]
            elif "route-target" in line.split():
                target = re.fullmatch(
                    r"route-target (both|import|export) (auto|[0-9]{1,10}:[0-9]{1,10})(?: evpn)?",
                    line,
                )
                if not family or not target:
                    return None
                direction, rt = target.groups()
                if vrf == name and direction in {"export", "both"} and rt != "auto":
                    return None
                if vrf != name and direction in {"import", "both"}:
                    if rt == "auto":
                        other_vni = model["vrfs"][vrf]["vni"]
                        if not other_vni:
                            return None
                        rt = f"{asns[0]}:{other_vni}"
                    # Also compare numerically if the original decimal fields have leading zeros.
                    if tuple(map(int, rt.split(":"))) == (int(asns[0]), vni):
                        return None
            elif re.search(r"\b(?:import|export) map\b", line):
                m = re.fullmatch(r"import map (\S+)", line)
                key = (vrf, family, m[1]) if m else None
                if key not in references or key in bindings:
                    return None
                bindings.add(key)
    if bindings != references:
        return None
    return dict(
        auto_rt=own,
        bindings=[list(key) for key in sorted(bindings)],
        policy_sha256=canonical_sha256(
            dict(definitions=sorted(definitions), relations=relations)
        ),
    )


def review(original, after, current, name, vni):
    if not re.search(r"^\s*import map \S+", current, re.M):
        return None
    existing = _policy(original, name, vni, created=False)
    if existing and existing == _policy(after, name, vni, created=True) == _policy(
        current, name, vni, created=True
    ):
        return existing
    return None
