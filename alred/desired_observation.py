"""Saved NX-OS Config projection for desired-state review; never connects."""

from copy import deepcopy
from datetime import datetime, timezone
import ipaddress
import re

from .allocation_observation import config_resources, MAX_CONFIG, MAX_TOTAL
from .collection_catalog import CatalogError
from .config_body import ConfigBodyError, extract_nxos_config
from .desired_state import KINDS, effective, fail, identity, compact_placements
from .health.overlay import parse_overlay_running_config, OVERLAY_PARSER_VERSION
from .project_collections import ProjectCollections
from .schema import canonical_sha256
from .transform import split_config_sections

VERSION = "desired-observation-7:" + OVERLAY_PARSER_VERSION


def config_projection(text, *, include_vrf_names=False):
    """Project explicit, supported fields, and retain incomplete section evidence."""
    resources = config_resources(text, "nxos")
    parsed = parse_overlay_running_config(text)
    rows = {name: [] for name in KINDS}
    evidence, issues, preserved = {}, [], []
    sections = {s[0].strip(): s for s in split_config_sections(text) if s}
    line_numbers = {
        line.strip(): i
        for i, line in reversed(list(enumerate(text.splitlines(), 1)))
        if line and not line[0].isspace()
    }
    l3s = {r.get("l3vni") for r in parsed["vrfs"].values()}
    seen_vnis = set()
    for vlan, values in parsed["vlans"].items():
        vni = values.get("vni")
        if vni is None or vni in l3s:
            continue
        if vni in seen_vnis:
            raise ValueError(
                "同じ L2VNI に複数 VLAN があり、配置を一意に解決できません。"
            )
        seen_vnis.add(vni)
        row = dict(vni=vni, vlan=int(vlan))
        if str(vni) not in parsed["nve"]["l2vnis"] or str(vni) not in parsed.get(
            "evpn_l2vnis", {}
        ):
            issues.append(
                dict(
                    kind="l2vnis",
                    key=vni,
                    section=f"vlan {vlan}",
                    message="VLAN の対応はありますが NVE member／EVPN VNI の片方が未設定です。構成を確認してください。",
                )
            )
        if "name" in values:
            row["vlan_name"] = values["name"]
        svi = parsed["svis"].get(vlan)
        if svi:
            row["vrf"] = svi.get("vrf", "default")
            l3vni = parsed["vrfs"].get(row["vrf"], {}).get("l3vni")
            if l3vni is not None:
                row["l3vni"] = l3vni
            fields = {}
            for name in ("ipv4_addresses", "ipv6_addresses"):
                if svi[name]:
                    fields[name] = sorted(str(ipaddress.ip_interface(v)) for v in svi[name])
            for name in ("mtu", "ipv6_link_local"):
                if name in svi:
                    fields[name] = svi[name]
            if svi["ipv6_nd_suppress_ra"]:
                fields["ipv6_nd_suppress_ra"] = True
            if svi.get("anycast_gateway"):
                fields["gateway_mode"] = "anycast"
            section = sections.get(f"interface Vlan{vlan}", [])
            for line in section[1:]:
                stripped = line.strip()
                if not stripped:
                    continue  # Section separators are not SVI commands.
                if stripped.startswith("description "):
                    fields["description"] = stripped[12:]
                if not re.fullmatch(
                    r"(?:description .+|vrf member \S+|mtu \d+|ip address \S+|ipv6 address \S+|ipv6 link-local \S+|ipv6 nd suppress-ra|fabric forwarding mode anycast-gateway|no ip redirects|no ipv6 redirects|no shutdown|shutdown)",
                    stripped,
                ):
                    issues.append(
                        dict(
                            kind="l2vnis",
                            key=vni,
                            section=f"interface Vlan{vlan}",
                            message="SVI に未対応の設定があります。取込・編集前に確認してください。",
                        )
                    )
            row["svi"] = fields
        rows["l2vnis"].append(row)
        evidence[f"l2vnis:{vni}"] = [
            dict(section=f"vlan {vlan}", line=line_numbers.get(f"vlan {vlan}")),
            dict(
                section=f"interface Vlan{vlan}",
                line=line_numbers.get(f"interface Vlan{vlan}"),
            ),
        ]
        if "l3vni" in row:
            header = f"vrf context {row['vrf']}"
            evidence[f"l2vnis:{vni}"].append(
                dict(section=header, line=line_numbers.get(header))
            )
    for name, values in parsed["vrfs"].items():
        if not values.get("l3vni"):
            continue
        if any(process.get("vrfs", {}).get(name, {}).get("neighbors")
               for process in parsed.get("bgp_neighbor_config", {}).get("processes", {}).values()):
            preserved.append(dict(kind="l3vnis", key=name, section=f"router bgp / vrf {name}",
                                  message="BGP neighbor は既存設定として保持します。今回の管理対象外です。"))
        vni = values["l3vni"]
        row = dict(vni=vni, vrf=name)
        if str(vni) not in parsed["nve"]["l3vnis"]:
            issues.append(
                dict(
                    kind="l3vnis",
                    key=name,
                    section=f"vrf context {name}",
                    message="L3VNI の NVE associate-vrf を確認できません。",
                )
            )
        section = sections.get(f"vrf context {name}", [])
        row["mode"] = (
            "new_l3vni"
            if any(re.fullmatch(rf"vni {vni} l3", line.strip()) for line in section)
            else "traditional_vlan_svi"
        )
        if row["mode"] == "traditional_vlan_svi":
            vlans = [
                int(v) for v, data in parsed["vlans"].items() if data.get("vni") == vni
            ]
            if len(vlans) != 1:
                issues.append(
                    dict(
                        kind="l3vnis",
                        key=name,
                        section=f"vrf context {name}",
                        message="traditional L3VNI の VLAN／SVI が一意でありません。",
                    )
                )
            else:
                row["vlan"] = vlans[0]
                svi = parsed["svis"].get(str(vlans[0]), {})
                if svi.get("vrf") != name or not svi.get("ip_forward"):
                    issues.append(
                        dict(
                            kind="l3vnis",
                            key=name,
                            section=f"interface Vlan{vlans[0]}",
                            message="L3VNI の SVI 所属・ip forward を確認できません。",
                        )
                    )
                if "mtu" in svi:
                    row["svi"] = {"mtu": svi["mtu"]}
        if "rd" in values:
            row["rd"] = values["rd"]
        afs = {}
        for af, data in values["address_families"].items():
            policy = {}
            for command in data["commands"]:
                if re.fullmatch(r"(?:import|export) map [A-Za-z0-9_.:-]+", command):
                    preserved.append(dict(kind="l3vnis", key=name,
                        section=f"vrf context {name} / {af}",
                        message=f"{af}: {command} は既存ポリシーとして保持します。ルートリークは今回の管理対象外です。"))
                    continue
                match = re.fullmatch(
                    r"route-target (import|export|both) (\S+)( evpn)?", command
                )
                if not match:
                    issues.append(
                        dict(
                            kind="l3vnis",
                            key=name,
                            section=f"vrf context {name}",
                            message=f"{af} の VRF AF に未対応の設定があります。根拠の Config を確認してください。",
                        )
                    )
                    continue
                direction, target, evpn = match.groups()
                for direction in (
                    ("import", "export") if direction == "both" else (direction,)
                ):
                    key = direction + ("_evpn" if evpn else "")
                    policy.setdefault(key, set()).add(target)
            policy = {
                key: "auto" if targets == {"auto"} else sorted(targets)
                for key, targets in policy.items()
            }
            afs.setdefault(af, {})["route_targets"] = policy
        for process in parsed["bgp_processes"].values():
            for af, data in (
                process["vrfs"].get(name, {}).get("address_families", {}).items()
            ):
                target = afs.setdefault(af, {})
                for command in data["commands"]:
                    if command == "advertise l2vpn evpn":
                        target["advertise_l2vpn_evpn"] = True
                    elif match := re.fullmatch(r"maximum-paths ibgp (\d+)", command):
                        target["maximum_paths_ibgp"] = int(match[1])
                    elif match := re.fullmatch(
                        r"redistribute (direct|static) route-map (\S+)", command
                    ):
                        target["redistribute_" + match[1]] = dict(
                            enabled=True, route_map=match[2]
                        )
                    else:
                        issues.append(
                            dict(
                                kind="l3vnis",
                                key=name,
                                section=f"router bgp / vrf {name}",
                                message=f"{af} の BGP VRF に未対応の設定があります。根拠の Config を確認してください。",
                            )
                        )
        if afs:
            row["address_families"] = afs
        rows["l3vnis"].append(row)
        evidence[f"l3vnis:{name}"] = [
            dict(
                section=f"vrf context {name}",
                line=line_numbers.get(f"vrf context {name}"),
            )
        ]
    from .route_leak_config import project as project_leaks
    try:
        rows["route_leaks"], leak_notes = project_leaks(text)
    except ValueError:
        leak_notes = [dict(kind="route_leaks", key="unparsed", message="ルートリークの policy graph に未対応・不完全な構文があります。既存設定を保持します。")]

    for row in rows["route_leaks"]:
        key = identity("route_leaks", row)
        direction = row["policy"]["type"]
        evidence[f"route_leaks:{key}"] = [dict(section="vrf context " + row["vrf"]["name"] + " / " + row["policy"][direction + "_route_map"])]
    return dict(
        resources=rows,
        evidence=evidence,
        issues=issues,
        preserved_dependencies=preserved,
        route_leak_notes=leak_notes,
        occupied_vnis=resources["vnis"],
        **({"occupied_vrfs": sorted(resources["vrfs"])} if include_vrf_names else {}),
        vpc=dict(domain=resources["vpc_domain"], keepalive=resources["vpc_keepalive"]),
        route_leaks_complete=not leak_notes,
        parser_version=VERSION,
    )


