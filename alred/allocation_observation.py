"""Bounded Config observation shared by CLI and Web allocation services.

Never connects to a device. An incomplete observation cannot authorize allocation.
"""

from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import re

from .collection_catalog import CatalogError
from .config_body import ConfigBodyError, project_config
from .health.overlay import parse_overlay_running_config, parse_evpn_control_plane_running_config
from .lab_ports import vlan_set
from .project_collections import ProjectCollections
from .transform import split_config_sections
from .allocation_vpc import keepalive, groups as vpc_groups
from .allocation_observation_cache import parse as cached_resources

VERSION = "allocation-observation-3"
MAX_CONFIG = 16 * 1024**2
MAX_TOTAL = 128 * 1024**2


def _merge_l3(mapping, name, vni):
    # A routed-only device may share a VRF with VTEPs without owning its L3VNI.
    # Absence is not a contradictory numeric VNI, and must not erase one.
    previous = mapping.get(name)
    if previous is not None and vni is not None and previous != vni:
        raise ValueError("同じ VRF に異なる L3VNI が観測されています。")
    mapping[name] = previous if vni is None else vni


def _map_vlan(mapping, vlan, vni):
    if vlan in mapping and mapping[vlan] != vni:
        raise ValueError("同じ VLAN に異なる VNI が観測されています。")
    mapping[vlan] = vni


