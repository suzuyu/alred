"""Offline desired delta review. Never an approval or an executable Operation."""

from copy import deepcopy
import hashlib
import re

from .allocation_observation import config_resources
from .allocation_vpc import groups
from .config_body import extract_nxos_config
from .desired_observation import config_projection, differences, observe
from .desired_state import effective, fail, identity, omit_rendered_defaults, validate
from .health.overlay import parse_overlay_running_config
from .overlay_render import (
    render_canonical_overlay_model,
    render_changeset,
    OverlayRenderError,
)
from .project_collections import ProjectCollections
from .schema import canonical_sha256, DocumentValidationError
from .transform import split_config_sections

VERSION = "desired-delta-9"


def _commands(lines):
    return (
        "\n".join(
            render_canonical_overlay_model(
                dict(
                    template="nxos_overlay_desired_delta.j2",
                    context=dict(commands=lines),
                )
            )
        )
        + "\n"
    )


def _safe(value):
    if isinstance(value, dict):
        for v in value.values():
            _safe(v)
    elif isinstance(value, list):
        for v in value:
            _safe(v)
    elif isinstance(value, str) and (any(ord(c) < 32 for c in value) or ";" in value):
        fail("生成 Config に改行・制御文字・セミコロンは使用できません。")


def _pair_changes(changes, facts):
    records = {
        h: dict(domain=f["vpc_domain"], keepalive=f["vpc_keepalive"])
        for h, f in facts.items()
    }
    pairs = groups(records)
    for change in changes:
        before, after = change["before"], change["after"]
        changed = {
            h
            for h in set((before or {}).get("targets", {}).get("devices", {}))
            | set((after or {}).get("targets", {}).get("devices", {}))
            if (
                effective(before, h)
                if before and h in before["targets"]["devices"]
                else None
            )
            != (
                effective(after, h)
                if after and h in after["targets"]["devices"]
                else None
            )
        }
        for name, members in pairs.items():
            if not changed.intersection(members):
                continue
            if (
                ":unresolved" in name
                or len(members) != 2
                or any(not records[h]["keepalive"] for h in members)
                or not set(members) <= changed
            ):
                fail(
                    "vPC の相互 keepalive と両系の変更範囲を確認してください。",
                    "DESIRED_INCOMPLETE",
                )


def _lookup(project, observed):
    catalog = ProjectCollections(project)
    bodies = {}
    for host, value in observed["hosts"].items():
        if value["status"] != "OBSERVED":
            fail(
                f"{host}: 未取得・解析不完全のため依存を確認できません。",
                "DESIRED_INCOMPLETE",
            )
        bodies[host] = extract_nxos_config(
            catalog.catalog.content(value["source"]["record_id"]), hostname=host
        ).body.decode()
    return bodies


def _svi_fields(value):
    result = {}
    for field, arg in value.items():
        if field == "description":
            result[field] = [f"description {arg}"]
        elif field == "mtu":
            result[field] = [f"mtu {arg}"]
        elif field in {"ipv4_addresses", "ipv6_addresses"}:
            stem = "ip address" if field == "ipv4_addresses" else "ipv6 address"
            result[field] = [f"{stem} {address}" for address in arg]
        elif field == "ipv6_link_local":
            result[field] = [f"ipv6 link-local {arg}"]
        elif field == "ipv6_nd_suppress_ra":
            result[field] = ["ipv6 nd suppress-ra"] if arg else []
        elif field == "gateway_mode" and arg == "anycast":
            result[field] = ["fabric forwarding mode anycast-gateway"]
        else:
            fail(f"SVI field {field} の差分生成は未対応です。", "DESIRED_UNSUPPORTED")
    return result


