"""Apply a verified lab-only graph to an unpublished generation."""

from copy import deepcopy
import ipaddress
import json
import re

from . import lab_sizing
from .lab_composition_platforms import EOS, attributes
from .lab_composition import parse, require, unique, identifier
from .lab_composition_links import resolve
from .lab_groups import lab_role_rules
from .parsing import write_links_csv
from .project import (
    encoded,
    yml,
    load_text,
    normalize_definitions,
    classify,
    parse_inventory,
)
from .topology import detect_node_by_rules


def _definitions(spec, imported, inputs):
    roles = load_text((imported / "policy/roles.resolved.yaml").read_text())
    source_rules = roles.get("role_detection", {})
    original = lab_role_rules(roles)
    rules = dict(original)
    roles["role_detection"] = rules
    for item in spec.get("roles", []):
        name = item["id"]
        require(name not in source_rules and name not in rules, f"Role {name} は定義済みです。")
        rule = {k: v for k, v in item.items() if k not in ("id", "label", "functions")}
        require(
            any(rule.get(k) for k in ("startswith", "endswith", "contains")),
            f"Role {name} の判定条件を入力してください。",
        )
        rule.setdefault("priority", 99)
        if item.get("functions"):
            roles["schema_version"] = 2
            rule["functions"] = {
                k: dict(expectation=v) for k, v in item["functions"].items()
            }
        rules[name] = rule
    for host in spec["selected"]:
        require(
            detect_node_by_rules(host, original, "other")
            == detect_node_by_rules(host, rules, "other"),
            f"{host} の既存 Role が変わります。命名規則を確認してください。",
        )
    sites = (imported / "policy/sites.resolved.yaml").read_text()
    return normalize_definitions(
        dict(
            roles=yml(roles), sites=sites, fabrics=(inputs / "fabrics.yaml").read_text()
        ),
        None,
    )


def _classify(spec, hosts, definitions):
    role_rules = definitions["roles"]["role_detection"]
    profiles = {r["id"]: r for r in spec.get("profiles", [])}
    for profile in profiles.values():
        require(
            profile["role"] in role_rules, f"{profile['id']} の Role が未登録です。"
        )
    additions = {n["hostname"]: n for n in spec.get("nodes", [])}
    common = {name for r in role_rules.values() for name in r.get("functions", {})}
    standard = {"vtep", "vpc", "evpn-route-reflector", "underlay-route-reflector"}
    custom = {f["id"] for f in spec.get("functions", [])}
    require(not custom & standard, "標準 Function と同じ ID を登録できません。")
    expectations = {}
    for host in hosts:
        matches = [
            r
            for r, rule in role_rules.items()
            if detect_node_by_rules(host, {r: rule}, "")
        ]
        require(
            len(matches) <= 1,
            f"{host} の Role 判定が競合しています。候補は {'、'.join(matches[:8])} です。"
            "機器名と Role の判定条件を確認してください。",
        )
        item = additions.get(host)
        if not item:
            continue
        role = item.get("role")
        require(
            matches == [role] or (role == "other" and not matches),
            f"{host} の命名規則と Role が一致しません。",
        )
        if "profile" in item:
            ref = item["profile"]
            profile = profiles.get(ref["id"])
            require(
                profile
                and profile["revision"] == ref["revision"]
                and profile["role"] == role,
                f"{host} のプロファイルの版と Role を確認してください。",
            )
        functions = {
            k: v["expectation"]
            for k, v in role_rules.get(role, {}).get("functions", {}).items()
        }
        for values in (
            profiles.get(item.get("profile", {}).get("id"), {}).get("functions", {}),
            item.get("functions", {}),
        ):
            for feature, expected in values.items():
                require(
                    feature in standard | common | custom,
                    f"{host} の Function {feature} が未登録です。",
                )
                require(
                    functions.get(feature, "optional") in ("optional", expected),
                    f"{host} の {feature} は必須・禁止と競合します。",
                )
                functions[feature] = expected
        expectations[host] = functions
        if "site" in item:
            hosts[host]["site"] = item["site"]
        if item.get("management") == "simulation":
            require(
                "fabric" not in item, "模擬機器には操作用 Fabric を割り当てません。"
            )
            continue
        fabric = definitions["fabrics"]["fabric_instances"].get(item.get("fabric"))
        require(fabric, f"{host} の管理用 Fabric を指定してください。")
        if "members" in fabric and host not in fabric["members"]:
            fabric["members"].append(host)
    managed = {
        name: attrs
        for name, attrs in hosts.items()
        if additions.get(name, {}).get("management") != "simulation"
    }
    rows, _ = classify(managed, definitions)
    for row in rows:
        item = additions.get(row["hostname"])
        require(
            len(row["fabric_ids"]) == 1
            and (not item or row["fabric_ids"] == [item["fabric"]]),
            f"{row['hostname']} の所属を一意に決められません。",
        )
    return sorted(managed), expectations