def config_resources(text, platform):
    """Explicit resource statements; unknown relevant syntax invalidates coverage."""
    if platform not in {"nxos", "cisco_nxos", "eos", "arista_eos"}:
        raise ValueError("未対応 OS のため割当の利用状況を確認できません。")
    eos = platform in {"eos", "arista_eos"}
    vlans, vnis, vrfs, interfaces, vlan_vni = set(), set(), {}, [], {}
    normalized = re.sub(r"(?m)^vrf instance (\S+)\s*$", r"vrf context \1", text)
    overlay = parse_overlay_running_config(normalized)
    for name, vrf in overlay["vrfs"].items():
        vrfs[name] = vrf.get("l3vni")
        if vrf.get("l3vni"):
            vnis.add(vrf["l3vni"])
    vnis.update(int(key) for key in overlay.get("evpn_l2vnis", {}))
    domains = set()
    for line in text.splitlines():
        if line.startswith("vpc domain"):
            match = re.fullmatch(r"vpc domain (\d+)", line.strip())
            if not match:
                raise ValueError("vPC domain の形式を解析できません。")
            domains.add(match[1])
    if len(domains) > 1:
        raise ValueError("同じ機器に異なる vPC domain が観測されています。")
    for values in overlay.get("nve", {}).values():
        if isinstance(values, dict):
            vnis.update(int(key) for key in values if str(key).isdigit())
    for section in split_config_sections(text):
        if not section:
            continue
        head = section[0].strip()
        if head.startswith("vlan "):
            ids = vlan_set(head[5:])
            vlans.update(ids)
            for line in section[1:]:
                if line.strip().startswith("vn-segment"):
                    m = re.fullmatch(r"vn-segment (\d+)", line.strip())
                    if not m or len(ids) != 1:
                        raise ValueError("VLAN と VNI の対応が曖昧です。")
                    vni = int(m[1])
                    vnis.add(vni)
                    _map_vlan(vlan_vni, next(iter(ids)), vni)
        if re.match(r"(?:vrf context|vrf instance) ", head):
            match = re.fullmatch(r"(?:vrf context|vrf instance) (\S+)", head)
            if not match:
                raise ValueError("VRF 名の構文を解析できません。")
            vrf_name = match[1]
            vrfs.setdefault(vrf_name, None)
            for line in section[1:]:
                if not line.strip().startswith("vni "):
                    continue
                match = re.fullmatch(r"vni (\d+)(?: l3)?", line.strip())
                if not match:
                    raise ValueError("VRF の VNI 構文を解析できません。")
                vni = int(match[1])
                _merge_l3(vrfs, vrf_name, vni)
                vnis.add(vni)
        if head == "evpn":
            for line in section[1:]:
                if not line.strip().startswith("vni "):
                    continue
                match = re.fullmatch(r"vni (\d+) l2", line.strip())
                if not match:
                    raise ValueError("EVPN の VNI 構文を解析できません。")
                vnis.add(int(match[1]))
        if not head.startswith("interface "):
            continue
        interface = head.split(maxsplit=1)[1]
        vlan_match = re.fullmatch(r"Vlan(\d+)", interface, re.I)
        vlan = int(vlan_match[1]) if vlan_match else None
        if vlan is not None:
            vlans.add(vlan)
        vrf, addresses = "default", []
        for raw in section[1:]:
            line = raw.strip()
            if m := re.fullmatch(r"vrf (?:member |forwarding )?(\S+)", line):
                vrf = m[1]
            elif line.startswith("vrf "):
                raise ValueError("interface の VRF を解析できません。")
            if m := re.fullmatch(r"switchport (?:access vlan|trunk native vlan) (\d+)", line):
                vlans.add(int(m[1]))
            if m := re.fullmatch(r"vxlan vlan (\d+) vni (\d+)", line):
                vlans.add(int(m[1]))
                _map_vlan(vlan_vni, int(m[1]), int(m[2]))
                vnis.add(int(m[2]))
            elif m := re.fullmatch(r"vxlan vrf (\S+) vni (\d+)", line):
                _merge_l3(vrfs, m[1], int(m[2]))
                vnis.add(int(m[2]))
            elif line.startswith(("vxlan vlan ", "vxlan vrf ", "member vni ")):
                m = re.fullmatch(r"member vni (\d+)(?: associate-vrf)?", line)
                if not m:
                    raise ValueError("VNI の範囲・構文を解析できません。")
                vnis.add(int(m[1]))
            if not line.startswith(("ip address ", "ipv6 address ", "ip address virtual ", "ipv6 address virtual ")):
                continue
            ipv6 = line.startswith("ipv6")
            value = line.split("address ", 1)[1]
            explicit_link_local = ipv6 and value.endswith(" link-local")
            value = re.sub(r"^virtual ", "", value)
            value = re.sub(r"\s+(secondary|tag \d+|link-local)$", "", value)
            if value == "use-link-local-only":
                continue
            if explicit_link_local:
                try:
                    local = ipaddress.ip_interface(value if "/" in value else value + "/128")
                    if local.version != 6 or not local.ip.is_link_local:
                        raise ValueError()
                except ValueError as exc:
                    raise ValueError("IPv6 link-local のアドレスを解析できません。") from exc
                continue
            if not ipv6 and eos:
                parts = value.split()
                if len(parts) == 2:
                    value = "/".join(parts)
            try:
                address = ipaddress.ip_interface(value)
                if "/" not in value or address.version != (6 if ipv6 else 4):
                    raise ValueError
            except ValueError as exc:
                raise ValueError("IP の Prefix または動的アドレスを解析できません。") from exc
            if not address.ip.is_link_local:
                addresses.append(address)
        for address in addresses:
            vrfs.setdefault(vrf, None)
            interfaces.append(dict(interface=interface, vrf=vrf, vlan=vlan,
                                   subnet=str(address.network), gateway=str(address),
                                   af="IPv4" if address.version == 4 else "IPv6"))
    if any(not 1 <= n <= 16777215 for n in vnis):
        raise ValueError("VNI の範囲が不正です。")
    if re.search(r"(?m)^\s*system vlan.*reserve", text):
        raise ValueError("機種固有の予約 VLAN の解析が未対応です。除外方針を確認してください。")
    return dict(vlans=sorted(vlans), vnis=sorted(vnis), vrfs=vrfs,
                interfaces=interfaces, vlan_vni=vlan_vni,
                vpc_domain=parse_evpn_control_plane_running_config(text)["vpc_domain"],
                vpc_keepalive=keepalive(text) if not eos else None)