def _edit_l2(before, after, observed):
    if any(before.get(k) != after.get(k) for k in ("vni", "vlan", "vrf", "l3vni")):
        fail(
            "VNI・配置 VLAN・所属 VRF の変更は移行計画が必要です。",
            "DESIRED_UNSUPPORTED",
        )
    if ("svi" in before) != ("svi" in after):
        fail(
            "既存セグメントへの SVI 作成・削除は専用の依存検査が必要です。",
            "DESIRED_UNSUPPORTED",
        )
    forward, rollback = [], []

    def delta(header, old, new):
        remove = [v for v in old if v not in new]
        add = [v for v in new if v not in old]
        if remove or add:
            forward.extend(
                [header, *["  no " + v for v in remove], *["  " + v for v in add]]
            )
            rollback[0:0] = [
                header,
                *["  no " + v for v in add],
                *["  " + v for v in remove],
            ]

    if before.get("vlan_name") != after.get("vlan_name"):
        if "vlan_name" not in before and "vlan_name" in observed:
            fail("管理外 VLAN 名の上書きは明示取込が必要です。", "DESIRED_CONFLICT")
        delta(
            f"vlan {before['vlan']}",
            ["name " + before["vlan_name"]] if before.get("vlan_name") else [],
            ["name " + after["vlan_name"]] if after.get("vlan_name") else [],
        )
    old, new = _svi_fields(before.get("svi", {})), _svi_fields(after.get("svi", {}))
    for field in sorted(set(old) | set(new)):
        if old.get(field, []) == new.get(field, []):
            continue
        if field not in old and field in observed.get("svi", {}):
            fail("管理外 SVI field の上書きは明示取込が必要です。", "DESIRED_CONFLICT")
        delta(f"interface Vlan{before['vlan']}", old.get(field, []), new.get(field, []))
    return forward, rollback


def _af_commands(values, *, bgp):
    commands = []
    if bgp:
        if values.get("advertise_l2vpn_evpn"):
            commands.append("advertise l2vpn evpn")
        if "maximum_paths_ibgp" in values:
            commands.append(f"maximum-paths ibgp {values['maximum_paths_ibgp']}")
        for source in ("direct", "static"):
            setting = values.get("redistribute_" + source, {})
            if setting.get("enabled"):
                if not setting.get("route_map"):
                    fail(
                        "redistribute の既存 route-map を明示してください。",
                        "DESIRED_INCOMPLETE",
                    )
                commands.append(
                    f"redistribute {source} route-map {setting['route_map']}"
                )
    else:
        for direction, targets in sorted(values.get("route_targets", {}).items()):
            suffix = " evpn" if direction.endswith("_evpn") else ""
            stem = direction.removesuffix("_evpn")
            commands.extend(
                f"route-target {stem} {target}{suffix}"
                for target in ([targets] if isinstance(targets, str) else targets)
            )
    return commands


def _edit_l3(before, after, observed, parsed):
    if any(
        before.get(k) != after.get(k) for k in ("vni", "vrf", "vlan", "mode", "svi")
    ):
        fail("L3VNI の方式・SVI・配置変更は移行計画が必要です。", "DESIRED_UNSUPPORTED")
    if len(parsed["bgp_processes"]) != 1:
        fail("BGP process を一意に確認できません。", "DESIRED_INCOMPLETE")
    if differences(observed, before):
        fail(
            "L3VNI に管理外 field があります。明示取込してください。",
            "DESIRED_CONFLICT",
        )
    forward, rollback = [], []

    def emit(context, old, new, indent):
        remove = [x for x in old if x not in new]
        add = [x for x in new if x not in old]
        if remove or add:
            forward.extend(
                [
                    *context,
                    *[indent + "no " + x for x in remove],
                    *[indent + x for x in add],
                ]
            )
            rollback[0:0] = [
                *context,
                *[indent + "no " + x for x in add],
                *[indent + x for x in remove],
            ]

    vrf = before["vrf"]
    emit(
        [f"vrf context {vrf}"],
        ["rd " + before["rd"]] if before.get("rd") else [],
        ["rd " + after["rd"]] if after.get("rd") else [],
        "  ",
    )
    old_afs, new_afs = (
        before.get("address_families", {}),
        after.get("address_families", {}),
    )
    for af in sorted(set(old_afs) | set(new_afs)):
        if af not in new_afs or af not in old_afs:
            fail("AF の追加・削除は移行・依存確認が必要です。", "DESIRED_UNSUPPORTED")
        emit(
            [f"vrf context {vrf}", f"  address-family {af} unicast"],
            _af_commands(old_afs[af], bgp=False),
            _af_commands(new_afs[af], bgp=False),
            "    ",
        )
        emit(
            [
                f"router bgp {next(iter(parsed['bgp_processes']))}",
                f"  vrf {vrf}",
                f"    address-family {af} unicast",
            ],
            _af_commands(old_afs[af], bgp=True),
            _af_commands(new_afs[af], bgp=True),
            "      ",
        )
    return forward, rollback


def _command_sections(body):
    # A blank line in NX-OS output is a separator, including inside a stanza.
    return [[line for line in section if line.strip()]
            for section in split_config_sections(body) if section and section[0].strip()]