def observe(project_root, fabric, *, include_vrf_names=False):
    service = ProjectCollections(project_root)
    hosts = {
        host: row
        for host, row in service.rows.items()
        if fabric in row.get("fabric_ids", [])
    }
    if not hosts:
        fail("対象 Fabric の公開台帳がありません。", "DESIRED_INCOMPLETE")
    result = dict(
        inventory=service.state["current"],
        fabric=fabric,
        hosts={},
        parser_version=VERSION,
    )
    remaining = MAX_TOTAL
    for host, row in sorted(hosts.items()):
        entry = dict(
            device_id=service.device(host),
            status="UNKNOWN",
            resources={k: [] for k in KINDS},
            evidence={},
            issues=[],
        )
        if row.get("server_trunks"):
            entry["server_trunks"] = row["server_trunks"]
        result["hosts"][host] = entry
        try:
            if row["device_type"] not in {"nxos", "cisco_nxos"}:
                raise ValueError("希望状態の取込は NX-OS のみ対応しています。")
            record = service.latest(host)
            if record is None:
                raise ValueError(
                    "成功した Config がありません。機器から収集・登録してください。"
                )
            entry["source"] = dict(
                record_id=record["id"],
                sha256=record["object"]["sha256"],
                collected_at=record["collected_at"],
            )
            if record["object"]["size"] > min(MAX_CONFIG, remaining):
                raise ValueError("Config の解析上限を超えています。")
            remaining -= record["object"]["size"]
            stamp = datetime.fromisoformat(
                record["collected_at"].replace("Z", "+00:00")
            )
            if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
                raise ValueError("Config の取得日時を確認してください。")
            body = extract_nxos_config(
                service.catalog.content(record["id"]), hostname=host
            ).body.decode("utf-8")
            if not re.search(r"^hostname " + re.escape(host) + r"\s*$", body, re.M):
                raise ValueError("Config の hostname と公開台帳が一致しません。")
            entry.update(config_projection(body, include_vrf_names=include_vrf_names), status="OBSERVED")
        except (CatalogError, ConfigBodyError, ValueError, UnicodeError) as exc:
            entry["issues"] = [dict(message=str(exc))]
    from .resource_allocation import ResourceAllocation
    from .desired_consistency import observation_warnings

    result["vlan_pools"] = ResourceAllocation(project_root).read_vlan_pools(fabric)
    result["consistency_warnings"] = observation_warnings(result)
    result["source_hash"] = canonical_sha256(result)
    return result