def _config(node, address, subnet):
    host = node["hostname"]
    extra = node.get("config", "").strip()
    manual = node.get("config_mode") == "manual"
    require(manual == bool(extra), f"{host} の手動設定の有無を確認してください。")
    if manual:
        # Management and identity are always generated from verified Lab inputs.
        require(
            not any(c in extra for c in (";", "\x00", "\x1b"))
            and not re.search(
                r"(?im)^\s*(?:no\s+|default\s+)?(?:hostname\b|interface\s+(?:mgmt|management)|username\b|boot\b|vrf\s+context\s+management\b|[!#]\/|bash\b|run\b|source\b|copy\b|install\b|reload\b|event\s+manager\b|scheduler\b|python\b)",
                extra,
            ),
            f"{host} の管理設定や識別情報は自動生成されます。",
        )
    if node.get("kind") == EOS:
        require(
            not re.search(
                r"(?im)^\s*(?:(?:no|default)\s+)?(?:int\S*\s+(?:ma|mg|eth0)|daemon|management|aaa\b|enable\b|alias\b|vrf instance|ip route vrf)",
                extra,
            ),
            "cEOS の管理用設定を指定できません。",
        )
        from .lab_composition_platforms import eos_port

        for line in extra.splitlines():
            match = re.match(r"(?i)^\s*(?:(?:no|default)\s+)?int\S*\s+(.*)", line)
            if match:
                eos_port(match[1].strip())
        require(
            not re.search(
                r"(?im)^\s*(?:feature\s|vpc\s|vrf context|switchport trunk encapsulation|channel-group\s)",
                extra,
            ),
            "cEOS の模擬用設定は物理ポートの基本設定を指定してください。",
        )
        return f"hostname {host}\n!\n" + (extra + "\n" if manual else "")
    return (
        f"hostname {host}\nvrf context management\ninterface mgmt0\n"
        f"  vrf member management\n  ip address {address}/{subnet.prefixlen}\n  no shutdown\n!\n"
        + (extra + "\n" if manual else "")
    )


