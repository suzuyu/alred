"""Non-blocking Config consistency review, independent of drift and health."""

import json

from .allocation_vpc import groups
from .desired_state import effective


def placement_warnings(resources, *, vpc=None, pools=()):
    warnings = []

    def warn(kind, key, code, field, values, message):
        warnings.append(
            dict(
                kind=kind,
                key=key,
                code=code,
                field=field,
                values=values,
                message=message,
            )
        )

    def different(kind, key, code, field, values, message):
        if len(values) > 1 and any(
            v != next(iter(values.values())) for v in values.values()
        ):
            warn(kind, key, code, field, values, message)

    for (kind, key), placements in sorted(
        resources.items(), key=lambda item: str(item[0])
    ):
        svi = {h: r for h, r in placements.items() if isinstance(r.get("svi"), dict)}
        if kind == "l2vnis":
            for field in ("vrf", "l3vni"):
                different(
                    kind,
                    key,
                    "SVI_REFERENCE_MISMATCH",
                    field,
                    {h: r.get(field) for h, r in svi.items()},
                    "SVI の所属が異なります。意図した VRF／参照 L3VNI か確認し、必要なら変更候補を作成してください。",
                )
            if any(r["svi"].get("gateway_mode") == "anycast" for r in svi.values()):
                for field in (
                    "gateway_mode",
                    "ipv4_addresses",
                    "ipv6_addresses",
                    "ipv6_link_local",
                ):
                    different(
                        kind,
                        key,
                        "ANYCAST_GATEWAY_MISMATCH",
                        "svi." + field,
                        {
                            h: sorted(r["svi"][field])
                            if isinstance(r["svi"].get(field), list)
                            else r["svi"].get(field)
                            for h, r in svi.items()
                        },
                        "同じ L2VNI の anycast Gateway 設定が異なります。AF の有無・Gateway アドレス・明示 link-local を確認してください。",
                    )
            for field in ("mtu", "ipv6_nd_suppress_ra"):
                different(
                    kind,
                    key,
                    "SVI_OPTION_MISMATCH",
                    "svi." + field,
                    {h: r["svi"].get(field) for h, r in svi.items()},
                    "SVI option に差があります。未設定と明示値の差も含みます。設計上の意図を確認してください。",
                )
        for pair, members in (vpc or {}).items():
            values = {h: placements[h].get("vlan") for h in members if h in placements}
            if not values or all(v is None for v in values.values()):
                continue
            if pair.endswith(":unresolved"):
                warn(
                    kind,
                    key,
                    "VPC_PAIR_UNRESOLVED",
                    "vlan",
                    values,
                    "vPC ペアが未確認です。domain と相互 peer-keepalive の Config を確認してください。",
                )
            else:
                different(
                    kind,
                    key,
                    "VPC_VLAN_MISMATCH",
                    "vlan",
                    values,
                    "同じ vPC ペアの VLAN が異なります。両系の VLAN／VNI 対応を確認してください。",
                )
        for pool in pools:
            if pool["scope"] != "device_group":
                continue
            values = {
                h: placements[h].get("vlan") for h in pool["members"] if h in placements
            }
            different(
                kind,
                key,
                "GROUP_VLAN_MISMATCH",
                "vlan",
                values,
                f"VLAN プールの Device Group {pool['group_id']} 内で VLAN が異なります。統一要否を確認してください。",
            )
        for host, row in placements.items():
            vlan = row.get("vlan")
            applicable = [
                p
                for p in pools
                if p["scope"] == "device_group" and host in p["members"]
            ]
            if (
                vlan is not None
                and applicable
                and not any(_allowed(vlan, p) for p in applicable)
            ):
                warn(
                    kind,
                    key,
                    "GROUP_VLAN_OUT_OF_RANGE",
                    "vlan",
                    {host: vlan},
                    "Device Group の VLAN プール範囲外です。管理者に範囲・除外ルールと既存 VLAN の扱いを確認してください。",
                )
    # Multiple pools can describe the same group; do not repeat the same warning.
    unique, seen = [], set()
    for warning in warnings:
        key = json.dumps(warning, sort_keys=True)
        if key not in seen:
            unique.append(warning)
            seen.add(key)
    return unique


def _allowed(vlan, pool):
    def contains(ranges):
        for value in ranges:
            a, _, b = value.partition("-")
            if int(a) <= vlan <= int(b or a):
                return True
        return False

    return contains(pool["ranges"]) and not contains(pool["exclusions"])


def observation_warnings(observed):
    resources, records = {}, {}
    for host, data in sorted(observed["hosts"].items()):
        if data["status"] != "OBSERVED":
            continue
        records[host] = data.get("vpc", dict(domain=None, keepalive=None))
        for kind in ("l2vnis", "l3vnis"):
            for row in data["resources"][kind]:
                key = row["vni"] if kind == "l2vnis" else row["vrf"]
                resources.setdefault((kind, key), {})[host] = row
    pairs = groups(records)
    pairs = {
        key
        if all(records[h]["keepalive"] for h in members) or key.endswith(":unresolved")
        else key + ":unresolved": members
        for key, members in pairs.items()
    }
    return placement_warnings(
        resources, vpc=pairs, pools=observed.get("vlan_pools", [])
    )


def document_warnings(document):
    resources = {}
    for kind in ("l2vnis", "l3vnis"):
        for row in document["spec"][kind]:
            key = row["vni"] if kind == "l2vnis" else row["vrf"]
            resources[kind, key] = {
                h: effective(row, h) for h in row["targets"]["devices"]
            }
    return placement_warnings(resources)
