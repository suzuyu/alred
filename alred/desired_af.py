"""Bounded AF presentation from effective desired/observed placements, no I/O."""

import json
from hashlib import sha256

DIRECTIONS = ("import", "export", "import_evpn", "export_evpn")


def af_value(placement, side, af):
    value = placement.get(side)
    if side == "observed" and placement.get("status") == "UNKNOWN":
        return {"state": "unknown"}
    if value is None:
        return {"state": "absent"}
    families = value.get("address_families", {})
    if af not in families:
        return {"state": "unset"}
    # RT order has no semantic significance; preserve all other policy values.
    result = json.loads(json.dumps(families[af]))
    for direction, rt in result.get("route_targets", {}).items():
        result["route_targets"][direction] = sorted(
            set(rt if isinstance(rt, list) else [rt])
        )
    return {"state": "configured", "settings": result}


def group_patterns(row, af, view="compare", query="", status=""):
    groups = {}
    for p in row["placements"]:
        desired, observed = af_value(p, "desired", af), af_value(p, "observed", af)
        comparison = (
            "unknown"
            if observed["state"] == "unknown"
            else "unmanaged"
            if desired["state"] == "absent"
            else "equal"
            if desired == observed
            else "different"
        )
        if status and comparison != status:
            continue
        values = (
            {"desired": desired, "observed": observed}
            if view == "compare"
            else {view: desired if view == "desired" else observed}
        )
        key = json.dumps(values, sort_keys=True, separators=(",", ":"))
        if query and query.casefold() not in (p["hostname"] + key).casefold():
            continue
        group = groups.setdefault(
            key, dict(id=sha256(key.encode()).hexdigest(), values=values, members=[])
        )
        group["members"].append(
            dict(
                hostname=p["hostname"],
                status=comparison,
                collected_at=(p.get("source") or {}).get("collected_at"),
            )
        )
    for group in groups.values():
        group["members"].sort(key=lambda m: m["hostname"])
    return sorted(groups.values(), key=lambda g: g["id"])


def summary(row, af):
    side = "desired" if row.get("id") else "observed"
    patterns = group_patterns(row, af, side)
    known = sum(
        len(g["members"]) for g in patterns if g["values"][side]["state"] != "unknown"
    )
    result = dict(
        side=side,
        patterns=len(patterns),
        confirmed=known,
        unknown=len(row["placements"]) - known,
        rt={},
        bgp={},
        observation_unknown=sum(
            p.get("status") == "UNKNOWN" for p in row["placements"]
        ),
    )
    for direction in DIRECTIONS:
        labels = set()
        for g in patterns:
            val = g["values"][side]
            if val["state"] != "configured":
                labels.add(
                    {
                        "unknown": "未確認",
                        "absent": "配置なし",
                        "unset": "未指定" if side == "desired" else "未設定",
                    }[val["state"]]
                )
                continue
            rt = val["settings"].get("route_targets", {}).get(direction, [])
            count = len([v for v in rt if v != "auto"])
            label = "auto" if "auto" in rt else ""
            if count:
                label += ("＋" if label else "") + f"明示 {count} 件"
            labels.add(label or ("未指定" if side == "desired" else "明示設定なし"))
        result["rt"][direction] = (
            next(iter(labels)) if len(labels) == 1 else "機器差あり"
        )
    for field in (
        "advertise_l2vpn_evpn",
        "redistribute_direct",
        "redistribute_static",
        "maximum_paths_ibgp",
    ):
        values = {
            json.dumps(
                g["values"][side].get("settings", {}).get(field)
                if g["values"][side]["state"] == "configured"
                else {
                    "unknown": "未確認",
                    "absent": "配置なし",
                    "unset": "AF 未設定／未指定",
                }[g["values"][side]["state"]],
                sort_keys=True,
            )
            for g in patterns
        }
        result["bgp"][field] = (
            "機器差あり"
            if len(values) > 1
            else json.loads(next(iter(values)))
            if values
            else None
        )
    return result


def compact_row(row):
    """Do not send effective device configs/target dictionaries in list rows."""
    placements = row["placements"]
    counts = {
        side: sum(p.get(side) is not None for p in placements)
        for side in ("desired", "observed")
    }
    fields = {}
    for field in ("vni", "mode", "vlan"):
        labels = set()
        for placement in placements:
            config = placement.get("desired") or placement.get("observed") or {}
            label = str(config.get(field, "—"))
            if field == "vlan":
                label = (
                    f"VLAN {config[field]}" if config.get(field) is not None
                    else "VLAN 不要（new L3VNI）" if config.get("mode") == "new_l3vni"
                    else "VLAN 未確認"
                )
            labels.add(label)
        values = sorted(labels)
        fields[field] = dict(values=values[:3], total=len(values))
    result = {k: v for k, v in row.items() if k not in {"placements", "resource"}}
    result.update(
        placements=[],
        resource={},
        placement_summary=dict(counts=counts, fields=fields),
        af_summary={af: summary(row, af) for af in ("ipv4", "ipv6")},
    )
    return result


def pattern_page(
    row,
    af,
    view,
    query="",
    status="",
    offset=0,
    limit=25,
    group_id="",
    member_query="",
    member_offset=0,
):
    groups = group_patterns(row, af, view, query, status)
    if group_id:
        group = next((g for g in groups if g["id"] == group_id), None)
        members = (
            []
            if group is None
            else [
                m
                for m in group["members"]
                if member_query.casefold() in m["hostname"].casefold()
            ]
        )
        return dict(
            members=members[member_offset : member_offset + limit], total=len(members)
        )
    return dict(
        items=[
            dict(
                id=g["id"],
                values=g["values"],
                count=len(g["members"]),
                comparisons=sorted({m["status"] for m in g["members"]}),
            )
            for g in groups[offset : offset + limit]
        ],
        total=len(groups),
        devices=sum(len(g["members"]) for g in groups),
    )