def _check_vlan_trunks(blocks, vlan, server_trunks, peer_link=None):
    from .lab_ports import vlan_set

    policies = {}
    members = {}
    interfaces = set()
    server_ports = {"interface " + port.lower() for port in server_trunks}
    network_ports = {}
    for block in blocks:
        header = block[0].strip().lower()
        lines = [" ".join(line.lower().split()) for line in block[1:]]
        if any(line.startswith(("inherit port-profile ", "system default switchport trunk",
                                "system default switchport mode trunk", "switchport vlan mapping ",
                                "switchport private-vlan ", "switchport mode private-vlan",
                                "switchport mode dot1q-tunnel", "encapsulation dot1q "))
               for line in [header, *lines]):
            fail(f"{header}: VLAN {vlan} の継承・変換・カプセル化の参照を確認してください。", "DESIRED_INCOMPLETE")
        is_interface = header.startswith("interface ")
        channel = [line for line in lines if line.startswith("channel-group ")]
        if is_interface:
            if "vpc peer-link" in lines:
                network_ports[header] = "vPC peer-link"
            elif any(line.startswith("evpn multisite ") for line in lines):
                network_ports[header] = "EVPN Multi-Site"
            elif any(line == "spanning-tree port type network" or
                     line.startswith("spanning-tree port type network ") for line in lines):
                network_ports[header] = "spanning-tree port type network"
            if header in interfaces:
                fail(f"{header}: interface 定義が重複しています。", "DESIRED_INCOMPLETE")
            interfaces.add(header)
            if channel:
                group = re.fullmatch(r"channel-group (\d+)(?: mode (?:active|passive|on))?", channel[0])
                if len(channel) != 1 or not group or not re.fullmatch(r"interface ethernet[0-9]+(?:/[0-9]+){1,2}", header):
                    fail(f"{header}: Port-channel の所属を確認してください。", "DESIRED_INCOMPLETE")
                members[header] = "interface port-channel" + group[1]
        trunk = [line for line in lines if line.startswith(("switchport ", "no switchport "))
                 and "trunk" in line.split()]
        if not trunk:
            continue
        if "no switchport" in lines or any(line.startswith("switchport mode ") and line != "switchport mode trunk" for line in lines):
            fail(f"{header}: trunk のポートモードを一意に確認できません。", "DESIRED_INCOMPLETE")
        allowed = [line.removeprefix("switchport trunk allowed vlan ") for line in trunk
                   if line.startswith("switchport trunk allowed vlan ")]
        native = [line.removeprefix("switchport trunk native vlan ") for line in trunk
                  if line.startswith("switchport trunk native vlan ")]
        if (not re.fullmatch(r"interface (?:ethernet\d+(?:/\d+){1,2}|port-channel\d+)", header)
                or trunk.count("switchport mode trunk") != 1 or len(allowed) > 1
                or len(native) > 1 or len(trunk) != 1 + len(allowed) + len(native)
                or (native and not re.fullmatch(r"[0-9]+", native[0]))):
            fail(f"{header}: VLAN {vlan} を除外できる明示 trunk 設定が必要です。", "DESIRED_INCOMPLETE")
        try:
            permitted = None if not allowed or allowed == ["all"] else vlan_set(allowed[0])
            untagged = vlan_set(native[0] if native else "1")
        except ValueError:
            fail(f"{header}: trunk の許可 VLAN・native VLAN を数値で特定できません。", "DESIRED_INCOMPLETE")
        if (permitted is not None and vlan in permitted) or vlan in untagged:
            fail(f"{header}: trunk が削除対象 VLAN {vlan} を参照しています。", "DESIRED_CONFLICT")
        policies[header] = permitted, untagged
    for member, parent in members.items():
        if parent not in interfaces or policies.get(member) != policies.get(parent):
            fail(f"{member}: {parent} と trunk の許可 VLAN・native VLAN を照合できません。", "DESIRED_INCOMPLETE")

    network_channels = {members.get(port, port): role for port, role in network_ports.items()}
    for port in sorted(server_ports):
        parent = members.get(port, port)
        if parent in network_channels:
            fail(f"{port}: 公開したサーバー向け用途と {parent} の {network_channels[parent]} が競合しています。", "DESIRED_INCOMPLETE")
    wildcard = []
    for header, (permitted, _) in policies.items():
        if permitted is not None:
            continue
        parent = members.get(header, header)
        role = network_channels.get(parent)
        if (role == "vPC peer-link" and header == parent and parent == "interface " + (peer_link or "")
                and parent not in members.values()):
            continue
        if role:
            fail(f"{parent}: {role} が VLAN {vlan} を通す全許可 trunk です。"
                 "ネットワーク機器間の転送への影響を確認できないため、撤去を保留します。", "DESIRED_INCOMPLETE")
        if parent not in server_ports:
            fail(f"{parent}: VLAN {vlan} を通す全許可 trunk の用途を公開台帳・Config で確認してください。", "DESIRED_INCOMPLETE")
        wildcard.append(header.removeprefix("interface "))
    return sorted(wildcard)