def render(project, root, source, topology, hosts, records):
    """Called under the generation writer lock before sealing files."""
    inputs = root / "inputs"
    output = root / "generated"
    plan = json.loads((inputs / "composition.json").read_text())
    doc = parse(encoded(plan["document"]))
    spec = doc["spec"]
    require(
        source["package_manifest_sha256"] == plan["binding"]["manifest_sha256"]
        and source["package_id"] == spec["base"]["material_id"]
        and set(hosts) == set(spec["selected"]),
        "固定資料と構成の選択が一致しません。",
    )
    imported = inputs / "evidence" / source["package_id"]
    definitions = _definitions(spec, imported, inputs)
    mappings = load_text((imported / "policy/mappings.resolved.yaml").read_text())
    layout = topology["topology"]
    subnet = ipaddress.ip_network(topology["mgmt"]["ipv4-subnet"])
    existing = set(
        parse_inventory(
            (imported / "inventory/hosts.resolved.yaml").read_text(), "hosts-yaml"
        )
    )
    nodes = sorted(spec.get("nodes", []), key=lambda n: n["id"])
    unique([*existing, *[n.get("hostname") for n in nodes]], "追加機器名")
    used = {attrs["ansible_host"] for attrs in hosts.values()}
    used.add(str(subnet.network_address + 1))
    mgmt = load_text((inputs / "lab-parameters.yaml").read_text())["spec"]["management"]
    fixed = mgmt.get("external", {}).get("assignments", {})
    if fixed:
        used = {attrs["ansible_host"] for attrs in hosts.values()}
    if mgmt.get("gateway"):
        used.add(str(mgmt["gateway"]))
    old = plan.get("previous_addresses", {})
    assigned = {}
    for n in nodes:
        if n["id"] in old:
            address = old[n["id"]]
            require(
                ipaddress.ip_address(address) in subnet
                and address not in used
                and address
                not in (str(subnet.network_address), str(subnet.broadcast_address)),
                "既存の管理 IP の割当に競合があります。",
            )
            used.add(address)
            assigned[n["id"]] = address
    free = (str(ip) for ip in subnet.hosts() if str(ip) not in used)
    configs = {
        name: (output / "startup-config" / (name + "_run.txt")).read_text()
        for name in hosts
    }

    def write(filename, text):
        project.write((output / filename).relative_to(project.root).as_posix(), text)

    for n in nodes:
        name = identifier(n["hostname"])
        if fixed:
            address = fixed.get(name)
            require(address and assigned.get(n["id"], address) == address, "追加機器の固定 IP が一致しません。")
        else:
            address = assigned.get(n["id"]) or next(free, None)
        require(address, "追加機器の管理 IP が不足しています。")
        assigned[n["id"]] = address
        hosts[name] = dict(
            ansible_host=address,
            device_type="nxos",
            os_type="nxos",
            ansible_network_os="cisco.nxos.nxos",
            ansible_connection="network_cli",
            netmiko_device_type="cisco_nxos",
        )
        if n.get("kind") == EOS:
            hosts[name] = dict(ansible_host=address, device_type="eos", os_type="eos")
        cfg = _config(n, address, subnet)
        if fixed and n.get("kind") != EOS:
            from .lab_management import nx_config
            cfg = nx_config(cfg, address, mgmt)
        configs[name] = cfg
        path = f"startup-config/{name}_run.txt"
        write(path, cfg)
        allocation = {
            **lab_sizing.PRESETS.get(n.get("preset"), {}),
            **n.get("allocation", {}),
        }
        layout["nodes"][name] = {
            "kind": "cisco_n9kv",
            "mgmt-ipv4": address,
            "startup-config": path,
            "group": n.get("role", "other"),
        }
        if n.get("kind") == EOS:
            layout["nodes"][name].update(kind=EOS, **attributes(n))
        elif allocation:
            layout["nodes"][name]["env"] = {
                lab_sizing.KEYS[k]: v for k, v in allocation.items()
            }
    managed, expectations = _classify(spec, hosts, definitions)
    links, summary = resolve(spec, records, configs, mappings)
    from .lab_composition_config import generate

    updated, settings = generate(
        spec, expectations, configs, hosts, links, summary, subnet, plan
    )
    for host, config in updated.items():
        write(f"startup-config/{host}_run.txt", config)
    summary.update(settings)
    for group in summary["bundles"]:
        previous_members = plan.get("previous_bundles", {}).get(group["id"])
        if previous_members is not None:
            group["added"] = len(set(group["members"]) - set(previous_members))
            group["removed"] = len(set(previous_members) - set(group["members"]))
    previous = {tuple(sorted(item["endpoints"])) for item in layout.get("links", [])}
    base = {
        tuple(
            sorted(
                (r["src_node"] + ":" + r["src_if"], r["dst_node"] + ":" + r["dst_if"])
            )
        )
        for r in records
        if r["src_node"] in spec["selected"] and r["dst_node"] in spec["selected"]
    }
    require(
        previous == base,
        "基準結線と生成図のポートが一致しません。変換規則を確認してください。",
    )
    layout["links"] = [
        dict(
            endpoints=[
                r["src_node"] + ":" + r["src_if"],
                r["dst_node"] + ":" + r["dst_if"],
            ]
        )
        for r in links
    ]
    write_links_csv(links, str(output / "links_confirmed.csv"))
    write("hosts.lab.yaml", yml(dict(all=dict(hosts=hosts))))
    write("topology.clab.yaml", yml(topology))
    write("composition-definitions.json", encoded(definitions))
    data = dict(
        schema_version=1,
        managed=managed,
        simulation=sorted(set(hosts) - set(managed)),
        addresses=assigned,
        platforms={name: n["kind"] for name, n in layout["nodes"].items()},
        expectations=expectations,
        **summary,
    )
    write("composition-result.json", encoded(data))
    return data


def management(root, generation):
    """Return the fixed management subset. No implicit coverage gaps."""
    if "composition.json" not in generation["source"]["files"]:
        return deepcopy(generation["hosts"]), None
    result = json.loads((root / "generated/composition-result.json").read_text())
    managed = set(result["managed"])
    simulation = set(result["simulation"])
    require(
        managed
        and not managed & simulation
        and managed | simulation == set(generation["hosts"]),
        "管理対象と模擬機器の照合に失敗しました。",
    )
    definitions = json.loads(
        (root / "generated/composition-definitions.json").read_text()
    )
    return {
        name: deepcopy(generation["hosts"][name]) for name in sorted(managed)
    }, definitions