def differences(wanted, actual, prefix=""):
    """Compare managed fields only. Unmanaged fields are never a deletion request."""
    output = []
    for field, value in wanted.items():
        if field in {"id", "device_id"}:
            continue
        path = f"{prefix}.{field}" if prefix else field
        if field == "clear":
            for cleared in value:
                present = actual
                for part in cleared.split("."):
                    present = present.get(part) if isinstance(present, dict) else None
                if present is not None:
                    output.append(dict(field=cleared, desired=None, observed=present))
        elif isinstance(value, dict) and isinstance(actual.get(field), dict):
            output.extend(differences(value, actual[field], path))
        elif field == "prefixes" and isinstance(value, list) and isinstance(actual.get(field), list):
            # allowed/required is a health expectation, not an NX-OS line.
            conditions = lambda rows: sorted(
                [dict((k, v) for k, v in r.items() if k != "expectation") for r in rows],
                key=lambda r: str(sorted(r.items())),
            )
            if conditions(value) != conditions(actual[field]):
                output.append(dict(field=path, desired=value, observed=actual[field]))
        elif field == "ipv6_nd_suppress_ra" and value is False and field not in actual:
            # No suppression command is the observed disabled state. Do not
            # invent an explicit field when importing the saved Config.
            continue
        elif value != actual.get(field):
            output.append(dict(field=path, desired=value, observed=actual.get(field)))
    return output