def observe(project_root):
    service = ProjectCollections(project_root)
    result = dict(complete=True, parser_version=VERSION, inventory_revision=service.state["current"],
                  used_vlans={}, used_vnis=[], used_subnets={}, vrf_l3vnis={}, used_vrfs={},
                  segments=[], issues=[], sources=[], vpc_groups={}, host_vlans={})
    used_vnis, remaining = set(), MAX_TOTAL
    vpc_records = {}
    for host, row in sorted(service.rows.items()):
        fabrics = row.get("fabric_ids", [])
        try:
            record = service.latest(host)
            if record is None:
                raise ValueError("成功した Config が共通管理にありません。収集・登録してください。")
            if record["object"]["size"] > min(MAX_CONFIG, remaining):
                raise ValueError("Config の解析上限（単一 16 MiB・合計 128 MiB）を超えています。")
            remaining -= record["object"]["size"]
            stamp = datetime.fromisoformat(record["collected_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
                raise ValueError("Config の取得日時が不正または未来です。")
            raw = service.catalog.content(record["id"])
            body = project_config(raw, hostname=host, mode="verbatim").content.decode("utf-8")
            parsed = cached_resources(body, row["device_type"], VERSION, config_resources)
            result["sources"].append(dict(hostname=host, fabric_ids=fabrics, record_id=record["id"],
                                          sha256=record["object"]["sha256"], collected_at=record["collected_at"]))
            used_vnis.update(parsed["vnis"])
            for fabric in fabrics:
                vpc_records.setdefault(fabric, {})[host] = dict(domain=parsed["vpc_domain"], keepalive=parsed["vpc_keepalive"])
                result["host_vlans"].setdefault(fabric, {})[host] = parsed["vlans"]
                result["used_vlans"].setdefault(fabric, []).extend(parsed["vlans"])
                result["used_vrfs"].setdefault(fabric, []).extend(parsed["vrfs"])
                mapping = result["vrf_l3vnis"].setdefault(fabric, {})
                for name, l3 in parsed["vrfs"].items():
                    _merge_l3(mapping, name, l3)
                for item in parsed["interfaces"]:
                    result["used_subnets"].setdefault(fabric, {}).setdefault(item["vrf"], []).append(item["subnet"])
                    result["segments"].append(dict(item, fabric_id=fabric, vrf_id=item["vrf"],
                        hosts=[host], interfaces=[item["interface"]], l2vni=parsed["vlan_vni"].get(item["vlan"]),
                        l3vni=parsed["vrfs"].get(item["vrf"]), collected_at=record["collected_at"],
                        source_record=record["id"], status="observed"))
        except (CatalogError, ConfigBodyError, UnicodeError, ValueError, OSError) as exc:
            result["complete"] = False
            result["issues"].append(dict(hostname=host, fabric_ids=fabrics,
                                         message=str(exc) if isinstance(exc, (ValueError, CatalogError)) else "保存済み Config を解析できません。"))
    result["vpc_groups"] = {fabric: vpc_groups(records) for fabric, records in vpc_records.items()}
    for field in ("used_vlans", "used_vrfs"):
        result[field] = {k: sorted(set(v)) for k, v in result[field].items()}
    for values in result["used_subnets"].values():
        for vrf, subnets in values.items():
            values[vrf] = sorted(set(subnets))
    result["used_vnis"] = sorted(used_vnis)
    merged = {}
    for row in result["segments"]:
        identity = (row["fabric_id"], row["vrf_id"], row["subnet"], row["gateway"], row["vlan"], row["l2vni"])
        if identity not in merged:
            row["evidence"] = [dict(hostname=row["hosts"][0], interface=row["interface"], record_id=row["source_record"], collected_at=row["collected_at"])]
            merged[identity] = row
        else:
            current = merged[identity]
            current["hosts"] = sorted(set(current["hosts"] + row["hosts"]))
            current["interfaces"] = sorted(set(current["interfaces"] + row["interfaces"]))
            current["evidence"].append(dict(hostname=row["hosts"][0], interface=row["interface"], record_id=row["source_record"], collected_at=row["collected_at"]))
            current["collected_at"] = min(current["collected_at"], row["collected_at"])
    result["segments"] = list(merged.values())
    result["source_hash"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result