def _delete_l2(before, body, parsed, observed, server_trunks, peer_link=None):
    vlan, vni = before["vlan"], before["vni"]
    # Whole-section deletion must not remove fields that were never adopted.
    if differences(observed, {k: v for k, v in before.items() if k != "clear"}):
        fail(
            "削除対象に管理外 field が残っています。取込・所有範囲を確認してください。",
            "DESIRED_CONFLICT",
        )
    blocks = _command_sections(body)
    wildcard = _check_vlan_trunks(blocks, vlan, server_trunks, peer_link)
    sections = {s[0].strip(): s for s in blocks}
    if [name for name in sections if name.startswith("interface nve")] != [
        "interface nve1"
    ]:
        fail("NVE interface を一意に確認できません。", "DESIRED_INCOMPLETE")
    for header, lines in sections.items():
        if header in {
            f"vlan {vlan}",
            f"interface Vlan{vlan}",
            "interface nve1",
            "evpn",
        }:
            continue
        for line in lines:
            if re.search(rf"\bVlan{vlan}\b", line, re.I) or re.search(
                rf"\bvlan\s+{vlan}\b", line, re.I
            ):
                fail(
                    "削除する VLAN を参照する管理外設定があります。", "DESIRED_CONFLICT"
                )
    vlan_section = sections.get(f"vlan {vlan}", [])
    if any(
        not re.fullmatch(r"(?:name .+|vn-segment \d+)", line.strip())
        for line in vlan_section[1:]
    ):
        fail("VLAN に未対応の設定があります。", "DESIRED_INCOMPLETE")
    evpn = parsed.get("evpn_l2vnis", {}).get(str(vni))
    if evpn is None or set(evpn.get("commands", [])) != {
        "rd auto",
        "route-target import auto",
        "route-target export auto",
    }:
        fail("EVPN の自動 RD／RT と所有範囲を確認できません。", "DESIRED_INCOMPLETE")
    nve = parsed["nve"]["l2vnis"].get(str(vni))
    if nve is None or nve:
        fail("NVE member の共有設定・所有範囲を確認できません。", "DESIRED_INCOMPLETE")
    forward = ["interface nve1", f"  no member vni {vni}", "evpn", f"  no vni {vni} l2"]
    if f"interface Vlan{vlan}" in sections:
        forward.append(f"no interface Vlan{vlan}")
    forward.append(f"no vlan {vlan}")
    rollback = [
        *vlan_section,
        *sections.get(f"interface Vlan{vlan}", []),
        "interface nve1",
        f"  member vni {vni}",
        "evpn",
        f"  vni {vni} l2",
        "    rd auto",
        "    route-target import auto",
        "    route-target export auto",
    ]
    return forward, rollback, wildcard


def _indented_block(lines, header):
    """Extract one complete nested stanza, preserving its original commands."""
    found = [i for i, line in enumerate(lines) if line.strip() == header]
    if len(found) != 1:
        fail("削除対象の Config section を一意に確認できません。", "DESIRED_INCOMPLETE")
    start = found[0]
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
        end += 1
    return lines[start:end]