def compare(desired, observed, applied=None):
    rows = []
    managed = {k: {} for k in KINDS}
    indexed = {
        host: {
            kind: {identity(kind, row): row for row in value["resources"][kind]}
            for kind in KINDS
        }
        for host, value in observed["hosts"].items()
    }
    incomplete = {
        host: {(i.get("kind"), i.get("key")) for i in value.get("issues", [])}
        for host, value in observed["hosts"].items()
    }
    for kind in KINDS:
        for resource in desired["spec"][kind]:
            key = identity(kind, resource)
            managed[kind][key] = resource
            placements = []
            for host in resource["targets"]["devices"]:
                evidence = observed["hosts"].get(host, {})
                actual = indexed.get(host, {}).get(kind, {}).get(key)
                unknown = (
                    evidence.get("status") != "OBSERVED"
                    or (kind, key) in incomplete.get(host, set())
                    or kind == "route_leaks" and actual is None and not evidence.get("route_leaks_complete", False)
                )
                expected = effective(resource, host)
                diff = differences(expected, actual or {})
                baseline = (applied or {}).get(resource["id"], {}).get(host)
                status = (
                    "UNKNOWN"
                    if unknown
                    else "MATCH"
                    if actual is not None and not diff
                    else "PENDING"
                    if baseline is None or not differences(baseline, actual or {})
                    else "DRIFT"
                    if not differences(expected, baseline)
                    else "DIVERGED"
                )
                placements.append(
                    dict(
                        hostname=host,
                        status=status,
                        desired=expected,
                        observed=actual,
                        applied=baseline,
                        differences=diff,
                        source=evidence.get("source"),
                        evidence=evidence.get("evidence", {}).get(f"{kind}:{key}", []),
                    )
                )
            rows.append(
                dict(
                    kind=kind,
                    key=key,
                    id=resource["id"],
                    resource=deepcopy(resource),
                    placements=placements,
                    status="MATCH"
                    if all(p["status"] == "MATCH" for p in placements)
                    else "UNKNOWN"
                    if any(p["status"] == "UNKNOWN" for p in placements)
                    else "DIFFERENT",
                )
            )
    external = {}
    for host, data in observed["hosts"].items():
        for kind in KINDS:
            for value in data["resources"][kind]:
                key = identity(kind, value)
                resource = managed[kind].get(key)
                if resource and host in resource["targets"]["devices"]:
                    continue
                marker = kind, str(key)
                row = external.setdefault(
                    marker,
                    dict(
                        kind=kind,
                        key=key,
                        id=None,
                        resource={},
                        placements=[],
                        status="EXTERNAL",
                    ),
                )
                unknown = (kind, key) in incomplete.get(host, set())
                if unknown:
                    row["status"] = "UNKNOWN"
                row["placements"].append(
                    dict(
                        hostname=host,
                        status="UNKNOWN" if unknown else "EXTERNAL",
                        observed=value,
                        source=data.get("source"),
                        evidence=data.get("evidence", {}).get(f"{kind}:{key}", []),
                    )
                )
    return rows + list(external.values())


