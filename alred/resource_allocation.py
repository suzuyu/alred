"""Project-local, transactional IP/VNI/VLAN pools shared by CLI and Web.

Authorization of settings and scope belongs to the trusted caller. Ownership and
lifecycle protection are additionally checked here. Observations must come from
the common Config adapter, never directly from a user's HTTP body.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import uuid

from .project import Project


class AllocationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(message, code="ALLOCATION_INVALID"):
    raise AllocationError(code, message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(value, label, maximum=200):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(c) < 32 for c in value):
        fail(f"{label} は {maximum} 文字以内の空でない文字列にしてください。")
    return value.strip()


def _id(value):
    value = _text(value, "ID", 128)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
        fail("ID は英数字・ハイフン・アンダースコア・ピリオド・コロンにしてください。")
    return value


def _integer(value, label, low=0, high=16777215):
    if type(value) is not int or value < low or value > high:
        fail(f"{label} は {low}～{high} の整数にしてください。")
    return value


def _list(value, label, maximum=1000):
    if not isinstance(value, list) or len(value) > maximum:
        fail(f"{label} は {maximum} 件以下の配列にしてください。")
    return value


def _ranges(value, high):
    result = []
    for item in _list(value, "数値範囲", 128):
        if not isinstance(item, str) or not re.fullmatch(r"\d+(?:-\d+)?", item):
            fail("数値範囲は 101-199 または 101 の形式にしてください。")
        parts = item.split("-")
        start, end = int(parts[0]), int(parts[-1])
        if not 1 <= start <= end <= high:
            fail(f"数値範囲は 1～{high} の昇順にしてください。")
        result.append((start, end))
    result.sort()
    if any(left[1] >= right[0] for left, right in zip(result, result[1:])):
        fail("同じ種類の範囲が重複しています。")
    return result


def _nets(value, version):
    result = []
    for item in _list(value, "CIDR", 128):
        try:
            if not isinstance(item, str):
                raise ValueError()
            net = ipaddress.ip_network(item, strict=True)
            if net.version != version:
                raise ValueError()
        except ValueError:
            fail(f"IPv{version} CIDR とネットワーク境界を確認してください。")
        result.append(net)
    result.sort(key=lambda n: (int(n.network_address), n.prefixlen))
    if any(a.overlaps(b) for a, b in zip(result, result[1:])):
        fail("同じ AF の親 CIDR が重複・包含しています。")
    return result


def _within(value, ranges):
    return any(start <= value <= end for start, end in ranges)


def _overlap(left, right):
    return any(a <= d and c <= b for a, b in left for c, d in right)


LEGACY_VLAN_FIELDS = {"vlan_ranges", "vlan_exclusions", "vlan_scope", "vlan_pools"}

def pool_settings(value):
    """Public VNI/IP settings; historical VLAN configuration is not editable."""
    return {k: deepcopy(v) for k, v in value.items() if k not in LEGACY_VLAN_FIELDS}


def _normalize_settings(raw):
    if not isinstance(raw, dict):
        fail("Fabric のプール設定を object で指定してください。")
    if set(raw) & LEGACY_VLAN_FIELDS:
        fail("VLAN の範囲・除外・権限は VLAN 割当方針で設定してください。割当プールから VLAN 項目を削除してください。")
    allowed = {"vrfs"} | {f"{kind}_{suffix}" for kind in ("l2vni", "l3vni") for suffix in ("ranges", "exclusions")}
    if set(raw) - allowed:
        fail("未対応のプール設定項目があります。")
    result = {}
    for kind in ("l2vni", "l3vni"):
        high = 16777215
        ranges = _ranges(raw.get(f"{kind}_ranges", []), high)
        exclusions = _ranges(raw.get(f"{kind}_exclusions", []), high)
        for low, end in exclusions:
            cursor = low
            for start, stop in ranges:
                if start <= cursor <= stop:
                    cursor = stop + 1
            if cursor <= end:
                fail(f"{kind} の除外範囲を親範囲内にしてください。")
        for suffix, values in (("ranges", ranges), ("exclusions", exclusions)):
            result[f"{kind}_{suffix}"] = [str(a) if a == b else f"{a}-{b}" for a, b in values]
    if _overlap(_ranges(result["l2vni_ranges"], 16777215), _ranges(result["l3vni_ranges"], 16777215)):
        fail("L2VNI と L3VNI の範囲が重複しています。", "ALLOCATION_CONFLICT")
    vrfs = []
    for item in _list(raw.get("vrfs", []), "VRF", 1000):
        fields = {"id", "name", "state"} | {f"ipv{af}_{s}" for af in (4, 6) for s in ("ranges", "exclusions", "prefixes")}
        if not isinstance(item, dict) or set(item) - fields:
            fail("VRF の設定項目を確認してください。")
        ident = _id(item.get("id"))
        if any(v["id"] == ident for v in vrfs):
            fail("VRF ID が重複しています。")
        name = _text(item.get("name", ident), "VRF 名", 128)
        if any(v["name"] == name for v in vrfs):
            fail("同じ Fabric の VRF 名が重複しています。")
        if item.get("state", "prepared") != "prepared":
            fail("プールの state は prepared です。機器の存在は観測から確認します。")
        vrf = {"id": ident, "name": name, "state": "prepared"}
        for af in (4, 6):
            ranges = _nets(item.get(f"ipv{af}_ranges", []), af)
            exclusions = _nets(item.get(f"ipv{af}_exclusions", []), af)
            if any(not any(net.subnet_of(parent) for parent in ranges) for net in exclusions):
                fail("除外 CIDR は一つの親 CIDR に収めてください。")
            prefixes = _list(item.get(f"ipv{af}_prefixes", list(range(24, 29)) if af == 4 else [64]), "許可 Prefix", 128)
            maximum = 30 if af == 4 else 126
            prefixes = sorted(set(_integer(p, "Prefix", 1, maximum) for p in prefixes))
            vrf[f"ipv{af}_ranges"] = [str(n) for n in ranges]
            vrf[f"ipv{af}_exclusions"] = [str(n) for n in exclusions]
            vrf[f"ipv{af}_prefixes"] = prefixes
        vrfs.append(vrf)
    result["vrfs"] = sorted(vrfs, key=lambda v: v["id"])
    return result


def _number(settings, kind, used):
    high = 4094 if kind == "vlan" else 16777215
    ranges = _ranges(settings[f"{kind}_ranges"], high)
    blocks = _ranges(settings[f"{kind}_exclusions"], high) + [(v, v) for v in used]
    blocks.sort()
    for start, end in ranges:
        cursor = start
        for low, high in blocks:
            if high < cursor:
                continue
            if low > cursor:
                break
            cursor = high + 1
        if cursor <= end:
            return cursor
    fail(f"{kind} の許可範囲に空きがありません。", "ALLOCATION_EXHAUSTED")


def _subnet(vrf, af, prefix, used):
    if prefix not in vrf[f"ipv{af}_prefixes"]:
        fail(f"IPv{af} /{prefix} は許可されていません。")
    parents = _nets(vrf[f"ipv{af}_ranges"], af)
    excluded = _nets(vrf[f"ipv{af}_exclusions"], af)
    blocks = sorted([(int(n.network_address), int(n.broadcast_address)) for n in excluded + used])
    bits = 32 if af == 4 else 128
    size = 1 << (bits - prefix)
    for parent in parents:
        if parent.prefixlen > prefix:
            continue
        cursor = int(parent.network_address)
        end = int(parent.broadcast_address)
        for low, high in blocks:
            if high < cursor:
                continue
            if low > cursor + size - 1:
                break
            cursor = ((high + size) // size) * size
        if cursor + size - 1 <= end:
            cls = ipaddress.IPv4Network if af == 4 else ipaddress.IPv6Network
            address = ipaddress.IPv4Address if af == 4 else ipaddress.IPv6Address
            return {"subnet": str(cls((cursor, prefix))), "gateway": f"{address(cursor + 1)}/{prefix}"}
    fail(f"IPv{af} /{prefix} の許可範囲に連続した空きがありません。", "ALLOCATION_EXHAUSTED")


def _observation(raw):
    if not isinstance(raw, dict) or raw.get("complete") is not True:
        fail("全 Project の Config 観測が不足しています。収集・解析を確認してください。", "ALLOCATION_COVERAGE")
    if not isinstance(raw.get("source_hash"), str) or not re.fullmatch(r"[0-9a-f]{64}", raw["source_hash"]):
        fail("観測元の hash を確認してください。", "ALLOCATION_COVERAGE")
    result = {"source_hash": raw["source_hash"], "used_vlans": {}, "used_vnis": set(), "used_subnets": {}, "vrf_l3vnis": {}, "used_vrfs": {}}
    for key in ("used_vlans", "used_subnets", "vrf_l3vnis", "used_vrfs"):
        if not isinstance(raw.get(key, {}), dict):
            fail("観測の利用状況の形式を確認してください。", "ALLOCATION_COVERAGE")
    result["host_vlans"] = { _id(f): {_id(h): {_integer(n, "VLAN", 1, 4094) for n in _list(v, "VLAN", 4094)} for h, v in values.items()} for f, values in raw.get("host_vlans", {}).items()}
    result["source_hosts"] = {}
    if "sources" in raw:
        for source in _list(raw["sources"], "観測元", 100000):
            if not isinstance(source, dict):
                fail("観測元の形式を確認してください。", "ALLOCATION_COVERAGE")
            host = _id(source.get("hostname"))
            for fabric in _list(source.get("fabric_ids", []), "観測 Fabric", 10000):
                result["source_hosts"].setdefault(_id(fabric), set()).add(host)
    result["verify_targets"] = "sources" in raw
    result["vpc_groups"] = {}
    groups = raw.get("vpc_groups", {})
    if not isinstance(groups, dict):
        fail("vPC グループの観測形式を確認してください。", "ALLOCATION_COVERAGE")
    for fabric, values in groups.items():
        if not isinstance(values, dict):
            fail("vPC グループの観測形式を確認してください。", "ALLOCATION_COVERAGE")
        result["vpc_groups"][_id(fabric)] = {str(domain): {_id(host) for host in _list(hosts, "vPC メンバー", 1000)} for domain, hosts in values.items()}
    result["used_vnis"] = set(_integer(n, "観測 VNI", 1) for n in _list(raw.get("used_vnis", []), "観測 VNI", 1000000))
    for fabric, values in raw.get("used_vlans", {}).items():
        result["used_vlans"][_id(fabric)] = set(_integer(n, "観測 VLAN", 1, 4094) for n in _list(values, "観測 VLAN", 4094))
    for fabric, values in raw.get("used_subnets", {}).items():
        if not isinstance(values, dict):
            fail("観測 subnet の VRF を確認してください。")
        result["used_subnets"][_id(fabric)] = {}
        for vrf, nets in values.items():
            parsed = []
            for net in _list(nets, "観測 subnet", 100000):
                try:
                    if not isinstance(net, str):
                        raise ValueError()
                    parsed.append(ipaddress.ip_network(net, strict=True))
                except (ValueError, TypeError):
                    fail("観測 subnet の CIDR を確認してください。", "ALLOCATION_COVERAGE")
            result["used_subnets"][fabric][_text(vrf, "観測 VRF", 128)] = parsed
    for fabric, values in raw.get("vrf_l3vnis", {}).items():
        if not isinstance(values, dict):
            fail("観測 L3VNI の VRF を確認してください。")
        result["vrf_l3vnis"][_id(fabric)] = {_text(v, "観測 VRF", 128): _integer(n, "観測 L3VNI", 1) for v, n in values.items() if n is not None}
        result["used_vnis"].update(result["vrf_l3vnis"][fabric].values())
    for fabric, values in raw.get("used_vrfs", {}).items():
        result["used_vrfs"][_id(fabric)] = {_text(v, "観測 VRF", 128) for v in _list(values, "観測 VRF", 100000)}
    return result


def _request(raw):
    allowed = {"fabric_id", "vrf_id", "count", "ipv4_prefix", "ipv6_prefix", "new_l3vni", "requested_l3vni", "transit_vlan", "targets", "vlan_pool_id", "device_group"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        fail("割当要求の項目を確認してください。")
    result = {"fabric_id": _id(raw.get("fabric_id")), "vrf_id": _id(raw["vrf_id"]) if raw.get("vrf_id") else "", "count": _integer(raw.get("count", 1), "セグメント数", 0, 8)}
    for af in (4, 6):
        value = raw.get(f"ipv{af}_prefix")
        result[f"ipv{af}_prefix"] = _integer(value, "Prefix", 1, 30 if af == 4 else 126) if value is not None else None
    if type(raw.get("new_l3vni", False)) is not bool:
        fail("new_l3vni は boolean にしてください。")
    result["new_l3vni"] = raw.get("new_l3vni", False)
    if raw.get("requested_l3vni") is not None:
        if not result["new_l3vni"] or result["count"] != 0:
            fail("希望 L3VNI 番号は新規 VRF の単独割当で指定してください。")
        result["requested_l3vni"] = _integer(raw["requested_l3vni"], "希望 L3VNI", 1)
    if raw.get("transit_vlan") is not None:
        if not result["new_l3vni"] or result["count"] != 0:
            fail("transit VLAN は新規 VRF の単独割当で指定してください。")
        result["transit_vlan"] = _integer(raw["transit_vlan"], "transit VLAN", 1, 4094)
    if (result["new_l3vni"] or result["ipv4_prefix"] is not None or result["ipv6_prefix"] is not None) and not result["vrf_id"]:
        fail("SVI または新規 L3VNI の割当には VRF 名を指定してください。")
    if result["count"] == 0 and (not result["new_l3vni"] or result["ipv4_prefix"] is not None or result["ipv6_prefix"] is not None):
        fail("セグメント数 0 は IP 割当なしの新規 L3VNI のみ対応します。")
    if raw.get("vlan_pool_id") or raw.get("device_group"):
        fail("旧 VLAN プール指定は廃止しました。VLAN 割当方針の selection を指定してください。")
    result["targets"] = sorted(set(_id(v) for v in _list(raw.get("targets", []), "対象機器", 1000)))
    if not result["targets"]:
        fail("対象機器を 1 台以上指定してください。")
    return result


def _active(state):
    return [r for r in state["reservations"] if r["state"] != "released"]


IP_POLICY_FIELDS = tuple(f"ipv{af}_{suffix}" for af in (4, 6) for suffix in ("ranges", "exclusions", "prefixes"))


def address_space_for(state, fabric_id, vrf_id):
    """Return an explicitly assigned domain; VNI/name equality never joins it."""
    wanted = {"fabric_id": fabric_id, "vrf_id": vrf_id}
    for ident, space in state.get("address_spaces", {}).items():
        if wanted in space["members"]:
            return ident, space
    return None


def effective_settings(state, fabric_id):
    """Resolve one authoritative IP policy without modifying local VRF identity."""
    settings = deepcopy(state["settings"].get(fabric_id))
    if settings is None:
        return {}
    for vrf in settings["vrfs"]:
        assigned = address_space_for(state, fabric_id, vrf["id"])
        if assigned:
            ident, space = assigned
            vrf.update({field: deepcopy(space[field]) for field in IP_POLICY_FIELDS})
            vrf["address_space_id"] = ident
    return settings


def _members(state, fabric, vrf):
    assigned = address_space_for(state, fabric, vrf["id"])
    if not assigned:
        return [(fabric, vrf)]
    result = []
    for member in assigned[1]["members"]:
        settings = state["settings"].get(member["fabric_id"], {})
        local = next((v for v in settings.get("vrfs", []) if v["id"] == member["vrf_id"]), None)
        if local is None:
            fail("共有アドレス空間の VRF 参照が欠損しています。設定を確認してください。", "ALLOCATION_STORAGE")
        result.append((member["fabric_id"], local))
    return result


def _normalize_address_space(raw):
    if not isinstance(raw, dict) or set(raw) - {"name", "members", *IP_POLICY_FIELDS}:
        fail("共有アドレス空間の設定項目を確認してください。")
    name = _text(raw.get("name"), "共有アドレス空間名", 128)
    members = []
    for member in _list(raw.get("members"), "所属 VRF", 1000):
        if not isinstance(member, dict) or set(member) != {"fabric_id", "vrf_id"}:
            fail("所属 VRF は fabric_id と vrf_id で指定してください。")
        value = {"fabric_id": _id(member["fabric_id"]), "vrf_id": _id(member["vrf_id"])}
        if value in members:
            fail("共有アドレス空間の所属 VRF が重複しています。")
        members.append(value)
    if len({m["fabric_id"] for m in members}) < 2:
        fail("共有アドレス空間は 2 つ以上の Fabric の VRF を指定してください。")
    members.sort(key=lambda m: (m["fabric_id"], m["vrf_id"]))
    # The AF validation/defaults are identical for local and shared policies.
    policy = _normalize_settings({"vrfs": [{"id": "policy", **{k: raw[k] for k in IP_POLICY_FIELDS if k in raw}}]})["vrfs"][0]
    return {"name": name, "members": members, **{k: policy[k] for k in IP_POLICY_FIELDS}}


def _member_observed(obs, fabric):
    if not any(fabric in obs[field] for field in ("used_vlans", "used_vrfs", "used_subnets")):
        fail("共有アドレス空間の参加 Fabric の観測が不足しています。Config を確認してください。", "ALLOCATION_COVERAGE")


def _preview(state, request, observed, roles=None, *, vlan_choices=None, l2vni_choices=None, desired_vnis=(), desired_vrfs=()):
    req = _request(request)
    if vlan_choices is None and req['count']:
        fail('VLAN 割当方針を保存し、Overlay の自動アサインまたは vlan-preview を使用してください。旧方式での VLAN 採番は廃止しました。', 'ALLOCATION_STATE')
    obs = _observation(observed)
    settings = effective_settings(state, req["fabric_id"])
    if not settings:
        fail("対象 Fabric のプールを admin が設定してください。")
    vrf = next((v for v in settings["vrfs"] if v["id"] == req["vrf_id"]), None)
    if not vrf:
        if req["ipv4_prefix"] is not None or req["ipv6_prefix"] is not None:
            fail("IP 自動割当には対象 VRF のプールを admin が設定してください。")
        vrf = {"id": req["vrf_id"], "name": req["vrf_id"]}
    fabric = req["fabric_id"]
    if fabric not in obs["used_vlans"] and fabric not in obs["used_vrfs"] and fabric not in obs["used_subnets"]:
        fail("対象 Fabric の観測がありません。公開台帳と Config を確認してください。", "ALLOCATION_COVERAGE")
    if obs["verify_targets"] and not set(req["targets"]).issubset(obs["source_hosts"].get(fabric, set())):
        fail("対象機器が指定 Fabric の観測元にありません。", "ALLOCATION_COVERAGE")
    for identity, group in obs["vpc_groups"].get(fabric, {}).items():
        selected = group.intersection(req["targets"])
        if not selected:
            continue
        if identity.partition(":")[2] == "unresolved" or len(group) != 2:
            fail("対象 " + ", ".join(sorted(selected)) + ": 保存済み Config から vPC ペアを一意に識別できません。"
                 "同じ domain の peer-keepalive source／destination の相互対応・VRF・Config の取得漏れを確認してください。", "ALLOCATION_COVERAGE")
        if not group.issubset(req["targets"]):
            fail("対象 " + ", ".join(sorted(selected)) + ": vPC 対向の選択が " + str(len(group - selected))
                 + " 台不足しています。ペアの両機を選択してください。", "ALLOCATION_COVERAGE")
    used_vnis = obs["used_vnis"].union(desired_vnis)
    if vlan_choices is not None and (req["new_l3vni"] or len(vlan_choices) != req["count"] or any(not x or set(x) != set(req["targets"]) for x in vlan_choices)):
        fail("VLAN 割当方針の候補と L2 の件数・対象が一致しません。L3VNI は別に作成してください。")
    members = _members(state, fabric, vrf)
    for member_fabric, _ in members:
        _member_observed(obs, member_fabric)
    identities = {(fid, local["id"]) for fid, local in members}
    used_subnets = [net for fid, local in members for net in obs["used_subnets"].get(fid, {}).get(local["name"], [])]
    from .removal_holds import active as active_holds, protects_vrf
    for hold in active_holds(state):
        used_vnis.update(hold["resources"]["vnis"])
        if protects_vrf(state, hold, fabric, vrf):
            used_subnets.extend(ipaddress.ip_network(p) for p in hold["resources"]["subnets"])
    existing_l3 = obs["vrf_l3vnis"].get(fabric, {}).get(vrf["name"])
    exists = vrf["name"] in obs["used_vrfs"].get(fabric, set()) or existing_l3 is not None or vrf["name"] in desired_vrfs
    for row in _active(state):
        if row.get("l3vni") is not None:
            used_vnis.add(row["l3vni"])
        if row["fabric_id"] == fabric and (row["vrf_id"] == vrf["id"] or row["vrf_name"] == vrf["name"]) and row.get("new_l3vni") and req["new_l3vni"]:
            fail("この VRF の L3VNI は既に予約されています。", "ALLOCATION_CONFLICT")
        for segment in row["segments"]:
            used_vnis.add(segment["l2vni"])
            if (row["fabric_id"], row["vrf_id"]) in identities:
                for af in (4, 6):
                    if segment.get(f"ipv{af}"):
                        used_subnets.append(ipaddress.ip_network(segment[f"ipv{af}"]["subnet"]))
    if req["new_l3vni"]:
        if exists:
            fail("指定 VRF は観測済みです。既存 VRF として使用してください。", "ALLOCATION_CONFLICT")
        l3vni = req.get("requested_l3vni")
        if l3vni is None:
            l3vni = _number(settings, "l3vni", used_vnis)
        else:
            if not _within(l3vni, _ranges(settings["l3vni_ranges"], 16777215)) or _within(l3vni, _ranges(settings["l3vni_exclusions"], 16777215)):
                fail("希望 L3VNI は許可範囲外または除外番号です。", "ALLOCATION_CONFLICT")
            if l3vni in used_vnis:
                fail("希望 L3VNI は使用中または予約済みです。", "ALLOCATION_CONFLICT")
        used_vnis.add(l3vni)
    else:
        if (req["ipv4_prefix"] is not None or req["ipv6_prefix"] is not None) and not exists:
            fail("既存 VRF の存在を観測できません。新規 VRF の作成または Config を確認してください。", "ALLOCATION_COVERAGE")
        l3vni = existing_l3
    segments = []
    for index in range(req["count"]):
        assignments = vlan_choices[index]
        if l2vni_choices is None:
            l2vni = _number(settings, "l2vni", used_vnis)
        else:
            l2vni = l2vni_choices[index]
            _protect_number(settings, "l2vni", l2vni)
            if l2vni in used_vnis:
                fail("指定した L2VNI は使用中・予約済みです。", "ALLOCATION_CONFLICT")
        used_vnis.add(l2vni)
        segment = {"vlan_assignments": assignments, "l2vni": l2vni, "ipv4": None, "ipv6": None}
        for af in (4, 6):
            prefix = req[f"ipv{af}_prefix"]
            if prefix is not None:
                item = _subnet(vrf, af, prefix, [n for n in used_subnets if n.version == af])
                segment[f"ipv{af}"] = item
                used_subnets.append(ipaddress.ip_network(item["subnet"]))
        segments.append(segment)
    result = {"revision": state["revision"], "request": req, "fabric_id": fabric, "vrf_id": vrf["id"], "vrf_name": vrf["name"], "new_l3vni": req["new_l3vni"], "l3vni": l3vni, "segments": segments, "source_hash": obs["source_hash"]}
    if vrf.get("address_space_id"):
        result["address_space_id"] = vrf["address_space_id"]
    result["candidate_hash"] = _hash(result)
    return result


def _protect_settings(previous, settings, rows, observed, fabric):
    for row in rows:
        if row["fabric_id"] != fabric:
            continue
        vrf = next((v for v in settings["vrfs"] if v["id"] == row["vrf_id"]), None)
        has_ip = any(segment.get("ipv4") or segment.get("ipv6") for segment in row["segments"])
        had_pool = previous and any(v["id"] == row["vrf_id"] for v in previous["vrfs"])
        if ((has_ip or had_pool) and not vrf) or (vrf and vrf["name"] != row["vrf_name"]):
            fail("有効な割当がある VRF の削除・名称変更はできません。", "ALLOCATION_CONFLICT")
        for segment in row["segments"]:
            _protect_number(settings, 'l2vni', segment['l2vni'])
            for af in (4, 6):
                if segment.get(f"ipv{af}"):
                    _protect_net(vrf, ipaddress.ip_network(segment[f"ipv{af}"]["subnet"]))
        if row.get("new_l3vni"):
            _protect_number(settings, "l3vni", row["l3vni"])
    if previous and observed is not None:
        obs = _observation(observed)
        for kind in ("l2vni", "l3vni"):
            used = obs["used_vlans"].get(fabric, set()) if kind == "vlan" else obs["used_vnis"]
            old = _ranges(previous[f"{kind}_ranges"], 4094 if kind == "vlan" else 16777215)
            for number in used:
                if _within(number, old):
                    _protect_number(settings, kind, number)
        for old in previous["vrfs"]:
            for net in obs["used_subnets"].get(fabric, {}).get(old["name"], []):
                if (any(net.subnet_of(p) for p in _nets(old[f"ipv{net.version}_ranges"], net.version))
                        and not any(net.subnet_of(p) for p in _nets(old[f"ipv{net.version}_exclusions"], net.version))):
                    vrf = next((v for v in settings["vrfs"] if v["id"] == old["id"] and v["name"] == old["name"]), None)
                    if not vrf:
                        fail("観測済み割当のある VRF の削除・名称変更はできません。", "ALLOCATION_CONFLICT")
                    _protect_net(vrf, net)


def _protect_number(settings, kind, number):
    high = 4094 if kind == "vlan" else 16777215
    if not _within(number, _ranges(settings[f"{kind}_ranges"], high)) or _within(number, _ranges(settings[f"{kind}_exclusions"], high)):
        fail("使用中・予約済みの番号を範囲外・除外へ変更できません。", "ALLOCATION_CONFLICT")


def _protect_net(vrf, net):
    af = net.version
    if not any(net.subnet_of(p) for p in _nets(vrf[f"ipv{af}_ranges"], af)) or any(net.overlaps(p) for p in _nets(vrf[f"ipv{af}_exclusions"], af)):
        fail("使用中・予約済み subnet は一つの親 CIDR に保持し、除外と重複させないでください。", "ALLOCATION_CONFLICT")


class ResourceAllocation:
    """One database per initialized Project; no network access or Web dependency."""
    def __init__(self, project_root, *, actor_name=None):
        self.actor_name = actor_name
        self.project = project_root if isinstance(project_root, Project) else Project(project_root)
        with self.project.locked(readonly=True) as db:
            self.project_id = self.project.meta(db)["id"]
        self.path = self.project.path(".alred/resource-allocation.sqlite3")

    @staticmethod
    def _decode_state(payload, project_id):
        try:
            state = json.loads(payload)
            if (type(state['schema_version']) is not int or state['schema_version'] not in (1, 2, 3, 4, 5, 6)
                    or state['project_id'] != project_id
                    or type(state.get('revision')) is not int or state['revision'] < 0
                    or not isinstance(state.get('settings'), dict) or not isinstance(state.get('reservations'), list)
                    or not isinstance(state.get('address_spaces', {}), dict)
                    or not isinstance(state.get('vlan_policies', {}), dict)
                    or not isinstance(state.get('allocation_submissions', {}), dict)
                    or not isinstance(state.get('vlan_intents', {}), dict)
                    or not isinstance(state.get('desired_allocation_bindings', {}), dict)
                    or (state['schema_version'] == 1 and state.get('address_spaces'))
                    or (state['schema_version'] < 4 and (state.get('vlan_policies') or state.get('allocation_submissions') or state.get('vlan_intents') or state.get('desired_allocation_bindings')))):
                raise ValueError()
            for row in state["reservations"]:
                if not isinstance(row, dict):
                    raise ValueError()
                request = row.get("request", {})
                if not isinstance(request, dict):
                    raise ValueError()
                if row.get("transit_vlan") is None:
                    if request.get("transit_vlan") is not None or "transit_devices" in row or "traditional_policy_hash" in row:
                        raise ValueError()
                    continue
                transit, devices = row["transit_vlan"], row.get("transit_devices")
                if (state["schema_version"] < 5 or type(transit) is not int or not 1 <= transit <= 4094
                        or row["request"].get("transit_vlan") != transit or row.get("new_l3vni") is not True
                        or row["segments"] or not isinstance(devices, dict) or not devices
                        or not all(isinstance(d, str) and d for d in devices.values())
                        or len(devices) != len(set(devices.values()))
                        or not set(row["request"]["targets"]) <= devices.keys()):
                    raise ValueError()
            from .removal_holds import check_ledger
            check_ledger(state)
        except (ValueError, KeyError, TypeError):
            fail('割当台帳の schema／Project ID を確認してください。', 'ALLOCATION_STORAGE')
        state.setdefault('address_spaces', {})
        return state

    @contextmanager
    def read_snapshot(self):
        """Consistent read-only view for policy/desired-state resolution.

        Does not create/migrate the database or reserve a SQLite writer. New
        allocation policies require an initialized ledger before this call.
        """
        for suffix in ('', '-journal', '-wal', '-shm'):
            self.project.path(f'.alred/resource-allocation.sqlite3{suffix}')
        if not self.path.is_file():
            fail('割当設定を保存してから候補を取得してください。')
        db = sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=10, isolation_level=None)
        try:
            db.execute('BEGIN')
            row = db.execute('SELECT payload FROM allocation_state WHERE id=1').fetchone()
            if row is None:
                fail('割当台帳がありません。', 'ALLOCATION_STORAGE')
            yield db, self._decode_state(row[0], self.project_id)
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
                fail('割当台帳を別の処理が使用中です。再読込してください。', 'ALLOCATION_STORAGE')
            raise
        finally:
            db.close()

    @contextmanager
    def _db(self, *, write=False):
        # Project.path rechecks symlinks for each access, including journal files.
        for suffix in ("", "-journal", "-wal", "-shm"):
            self.project.path(f".alred/resource-allocation.sqlite3{suffix}")
        if write or not self.path.exists():
            self.project.capacity(1024 * 1024)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        db = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS allocation_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS allocation_audit (revision INTEGER PRIMARY KEY, created_at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, subject TEXT NOT NULL)")
            columns = {r[1] for r in db.execute("PRAGMA table_info(allocation_audit)")}
            for column in ("actor_name_at_event", "actor_kind"):
                if column not in columns:
                    db.execute(f"ALTER TABLE allocation_audit ADD COLUMN {column} TEXT")
            row = db.execute("SELECT payload FROM allocation_state WHERE id=1").fetchone()
            if row is None:
                state = {"schema_version": 1, "project_id": self.project_id, "revision": 0, "settings": {}, "address_spaces": {}, "reservations": []}
                db.execute("INSERT INTO allocation_state VALUES (1, ?)", (_json(state),))
            else:
                state = self._decode_state(row[0], self.project_id)
            yield db, state
            db.commit()
        except sqlite3.OperationalError as exc:
            db.rollback()
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                fail("割当台帳を別の処理が使用中です。状態を更新して再実行してください。", "ALLOCATION_STORAGE")
            raise
        except sqlite3.DatabaseError as exc:
            db.rollback()
            if any(message in str(exc).lower() for message in ("file is not a database", "database disk image is malformed")):
                fail("割当台帳を読み取れません。バックアップと保存先を確認してください。", "ALLOCATION_STORAGE")
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def snapshot(self):
        with self._db() as (db, state):
            state["history"] = [dict(zip(("revision", "created_at", "actor", "action", "reason", "subject", "actor_name_at_event", "actor_kind"), row)) for row in db.execute("SELECT * FROM allocation_audit ORDER BY revision DESC LIMIT 200")]
            return state

    def read_vlan_pools(self, fabric_id):
        """Read observation policy without a write lock, migration, or audit read."""
        from . import allocation_vlan as vlan_rules

        for suffix in ("", "-journal", "-wal", "-shm"):
            self.project.path(f".alred/resource-allocation.sqlite3{suffix}")
        if not self.path.exists():
            return []
        db = None
        try:
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='allocation_state'").fetchone():
                return []
            row = db.execute("SELECT payload FROM allocation_state WHERE id=1").fetchone()
            if row is None:
                fail("VLAN プールの保存状態を確認してください。", "ALLOCATION_STORAGE")
            try:
                state = self._decode_state(row[0], self.project_id)
                return vlan_rules.normalize(state["settings"].get(fabric_id, {}).get("vlan_pools", []))
            except (ValueError, KeyError, TypeError):
                fail("VLAN プールの保存形式を確認してください。", "ALLOCATION_STORAGE")
        except sqlite3.DatabaseError as exc:
            raise AllocationError("ALLOCATION_STORAGE", "VLAN プールの保存先・整合性・ロックを確認してください。") from exc
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _expect(state, revision):
        _integer(revision, "期待 revision", 0, 2**63 - 1)
        if state["revision"] != revision:
            fail("設定・予約が更新されています。再読込して候補を確認してください。", "ALLOCATION_STALE")

    def _commit(self, db, state, actor, action, reason, subject):
        actor = _text(actor, "実施者", 200)
        reason = _text(reason, "理由", 1000)
        state["revision"] += 1
        if state.get("removal_holds"):
            from .removal_holds import check_ledger, ensure_no_conflicts
            check_ledger(state)
            ensure_no_conflicts(db, state)
        now = datetime.now(timezone.utc).isoformat()
        payload = _json(state)
        # Budget a rewrite plus rollback journal before touching the previous
        # committed ledger; a long-lived ledger can exceed the initial 1 MiB.
        self.project.capacity(len(payload.encode("utf-8")) * 2 + self.path.stat().st_size + 65536)
        db.execute("UPDATE allocation_state SET payload=? WHERE id=1", (payload,))
        db.execute("INSERT INTO allocation_audit VALUES (?,?,?,?,?,?,?,?)", (state["revision"], now, actor, action, reason, subject, self.actor_name, "web" if actor.startswith("web:") else "cli"))

    def save_settings(self, fabric_id, settings, expected_revision, *, actor, reason, observed=None):
        # Manual execution holds the common Project shared lock from admission
        # through the last send. Freeze policy expansion until that guard exits;
        # the lock order is Project -> allocation ledger, never the reverse.
        with self.project.locked() as project_db:
            from .lab_composition_allocations import protect
            protect(self.project,project_db,settings)
            return self._save_settings(fabric_id, settings, expected_revision,
                                       actor=actor, reason=reason, observed=observed)

    def _save_settings(self, fabric_id, settings, expected_revision, *, actor, reason, observed=None):
        fabric_id = _id(fabric_id)
        raw_settings = settings
        settings = _normalize_settings(raw_settings)
        with self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            previous = state["settings"].get(fabric_id)
            # Historical reservations still refer to these immutable settings.
            # They are never accepted as input or used for new allocations.
            settings.update({k: deepcopy(v) for k, v in (previous or {}).items() if k in LEGACY_VLAN_FIELDS})
            for old in (previous or {}).get("vrfs", []):
                if not address_space_for(state, fabric_id, old["id"]):
                    continue
                new = next((v for v in settings["vrfs"] if v["id"] == old["id"]), None)
                raw_vrf = next((v for v in raw_settings.get("vrfs", []) if v.get("id") == old["id"]), {})
                if new is None or new["name"] != old["name"]:
                    fail("共有アドレス空間に属する VRF の削除・名称変更はできません。", "ALLOCATION_CONFLICT")
                if any(raw_vrf.get(field) for field in IP_POLICY_FIELDS):
                    fail("共有 VRF の IP 範囲・除外・Prefix は共有アドレス空間側で編集してください。", "ALLOCATION_CONFLICT")
                new.update({field: [] for field in IP_POLICY_FIELDS})
            for other, value in state["settings"].items():
                if other == fabric_id:
                    continue
                left = _ranges(settings["l2vni_ranges"], 16777215) + _ranges(settings["l3vni_ranges"], 16777215)
                right = _ranges(value["l2vni_ranges"], 16777215) + _ranges(value["l3vni_ranges"], 16777215)
                if _overlap(left, right):
                    fail("同じ Project の別 Fabric と VNI 範囲が重複しています。", "ALLOCATION_CONFLICT")
            if observed is not None and observed.get("complete"):
                obs = _observation(observed)
                l2_ranges = _ranges(settings["l2vni_ranges"], 16777215)
                if any(_within(number, l2_ranges) for values in obs["vrf_l3vnis"].values() for number in values.values()):
                    fail("観測済み L3VNI を L2VNI 範囲に含められません。", "ALLOCATION_CONFLICT")
            l2_ranges = _ranges(settings["l2vni_ranges"], 16777215)
            if any(row.get("l3vni") is not None and _within(row["l3vni"], l2_ranges) for row in _active(state)):
                fail("有効な割当が参照する L3VNI を L2VNI 範囲へ変更できません。", "ALLOCATION_CONFLICT")
            if previous and observed is None and previous != settings:
                # Without observation only additive ranges are safe, not a shrink.
                _require_additive(previous, settings)
            next_state = dict(state, settings={**state["settings"], fabric_id: settings})
            _protect_settings(effective_settings(state, fabric_id), effective_settings(next_state, fabric_id), _active(state), observed, fabric_id)
            state["settings"][fabric_id] = settings
            self._commit(db, state, actor, "settings.save", reason, fabric_id)
            return {"revision": state["revision"], "fabric_id": fabric_id, "settings": pool_settings(settings)}

    def save_vrf(self, fabric_id, vrf, expected_revision, *, actor, reason, observed=None):
        """Patch one local IP policy under the same Project/revision guard."""
        with self.project.locked() as project_db:
            from .lab_composition_allocations import protect
            protect(self.project,project_db,vrf)
            state = self.snapshot()
            self._expect(state, expected_revision)
            settings = pool_settings(state["settings"].get(fabric_id, {}))
            ident = _id(vrf.get("id"))
            if address_space_for(state, fabric_id, ident):
                fail("共有 VRF は共有アドレス空間の設定で編集してください。", "ALLOCATION_CONFLICT")
            settings["vrfs"] = [v for v in settings.get("vrfs", []) if v["id"] != ident] + [vrf]
            return self._save_settings(fabric_id, settings, expected_revision, actor=actor, reason=reason, observed=observed)

    def save_address_space(self, space_id, settings, expected_revision, *, actor, reason, observed):
        """Atomically join prepared local VRFs, or edit their single IP policy.

        Initial joins require no live reservations and preserve every previous
        parent/exclusion. Membership remains immutable until a dedicated migration
        workflow can reconcile operation ownership and external routing state.
        """
        space_id = _id(space_id)
        settings = _normalize_address_space(settings)
        obs = _observation(observed)
        with self.project.locked() as project_db:
            from .lab_composition_allocations import protect
            protect(self.project,project_db,settings)
            with self._db(write=True) as (db, state):
                self._expect(state, expected_revision)
                old_space = state["address_spaces"].get(space_id)
                if old_space and old_space["members"] != settings["members"]:
                    fail("作成済み共有アドレス空間の所属 VRF は変更できません。移行機能は後続対応です。", "ALLOCATION_CONFLICT")
                members = []
                for member in settings["members"]:
                    fabric, vrf_id = member["fabric_id"], member["vrf_id"]
                    _member_observed(obs, fabric)
                    local = next((v for v in state["settings"].get(fabric, {}).get("vrfs", []) if v["id"] == vrf_id), None)
                    if local is None:
                        fail("共有する VRF を各 Fabric のプール設定へ先に登録してください。")
                    existing = address_space_for(state, fabric, vrf_id)
                    if existing and existing[0] != space_id:
                        fail("指定 VRF は別の共有アドレス空間に所属しています。", "ALLOCATION_CONFLICT")
                    members.append((fabric, local))
                identities = {(fabric, local["id"]) for fabric, local in members}
                rows = [row for row in _active(state) if (row["fabric_id"], row["vrf_id"]) in identities]
                if not old_space and rows:
                    fail("有効な予約がある VRF は共有へ統合できません。未投入予約を解除してください。使用中・計画使用中は移行機能の対象です。", "ALLOCATION_CONFLICT")
                for fabric, local in members:
                    previous = old_space or local
                    for af in (4, 6):
                        parents = _nets(settings[f"ipv{af}_ranges"], af)
                        old_parents = _nets(previous[f"ipv{af}_ranges"], af)
                        old_exclusions = _nets(previous[f"ipv{af}_exclusions"], af)
                        if not old_space:
                            # Initial grouping must not silently lose a previously
                            # managed region or make an excluded region allocatable.
                            if any(not any(net.subnet_of(parent) for parent in parents) for net in old_parents):
                                fail("初回共有では各 VRF の管理 CIDR を共有プール内に保持してください。", "ALLOCATION_CONFLICT")
                            excluded = _nets(settings[f"ipv{af}_exclusions"], af)
                            if any(not any(net.subnet_of(parent) for parent in excluded) for net in old_exclusions):
                                fail("初回共有では各 VRF の除外 CIDR を共有プールの除外内に保持してください。", "ALLOCATION_CONFLICT")
                        for net in obs["used_subnets"].get(fabric, {}).get(local["name"], []):
                            if (net.version == af and any(net.subnet_of(parent) for parent in old_parents)
                                    and not any(net.subnet_of(exclusion) for exclusion in old_exclusions)):
                                _protect_net(settings, net)
                for row in rows:
                    if row.get("address_space_id") != space_id:
                        fail("予約と共有アドレス空間の対応を確認してください。", "ALLOCATION_CONFLICT")
                    for segment in row["segments"]:
                        for af in (4, 6):
                            if segment.get(f"ipv{af}"):
                                _protect_net(settings, ipaddress.ip_network(segment[f"ipv{af}"]["subnet"]))
                for _, local in members:
                    local.update({field: [] for field in IP_POLICY_FIELDS})
                state["address_spaces"][space_id] = settings
                # A v1 reader must fail closed instead of interpreting the now
                # empty local IP fields as unmanaged ranges during manual apply.
                state["schema_version"] = max(2, state["schema_version"])
                self._commit(db, state, actor, "address-space.save", reason, space_id)
                return {"revision": state["revision"], "address_space_id": space_id, "settings": settings}

    @contextmanager
    def _vlan_context(self, request):
        if isinstance(request, dict) and request.get("transit_vlan") is not None:
            from .vlan_allocation import VlanAllocations
            req = _request(request)
            api = VlanAllocations(self.project)
            with self.project.locked(readonly=True) as db:
                yield api._context(db, req["fabric_id"], include_other_fabrics=True)
        else:
            yield None

    def _candidate(self, db, state, request, observed, roles, context):
        used, vrfs = set(), set()
        transit = None
        if isinstance(request, dict) and request.get("new_l3vni") is True:
            from .desired_store import DesiredStore
            from .desired_state import DesiredError
            req = _request(request)
            transit = req.get("transit_vlan")
            try:
                for fabric, doc in DesiredStore.current_fabrics(db, self.project_id, req["fabric_id"]):
                    spec = doc["spec"]
                    for kind in ("l2vnis", "l3vnis"):
                        used.update(row["vni"] for row in spec[kind])
                    if fabric == req["fabric_id"]:
                        vrfs.update(row["vrf"] for row in spec["l3vnis"])
                    if transit is not None:
                        from .desired_state import effective
                        devices = set(context["devices"].values())
                        if any(effective(item, host).get("vlan") == transit
                               for kind in ("l2vnis", "l3vnis") for item in spec[kind]
                               for host, placement in item["targets"]["devices"].items()
                               if fabric == req["fabric_id"] or placement["device_id"] in devices):
                            fail("transit VLAN は採用済みの希望配置で使用されています。", "ALLOCATION_CONFLICT")
            except DesiredError as exc:
                fail(str(exc), "ALLOCATION_COVERAGE")
        row = _preview(state, request, observed, roles, desired_vnis=used, desired_vrfs=vrfs)
        if transit is not None:
            from .allocation_vlan import validate_traditional_occupancy
            from .vlan_allocation import VlanAllocations
            policy = VlanAllocations._policy(state, context)
            rule = policy["spec"].get("traditional_l3", {})
            if not rule.get("allow_create") or not set(roles or ()) & set(rule["roles"]):
                fail("新規 VRF の transit VLAN を使用できる方針・権限が必要です。", "ALLOCATION_FORBIDDEN")
            if observed.get("inventory_revision") != policy["inventory_revision"]:
                fail("公開台帳と transit VLAN の観測世代が一致しません。", "ALLOCATION_STALE")
            validate_traditional_occupancy(policy, {}, {transit}, _observation(observed))
            if any(c["vlan"] == transit for c in VlanAllocations._claims(state, policy, fabric_devices=context["fabric_devices"])):
                fail("transit VLAN は別の割当で確保されています。", "ALLOCATION_CONFLICT")
            row.update(transit_vlan=transit, transit_devices=dict(policy["devices"]), traditional_l3=rule, traditional_policy_hash=policy["hash"],
                       vlan_scope=dict(type="fabric", members=[]))
            del row["candidate_hash"]
            row["candidate_hash"] = _hash(row)
        return row

    def preview(self, request, observed, *, roles=None):
        with self._vlan_context(request) as context, self._db() as (db, state):
            return self._candidate(db, state, request, observed, roles, context)

    def reserve(self, request, observed, expected_revision, candidate_hash, *, actor, reason, roles=None):
        with self._vlan_context(request) as context, self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            result = self._candidate(db, state, request, observed, roles, context)
            if result["candidate_hash"] != candidate_hash:
                fail("候補または観測が変わりました。候補を再確認してください。", "ALLOCATION_STALE")
            row = dict(result, id=uuid.uuid4().hex, actor=_text(actor, "予約者"), reason=_text(reason, "予約理由", 1000), state="reserved", created_at=datetime.now(timezone.utc).isoformat(), operation_ref=None, plan_hash=None)
            if row.get("transit_vlan") is not None:
                state["schema_version"] = max(state["schema_version"], 5)
            state["reservations"].append(row)
            self._commit(db, state, actor, "reservation.create", reason, row["id"])
            return {"revision": state["revision"], "reservation": row}

    def release(self, reservation_id, expected_revision, *, actor, is_admin=False, reason):
        with self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            row = self._row(state, reservation_id)
            if not is_admin and actor != row["actor"]:
                fail("予約解除は管理者または予約した編集者本人が実施してください。", "ALLOCATION_FORBIDDEN")
            if row["state"] != "reserved" or row.get("submission_ref"):
                fail("申請関連・計画使用中・投入中・使用中の割当は単純解除できません。", "ALLOCATION_STATE")
            row.update(state="released", released_at=datetime.now(timezone.utc).isoformat())
            self._commit(db, state, actor, "reservation.release", reason, row["id"])
            return {"revision": state["revision"], "reservation": row}

    @staticmethod
    def _row(state, reservation_id):
        _id(reservation_id)
        row = next((r for r in state["reservations"] if r["id"] == reservation_id), None)
        if row is None:
            fail("指定された予約がありません。")
        return row

    def bind(self, reservation_id, operation_ref, plan_hash, expected_revision, *, actor, replan_previous_ref=None):
        operation_ref = _text(operation_ref, "計画参照", 512)
        if not isinstance(plan_hash, str) or not re.fullmatch("[0-9a-f]{64}", plan_hash):
            fail("計画 hash を確認してください。")
        with self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            row = self._row(state, reservation_id)
            if row["state"] != "reserved":
                fail("未投入の未使用予約だけを計画へ固定できます。", "ALLOCATION_STATE")
            if row.get("submission_ref"):
                entry = state.get("allocation_submissions", {}).get(row["submission_ref"])
                if replan_previous_ref:
                    from pathlib import Path
                    from .operation import load_operation_metadata
                    previous = Path(replan_previous_ref)
                    if (not entry or entry["state"] != "submitted" or entry["plan_ref"] != replan_previous_ref
                            or not previous.resolve().is_relative_to(self.project.root.resolve())
                            or previous.is_symlink()
                            or load_operation_metadata(previous)["spec"]["lifecycle"] != "cancelled"):
                        fail("再計画元の取消・予約参照を確認できません。", "ALLOCATION_STATE")
                    entry.setdefault("previous_plans", []).append(dict(plan_ref=entry["plan_ref"], plan_hash=entry["plan_hash"]))
                    entry.update(plan_ref=operation_ref, plan_hash=plan_hash)
                if not entry or entry["state"] != "submitted" or entry["plan_hash"] != plan_hash or entry["plan_ref"] != operation_ref:
                    fail("申請と予約の関連確定・計画一致を確認してください。", "ALLOCATION_STATE")
            row.update(state="bound", operation_ref=operation_ref, plan_hash=plan_hash)
            self._commit(db, state, actor, "reservation.bind", "変更計画へ固定", row["id"])
            return {"revision": state["revision"], "reservation": row}

    def transfer_plan(self, reservation_id, previous_ref, previous_hash, operation_ref, plan_hash, expected_revision, *, actor):
        """One-time CAS handoff from an approved preparation to a before plan."""
        operation_ref = _text(operation_ref, "計画参照", 512)
        if not isinstance(plan_hash, str) or not re.fullmatch("[0-9a-f]{64}", plan_hash):
            fail("計画 hash を確認してください。")
        with self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            row = self._row(state, reservation_id)
            if row["state"] != "bound" or row["operation_ref"] != previous_ref or row["plan_hash"] != previous_hash:
                fail("事前計画の予約は既に引継ぎ済み、解除済み、または変更されています。", "ALLOCATION_STATE")
            if row.get("submission_ref"):
                entry = state.get("allocation_submissions", {}).get(row["submission_ref"])
                if (not entry or entry["state"] != "submitted" or entry["plan_ref"] != previous_ref
                        or entry["plan_hash"] != previous_hash):
                    fail("申請と引継ぎ元計画の関連が一致しません。", "ALLOCATION_STATE")
                entry.setdefault("previous_plans", []).append(dict(plan_ref=previous_ref, plan_hash=previous_hash))
                entry.update(plan_ref=operation_ref, plan_hash=plan_hash)
            row.update(operation_ref=operation_ref, plan_hash=plan_hash)
            self._commit(db, state, actor, "reservation.transfer_plan", "事前計画から before 計画へ固定", row["id"])
            return {"revision": state["revision"], "reservation": row}

    def transition(self, reservation_id, state_name, expected_revision, *, actor, operation_ref, plan_hash=None, reason):
        allowed = {"bound": {"reserved", "inflight"}, "inflight": {"used", "unknown"}, "unknown": {"used"}, "used": set()}
        with self._db(write=True) as (db, state):
            self._expect(state, expected_revision)
            row = self._row(state, reservation_id)
            if row.get("purpose") == "ds05a_fixture_withdrawal":
                fail("撤去中の予約は復元確認後に専用の終了処理で解放します。", "ALLOCATION_STATE")
            if row["operation_ref"] != operation_ref or (plan_hash is not None and row["plan_hash"] != plan_hash):
                fail("予約と計画参照・hash が一致しません。", "ALLOCATION_CONFLICT")
            if state_name not in allowed.get(row["state"], set()):
                fail("この割当状態から指定の状態へ移行できません。", "ALLOCATION_STATE")
            row["state"] = state_name
            if state_name == "reserved":
                row.update(operation_ref=None, plan_hash=None)
            self._commit(db, state, actor, "reservation." + state_name, reason, row["id"])
            return {"revision": state["revision"], "reservation": row}


def _require_additive(previous, settings):
    """An incomplete collection must not freeze harmless initial pool extension."""
    for kind in ("l2vni", "l3vni"):
        maximum = 4094 if kind == "vlan" else 16777215
        new = _ranges(settings[f"{kind}_ranges"], maximum)
        for start, end in _ranges(previous[f"{kind}_ranges"], maximum):
            cursor = start
            for low, high in new:
                if low <= cursor <= high:
                    cursor = high + 1
            if cursor <= end:
                fail("プール縮小には全 Project の Config 観測が必要です。", "ALLOCATION_COVERAGE")
        if previous[f"{kind}_exclusions"] != settings[f"{kind}_exclusions"]:
            fail("除外範囲の変更には全 Project の Config 観測が必要です。", "ALLOCATION_COVERAGE")
    for old in previous["vrfs"]:
        new = next((v for v in settings["vrfs"] if v["id"] == old["id"] and v["name"] == old["name"]), None)
        if new is None:
            fail("VRF プール削除には全 Project の Config 観測が必要です。", "ALLOCATION_COVERAGE")
        for af in (4, 6):
            if any(not any(n.subnet_of(p) for p in _nets(new[f"ipv{af}_ranges"], af)) for n in _nets(old[f"ipv{af}_ranges"], af)) or old[f"ipv{af}_exclusions"] != new[f"ipv{af}_exclusions"]:
                fail("IP プール縮小・除外変更には全 Project の Config 観測が必要です。", "ALLOCATION_COVERAGE")