def _delete_l3(before, body, parsed, observed, server_trunks, creation_svi=None, peer_link=None):
    """Delete a wholly managed idle VRF, never cascade into its consumers."""
    vrf, vni = before["vrf"], before["vni"]
    if (differences(observed, {k: v for k, v in before.items() if k != "clear"})
            and (creation_svi or {}).get("generated_vrf_sha256") != canonical_sha256(observed)):
        fail(
            "VRF に管理外 field があります。明示取込してください。", "DESIRED_CONFLICT"
        )
    if len(parsed["bgp_processes"]) != 1:
        fail("BGP process を一意に確認できません。", "DESIRED_INCOMPLETE")
    process = next(iter(parsed["bgp_processes"]))
    blocks = _command_sections(body)
    vlan = before.get("vlan")
    wildcard = _check_vlan_trunks(blocks, vlan, server_trunks, peer_link) if vlan else []
    sections = {s[0].strip(): s for s in blocks}
    if [name for name in sections if name.startswith("interface nve")] != [
        "interface nve1"
    ]:
        fail("NVE interface を一意に確認できません。", "DESIRED_INCOMPLETE")
    vrf_lines = sections.get(f"vrf context {vrf}", [])
    for line in vrf_lines[1:]:
        if not re.fullmatch(
            r"(?:vni \d+(?: l3)?|rd \S+|address-family ipv[46] unicast|route-target (?:both|import|export) \S+(?: evpn)?)",
            line.strip(),
        ):
            fail("VRF に未管理の経路・policy・設定があります。", "DESIRED_INCOMPLETE")
    bgp_lines = sections.get(f"router bgp {process}", [])
    bgp_vrf = _indented_block(bgp_lines, f"vrf {vrf}")
    for line in bgp_vrf[1:]:
        if not re.fullmatch(
            r"(?:address-family ipv[46] unicast|advertise l2vpn evpn|maximum-paths ibgp \d+|redistribute (?:direct|static) route-map \S+)",
            line.strip(),
        ):
            fail("BGP VRF に未管理の隣接・経路・設定があります。", "DESIRED_INCOMPLETE")
    owned = {f"vrf context {vrf}", "interface nve1", f"router bgp {process}"}
    if vlan:
        owned.update({f"vlan {vlan}", f"interface Vlan{vlan}"})
        if any(
            not re.fullmatch(r"vn-segment \d+", line.strip())
            for line in sections.get(f"vlan {vlan}", [])[1:]
        ):
            fail("L3VNI VLAN に未管理 field があります。", "DESIRED_INCOMPLETE")
        from .desired_transit_origin import REDIRECT_DEFAULTS
        svi_lines = sections.get(f"interface Vlan{vlan}", [])[1:]
        for command in svi_lines:
            line = command.strip()
            if line in REDIRECT_DEFAULTS:
                if not creation_svi or creation_svi["svi_sha256"] != canonical_sha256(svi_lines):
                    fail("L3VNI SVI に未管理 field があります。redirects 設定には同じ SVI の新規作成と構成照合の証跡が必要です。", "DESIRED_INCOMPLETE")
                continue
            if not re.fullmatch(
                r"(?:vrf member \S+|ip forward|ipv6 forward|mtu \d+|no shutdown|shutdown)",
                line.strip(),
            ):
                fail("L3VNI SVI に未管理 field があります。", "DESIRED_INCOMPLETE")
    retained_maps = {
        ("vrf context " + owner, "import map " + name)
        for owner, _, name in (creation_svi or {}).get("retained_import_maps", {}).get("bindings", [])
    }
    for header, lines in sections.items():
        if header in owned:
            continue
        for line in lines:
            if (
                re.search(rf"\bvrf (?:member |context )?{re.escape(vrf)}(?:\s|$)", line)
                or (re.search(r"\b(?:import|export) map\b", line) and (header, line.strip()) not in retained_maps)
                or vlan
                and re.search(rf"\bVlan{vlan}\b|\bvlan\s+{vlan}\b", line, re.I)
            ):
                fail(
                    "VRF／L3VNI に利用中 SVI・経路・policy の参照があります。連鎖削除しません。",
                    "DESIRED_CONFLICT",
                )
    rest_bgp = [line for line in bgp_lines if line not in bgp_vrf]
    if any(re.search(rf"\bvrf {re.escape(vrf)}(?:\s|$)", line) for line in rest_bgp):
        fail("別 BGP stanza に VRF 参照があります。", "DESIRED_CONFLICT")
    exports = set()
    for af in observed.get("address_families", {}).values():
        for direction in ("export", "export_evpn"):
            targets = af.get("route_targets", {}).get(direction, [])
            targets = [targets] if isinstance(targets, str) else targets
            if "auto" in targets:
                if not process.isdecimal() or int(process) > 65535:
                    fail("auto RT の依存を一意に解決できません。", "DESIRED_INCOMPLETE")
                exports.add(f"{process}:{vni}")
            exports.update(target for target in targets if target != "auto")
    for other, info in parsed["vrfs"].items():
        if other == vrf:
            continue
        for af in info["address_families"].values():
            for command in af["commands"]:
                match = re.fullmatch(
                    r"route-target (?:import|both) (\S+)(?: evpn)?", command
                )
                if match and match[1] in exports:
                    fail(
                        "削除対象 VRF の RT を別 VRF が import しています。",
                        "DESIRED_CONFLICT",
                    )
    member = _indented_block(
        sections["interface nve1"], f"member vni {vni} associate-vrf"
    )
    if len(member) != 1:
        fail("NVE L3VNI member に未管理設定があります。", "DESIRED_INCOMPLETE")
    forward = [
        "interface nve1",
        f"  no member vni {vni} associate-vrf",
        f"router bgp {process}",
        f"  no vrf {vrf}",
    ]
    if vlan:
        forward.extend([f"no interface Vlan{vlan}", f"no vlan {vlan}"])
    forward.append(f"no vrf context {vrf}")
    rollback = [*vrf_lines]
    if vlan:
        rollback.extend([*sections[f"vlan {vlan}"], *sections[f"interface Vlan{vlan}"]])
    rollback.extend([f"router bgp {process}", *bgp_vrf, "interface nve1", *member])
    return forward, rollback, wildcard