def adoption_patch(current, observed, selection):
    """Build a candidate from observed unmanaged resources, never caller values."""
    if not isinstance(selection, list) or not selection or len(selection) > 10000:
        fail("取込対象の資源を選択してください。")
    spec = {k: [] for k in KINDS}
    seen = set()
    for selected in selection:
        if (
            not isinstance(selected, dict)
            or set(selected) != {"kind", "key"}
            or selected["kind"] not in KINDS
        ):
            fail("L2VNI／L3VNI の取込対象を指定してください。")
        kind, key = selected["kind"], selected["key"]
        if kind == "route_leaks":
            if not isinstance(key, (tuple, list)) or len(key) != 4 or not all(isinstance(v, str) for v in key):
                fail("ルートリークの VRF／対向 VRF／AF／方向を確認してください。")
            key = tuple(key)
        if (
            not isinstance(key, (str, int, tuple))
            or isinstance(key, bool)
            or (kind, key) in seen
        ):
            fail("取込対象の重複・形式を確認してください。")
        seen.add((kind, key))
        label = f"{kind}: {key}"
        shared = {"vni"} if kind == "l2vnis" else {"vni", "mode", "vrf"}
        if kind == "route_leaks":
            shared = {"vrf", "peer_vrf", "address_family", "source_rts", "prefixes", "policy"}
        if any(identity(kind, r) == key for r in current["spec"][kind]):
            fail(f"{label}：既に管理している資源は明示取込できません。", "DESIRED_CONFLICT")
        row, devices = None, {}
        for host, data in observed["hosts"].items():
            if data["status"] != "OBSERVED":
                fail(
                    "Fabric の観測が未完了です。Config を収集してから取込してください。",
                    "DESIRED_INCOMPLETE",
                )
            actual = next(
                (r for r in data["resources"][kind] if identity(kind, r) == key), None
            )
            if actual is None:
                continue
            if any(
                i.get("kind") == kind and i.get("key") == key for i in data["issues"]
            ):
                fail(
                    f"{label} / {host}：取込対象に未対応・未確認の設定があります。根拠を確認してください。",
                    "DESIRED_INCOMPLETE",
                )
            if row is None:
                row = {
                    k: deepcopy(v)
                    for k, v in actual.items()
                    if k in shared
                }
            if any(row.get(k) != actual.get(k) for k in shared):
                fail(
                    f"{label} / {host}：機器間で VNI／mode／VRF が異なり、一意に取込できません。",
                    "DESIRED_CONFLICT",
                )
            devices[host] = {k: deepcopy(v) for k, v in actual.items() if k not in row}
            devices[host]["device_id"] = data["device_id"]
        if row is None:
            fail("指定した資源を観測できません。", "DESIRED_INCOMPLETE")
        # Preserve the established representation for homogeneous placements,
        # including candidates created before mixed SVI adoption was supported.
        if kind == "l2vnis" and all("l3vni" in d for d in devices.values()):
            references = {d["l3vni"] for d in devices.values()}
            if len(references) == 1:
                row["l3vni"] = references.pop()
                for device in devices.values():
                    device.pop("l3vni")
        row.update(
            action="adopt",
            evidence_ref=observed["source_hash"].removeprefix("sha256:"),
            targets={"devices": devices},
        )
        spec[kind].append(compact_placements(row, kind=kind))
    return dict(
        api_version="alred/v1",
        kind="OverlayDesiredStatePatch",
        metadata=dict(
            project=current["metadata"]["project"],
            fabric=current["metadata"]["fabric"],
            base_revision=current["metadata"]["revision"],
        ),
        spec=spec,
    )