def _new_document(changes, host):
    spec = dict(device_groups={}, l2vnis=[], l3vnis=[])
    for change in changes:
        old, new = change["before"], change["after"]
        if not new or host not in new["targets"]["devices"]:
            continue
        if old and host in old["targets"]["devices"]:
            continue
        row = deepcopy(effective(new, host))
        omit_rendered_defaults(row)
        if (
            row.get("clear")
            or row.get("svi", {}).get("description")
            or "rd" in row
            or any("route_targets" in v for v in row.get("address_families", {}).values())
        ):
            fail(
                "この新規項目は既存 renderer の拡張が必要です。", "DESIRED_UNSUPPORTED"
            )
        if "vlan" in row:
            row["default_vlan"] = row.pop("vlan")
        row["targets"] = {"devices": {host: {}}}
        spec[change["kind"]].append(row)
    return dict(
        api_version="alred/v1",
        kind="OverlayChangeSet",
        metadata=dict(change_id="desired-review", source="declared"),
        spec=spec,
    )


def _body_commands(text):
    return [
        line
        for line in text.splitlines()
        if line
        and not line.startswith("!")
        and line not in {"configure terminal", "end"}
    ]


def render_review(current, candidate, bodies, *, snapshot=None, server_trunks=None, creation_svis=None, peer_links=None):
    """A non-executable review, with fixed hashes and fail-closed dependencies."""
    validate(current, export=True)
    validate(candidate["document"], export=True)
    _safe(current)
    _safe(candidate["document"])
    if current["metadata"] != candidate["document"]["metadata"]:
        fail("候補の基準 revision が変わりました。", "DESIRED_STALE")
    facts = {h: config_resources(b, "nxos") for h, b in bodies.items()}
    _pair_changes(candidate["changes"], facts)
    projections = {h: config_projection(b) for h, b in bodies.items()}
    parsed = {h: parse_overlay_running_config(b) for h, b in bodies.items()}
    output = {}
    warnings = []
    used_svis = []
    used_links = []
    rendered_new = set()
    from .route_leak_render import new_relations, edit_and_remove_relations
    leak_hosts = {h for c in candidate["changes"] if c["kind"] == "route_leaks" for side in ("before", "after") for h in (c[side] or {}).get("targets", {}).get("devices", {})}
    for host in sorted(leak_hosts):
        if host not in bodies:
            fail(f"ルートリーク対象 {host} の固定 Config がありません。", "DESIRED_INCOMPLETE")
        rows = lambda doc: [effective(r, host) for r in doc["spec"]["route_leaks"] if host in r["targets"]["devices"]]
        old_rows, new_rows = rows(current), rows(candidate["document"])
        old_keys = {identity("route_leaks", r) for r in old_rows}
        retained = [r for r in new_rows if identity("route_leaks", r) in old_keys]
        added = [r for r in new_rows if identity("route_leaks", r) not in old_keys]
        fwd, rev, notes = edit_and_remove_relations(old_rows, retained, bodies[host])
        warnings.extend(dict(hostname=host, **n) for n in notes)
        if added:
            add_fwd, add_rev, notes = new_relations(added, bodies[host], hostname=host)
            fwd.extend(add_fwd)
            rev[0:0] = add_rev
            warnings.extend(dict(hostname=host, **n) for n in notes)
        output[host] = dict(forward=fwd, rollback=rev)
    for change in candidate["changes"]:
        kind, old, new = change["kind"], change["before"], change["after"]
        if kind == "route_leaks":
            continue
        key = identity(kind, new or old)
        if kind == "l3vnis" and old and new and (
            set(new["targets"]["devices"]) - set(old["targets"]["devices"])
        ):
            for source in old["targets"]["devices"]:
                if source not in projections:
                    fail("追加配置の参照元 Config がありません。", "DESIRED_INCOMPLETE")
                if any(i["kind"] == kind and i["key"] == key
                       for i in projections[source].get("preserved_dependencies", [])):
                    fail("既存 VRF のポリシー・隣接設定は管理外です。依存設定を含む配置計画が必要です。", "DESIRED_UNSUPPORTED")
        for host in sorted(
            set((old or {}).get("targets", {}).get("devices", {}))
            | set((new or {}).get("targets", {}).get("devices", {}))
        ):
            before = (
                effective(old, host)
                if old and host in old["targets"]["devices"]
                else None
            )
            after = (
                effective(new, host)
                if new and host in new["targets"]["devices"]
                else None
            )
            if before == after:
                continue
            if host not in bodies:
                fail("変更対象の Config がありません。", "DESIRED_INCOMPLETE")
            if any(
                i.get("kind") == kind and i.get("key") == key
                for i in projections[host]["issues"]
            ):
                fail("変更対象に未対応構文があります。", "DESIRED_INCOMPLETE")
            observed = next(
                (
                    r
                    for r in projections[host]["resources"][kind]
                    if identity(kind, r) == key
                ),
                None,
            )
            if before and (observed is None or differences(before, observed)):
                fail(
                    f"{host}: 管理基準と観測値に差分があります。再照合してください。",
                    "DESIRED_CONFLICT",
                )
            if not before:
                if observed is not None:
                    fail(
                        "追加先に同じ資源があります。明示取込してください。",
                        "DESIRED_CONFLICT",
                    )
                if snapshot is None:
                    fail(
                        "新規配置の Config 生成には固定 Snapshot と機種・OS 情報が必要です。",
                        "DESIRED_INCOMPLETE",
                    )
                if host in rendered_new:
                    continue
                fixed = deepcopy(snapshot)
                fixed["change_id"] = "desired-review"
                if (
                    fixed.get("hosts", {})
                    .get(host, {})
                    .get("profiles", {})
                    .get("nxos-overlay", {})
                    .get("config")
                    != parsed[host]
                ):
                    fail(
                        "Config と固定 Snapshot の内容が一致しません。", "DESIRED_STALE"
                    )
                # Resolve the host's new VRF and its L2 segments together. The
                # shared renderer owns dependency order and rollback order.
                try:
                    rendered = render_changeset(
                        _new_document(candidate["changes"], host), fixed
                    )[host]
                except (OverlayRenderError, DocumentValidationError) as exc:
                    fail(str(exc), "DESIRED_INCOMPLETE")
                rendered_new.add(host)
                forward = _body_commands(rendered.forward_config)
                rollback = _body_commands(rendered.rollback_config)
            elif after is None:
                if kind == "l3vnis":
                    for leak in current["spec"]["route_leaks"]:
                        if before["vrf"] in {
                            leak["vrf"]["name"],
                            leak["peer_vrf"]["name"],
                        }:
                            fail(
                                "管理中のルートリークが VRF を参照しています。",
                                "DESIRED_CONFLICT",
                            )
                ports = (server_trunks or {}).get(host, ())
                peer = (peer_links or {}).get((old["id"], host))
                peer_link = peer["port"] if peer else None
                if kind == "l3vnis":
                    proof = (creation_svis or {}).get((old["id"], host))
                    forward, rollback, wildcard = _delete_l3(before, bodies[host], parsed[host], observed, ports, proof, peer_link)
                    if proof:
                        used_svis.append(proof)
                else:
                    forward, rollback, wildcard = _delete_l2(before, bodies[host], parsed[host], observed, ports, peer_link)
                if peer:
                    used_links.append(peer)
                    status = ("作業 Before の両端の稼働を確認しました。" if "removal_before" in peer["observations"]
                              else "実行計画では新しい作業 Before で両端の稼働確認が必要です。")
                    warnings.append(dict(hostname=host, code="VERIFIED_VPC_PEER_LINK",
                        message=f"VLAN {before['vlan']} を両 Leaf から撤去します。仮想 vPC peer-link {peer_link} の設定は保持します。{status}"))
                if wildcard:
                    warnings.append(dict(hostname=host, code="SERVER_TRUNK_ALL_VLANS",
                        message=f"VLAN {before['vlan']} の撤去で当該 VLAN の転送を終了します。全 VLAN 許可のサーバー向け trunk: {', '.join(wildcard)}。"))
            elif kind == "l2vnis":
                forward, rollback = _edit_l2(before, after, observed)
            else:
                forward, rollback = _edit_l3(before, after, observed, parsed[host])
            result = output.setdefault(host, dict(forward=[], rollback=[]))
            result["forward"].extend(forward)
            result["rollback"][0:0] = rollback
    for host, result in output.items():
        for direction in ("forward", "rollback"):
            result[direction + "_config"] = _commands(result.pop(direction))
            result[direction + "_sha256"] = hashlib.sha256(
                result[direction + "_config"].encode()
            ).hexdigest()
    return dict(
        kind="OverlayDesiredConfigReview",
        executable=False,
        renderer_version=VERSION,
        candidate_hash=candidate["candidate_hash"],
        base_revision=current["metadata"]["revision"],
        before_hashes={
            h: hashlib.sha256(b.encode()).hexdigest() for h, b in bodies.items()
        },
        devices=output,
        warnings=warnings,
        **({"virtual_peer_links": used_links} if used_links else {}),
        **({"creation_svis": used_svis} if used_svis else {}),
    )


def review(service, ident):
    candidate = service.candidate(ident)
    current = service.export()
    observation = observe(service.project.root, service.fabric)
    if candidate["inventory"] != observation["inventory"] or candidate["devices"] != {
        host: row["device_id"] for host, row in observation["hosts"].items()
    }:
        fail(
            "公開台帳・機器 ID が変更されました。候補を作り直してください。",
            "DESIRED_STALE",
        )
    bodies = _lookup(service.project.root, observation)
    needs_snapshot = {
        h
        for c in candidate["changes"]
        if c["after"] and c["kind"] != "route_leaks"
        for h in c["after"]["targets"]["devices"]
        if not c["before"] or h not in c["before"]["targets"]["devices"]
    }
    snapshot, provenance = None, {}
    if needs_snapshot:
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from .saved_overlay_snapshot import latest
        from .collection_catalog import CatalogError

        catalog = ProjectCollections(service.project.root)
        with TemporaryDirectory(prefix="alred-desired-snapshot-") as folder:
            try:
                snapshot, provenance = latest(
                    catalog,
                    [catalog.rows[h] for h in sorted(needs_snapshot)],
                    Path(folder),
                    expected_configs={
                        h: observation["hosts"][h]["source"]["record_id"]
                        for h in needs_snapshot
                    },
                    failure=lambda message: fail(message, "DESIRED_INCOMPLETE"),
                )
            except CatalogError as exc:
                fail(str(exc), "DESIRED_INCOMPLETE")
    from .desired_transit_origin import review as review_creation_svis
    from .desired_peer_removal import review as review_peer_links
    result = render_review(current, candidate, bodies, snapshot=snapshot,
                           peer_links=review_peer_links(service, candidate, bodies),
                           creation_svis=review_creation_svis(service, candidate, bodies),
                           server_trunks={h: r["server_trunks"] for h, r in observation["hosts"].items() if r.get("server_trunks")})
    if any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        from .desired_leak_evidence import review as evidence_review
        result["route_leak_health"] = evidence_review(service.project.root, candidate, observation)
        from .desired_auxiliary import analyze, registry, supplement
        auxiliary_report = analyze(current, candidate, bodies, candidate["devices"], registry(service))
        auxiliary_report["sources"] = {
            host: row["source"] for host, row in observation["hosts"].items()
        }
        supplement(result, auxiliary_report)
        from .route_leak_transition import contract

        result["configuration_contract"] = contract(candidate, bodies, result["devices"])
    result["provenance"] = provenance
    result["source_hash"] = observation["source_hash"]
    result["hash"] = canonical_sha256(result)
    return result
