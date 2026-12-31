"""Read-only projections for one fixed lab plan. No collector or executor."""

import csv
import difflib
import ipaddress
import re

from .collection_export import sanitize_log
from .lab_ports import parse, PARSER_VERSION
from .lab_project_diff import _config_bytes, MAX_CONFIG_VIEW, read_generation
from .lab_project_inventory import verify_fixed_plan
from .portable_evidence import resolve_imported_digital_twin
from .project import fail, encoded, digest
from .transform import split_config_sections


def _ranges(values):
    if values is None:
        return None
    groups = []
    for v in sorted(values):
        if groups and groups[-1][1] + 1 == v:
            groups[-1][1] = v
        else:
            groups.append([v, v])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in groups) or "none"


def physical_ports(text, observation):
    """Show explicit physical settings separately from inherited channel settings."""
    sections = {}
    for section in split_config_sections(text):
        if section and (m := re.fullmatch(r"interface\s+(Ethernet1/\d+)", section[0])):
            sections.setdefault(m[1], []).append([s.strip() for s in section[1:]])
    result = []
    for name, port in observation["ports"].items():
        if not re.fullmatch(r"Ethernet1/(?:[1-9]|[1-5]\d|6[0-4])", name):
            continue
        blocks = sections.get(name, [])
        lines = blocks[0] if len(blocks) == 1 else []
        settings = port["effective"] if port["status"] == "PARSED" else {}
        values = {}
        for key in ("speed", "mtu"):
            entries = [s for s in lines if re.match(rf"(?:no )?{key}\b", s)]
            value = None
            if len(entries) == 1:
                if match := re.fullmatch(rf"{key}\s+([1-9]\d{{0,8}})", entries[0]):
                    value = match[1]
                elif key == "speed" and entries[0] == "speed auto":
                    value = "auto"
            values[key] = value
        addresses = []
        for line in lines:
            match = re.fullmatch(
                r"(ip|ipv6) address ([^%\s]+/\d{1,3})(?: secondary)?", line
            )
            if match:
                try:
                    addr = ipaddress.ip_interface(match[2])
                except ValueError:
                    continue
                if addr.version == (4 if match[1] == "ip" else 6):
                    addresses.append(str(addr))
        result.append(
            dict(
                port=name,
                channel=settings.get("port_channel"),
                vpc=settings.get("vpc_id"),
                peer_link=bool(settings.get("vpc_peer_link")),
                mode=settings.get("mode")
                or ("L3" if settings.get("switchport") is False else None),
                lacp=settings.get("lacp_mode"),
                admin=port["observed_admin"] if settings else "unspecified",
                errors=port["errors"],
                allowed=_ranges(settings.get("allowed_vlans")),
                native=settings.get("native_vlan"),
                access=settings.get("access_vlan"),
                addresses=addresses,
                **values,
            )
        )
    return result


def _view(entry, ports_only=False):
    if entry["size"] > MAX_CONFIG_VIEW:
        fail("Config が表示上限の 2 MiB を超えています。", "PROJECT_LAB_GENERATION")
    text = sanitize_log(_config_bytes(entry), "lab-review").decode()
    observation = parse(text)
    return dict(
        text=None if ports_only else text,
        sha256=None if ports_only else digest(text),
        ports=physical_ports(text, observation),
        status=observation["status"],
    )


def comparison(project, lab, hostname, *, ports_only=False):
    generation = lab["generation_id"]
    data = read_generation(project, lab["lab_id"], generation)
    source = data["source"]
    if (
        source.get("config_content") != "sanitized"
        or hostname not in data["configs"]
        or digest(encoded(data["state"])) != lab["generation_sha256"]
        or digest(encoded(source)) != lab["source_sha256"]
    ):
        fail(
            "秘密値を除去した資料から生成した対象 NW 機器を選択してください。",
            "PROJECT_LAB_SOURCE",
        )
    root = project.path(f"labs/{lab['lab_id']}/generations/{generation}")
    mapping = data["state"]["files"].get("node-map.csv")
    if not mapping:
        fail("管理 IP 対応表を確認できません。", "PROJECT_LAB_GENERATION")
    rows = csv.DictReader(
        _config_bytes(dict(mapping, path=root / "generated/node-map.csv"))
        .decode()
        .splitlines()
    )
    matches = [row for row in rows if row["target_hostname"] == hostname]
    before = None
    if matches:
        directory = root / "inputs/evidence" / source["package_id"]
        _, configs, _ = resolve_imported_digital_twin(directory)
        if len(matches) != 1 or matches[0]["source_hostname"] not in configs:
            fail("収集元の機器を特定できません。", "PROJECT_LAB_GENERATION")
        path = configs[matches[0]["source_hostname"]]
        before = _view(
            dict(
                source["files"][path.relative_to(root / "inputs").as_posix()], path=path
            ),
            ports_only,
        )
    after = _view(data["configs"][hostname], ports_only)
    diff = None
    if not ports_only:
        old = before["text"] if before else ""
        diff = "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                after["text"].splitlines(),
                fromfile="source",
                tofile="startup",
                lineterm="",
            )
        )
    with project.locked(readonly=True) as db:
        verify_fixed_plan(project, db, lab)
    return dict(
        generation_id=generation,
        hostname=hostname,
        source=before,
        generated=after,
        diff=diff,
        parser_version=PARSER_VERSION,
        source_ip=matches[0]["source_mgmt_ip"] if matches and not ports_only else None,
        lab_ip=None if ports_only else data["hosts"][hostname]["ansible_host"],
    )


def _kind_previews(root, data, endpoints, rows):
    """Use verified startup references, never a client-supplied path or kubeconfig."""
    from .cli import _kind_member_role, render_kind_cluster_config
    from .constants import DEFAULT_KIND_CLUSTER_STARTUP_CONFIG_TEMPLATE

    roles = {}
    for row in rows:
        path = DEFAULT_KIND_CLUSTER_STARTUP_CONFIG_TEMPLATE.format(cluster=row["cluster"])
        roles.setdefault(path, []).append(_kind_member_role(row["hostname"]))
    files = {}
    remaining = MAX_CONFIG_VIEW
    for cluster, node in sorted(endpoints.items()):
        if node["kind"] != "k8s-kind":
            continue
        path = node.get("startup-config")
        entry = data["state"]["files"].get(path)
        if path not in roles or not entry or path in files or entry["size"] > remaining:
            fail("kind YAML の参照先と容量（合計 2 MiB 以下）を確認してください。", "PROJECT_LAB_GENERATION")
        remaining -= entry["size"]
        raw = _config_bytes(dict(entry, path=root / "generated" / path))
        expected = render_kind_cluster_config(roles[path], str(root / "generated/.alred/linux"))
        if raw != expected.encode():
            fail("kind YAML が生成時の標準設定と一致しません。", "PROJECT_LAB_GENERATION")
        text = render_kind_cluster_config(roles[path], "./.alred/linux")
        files[path] = dict(cluster=cluster, path=path, text=text, sha256=digest(text))
    if files.keys() != roles.keys():
        fail("kind YAML とクラスタの対応を確認してください。", "PROJECT_LAB_GENERATION")
    return files


def topology_view(project, lab, prior=None, *, include_kind=False):
    """Only the actual generated YAML from the plan and its authenticated base."""
    import shlex
    from .lab_composition_render import management
    from .lab_delivery import KIND, fingerprint, fixed_policy, verify
    from .lab_bundle_endpoints import verified_nodes, verified_script
    from .lab_project_bundle import validate_kinds
    from .project import ProjectError, load_text, yml

    def read(binding, source_label):
        lab_id, generation = binding["lab_id"], binding["generation_id"]
        data = read_generation(project, lab_id, generation)
        root = project.path(f"labs/{lab_id}/generations/{generation}")
        entry = data["state"]["files"]["topology.clab.yaml"]
        if entry["size"] > MAX_CONFIG_VIEW or data["source"]["config_content"] != "sanitized":
            fail("秘密値を除去した資料の 2 MiB 以下の生成 YAML を選んでください。", "PROJECT_LAB_GENERATION")
        text = _config_bytes(dict(entry, path=root / "generated/topology.clab.yaml")).decode()
        top = load_text(text)
        load_text(yml(top))
        layout = top["topology"]
        settings = fixed_policy(root, data["source"])
        verify(layout, settings)
        from .lab_startup import verify as verify_startup
        verify_startup(root, data["source"], layout)
        try:
            validate_kinds(layout["kinds"], generated=True)
            if set(top) - {"name","mgmt","topology"} or set(layout) - {"kinds","nodes","links"}:
                raise ValueError()
            endpoints, kind_rows = verified_nodes(project, lab_id, generation, data, top)
            for name, node in layout["nodes"].items():
                if name in endpoints:
                    # All fields, including env, binds and exec, matched the standard renderer.
                    continue
                if set(node.get("env", {})) - {"QEMU_MEMORY", "QEMU_SMP", "CLAB_MGMT_PASSTHROUGH"}:
                    raise ValueError()
        except (TypeError, AttributeError, KeyError, ValueError) as exc:
            # Keep the output closed even if the worker and WebUI loaded different renderers.
            if isinstance(exc, ProjectError) and exc.code == "PROJECT_LAB_BUNDLE_UNSUPPORTED":
                fail(
                    f"{source_label}の追加ノード（Linux・kind）を照合できないため、生成 YAML は表示対象外です。"
                    "Alred を更新した場合は、処理の終了後に WebUI を再起動して同じ計画を開いてください。"
                    "解消しない場合は追加構成と生成ファイルを確認してください。",
                    "PROJECT_LAB_GENERATION",
                )
            fail(f"{source_label}の生成 YAML に表示対象外の属性があります。", "PROJECT_LAB_GENERATION")
        with project.locked(readonly=True) as db:
            verify_fixed_plan(project, db, binding)
        configs = _kind_previews(root, data, endpoints, kind_rows) if include_kind else {}
        return text, top, data, root, settings, bool(endpoints), configs

    def difference(path, before, after):
        if before is None:
            return None
        return "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
            fromfile="previous/" + path, tofile="current/" + path, lineterm=""))

    text, top, data, root, settings, attached, configs = read(lab, "今回の計画")
    old, previous = None, {}
    if prior:
        old, _, old_data, old_root, _, old_attached, previous = read(prior, "前回の比較元")
    script = verified_script(root, data) if attached else None
    script_diff = None
    if script and prior and old_attached:
        before = verified_script(old_root, old_data)
        script_diff = difference("init-bond-singlevlan-route.sh", before["text"], script["text"])
    changes = difference("topology.clab.yaml", old, text)
    for path, preview in configs.items():
        preview["diff"] = difference(path, previous.get(path, {}).get("text"), preview["text"])
    managed, _ = management(root, data)
    hashes = {name:data["configs"][name]["sha256"] for name in sorted(managed)
              if top["topology"]["nodes"][name]["kind"] == KIND}
    change = bool(settings and settings["change_login"])
    signature = fingerprint(top, data["state"]["files"]["hosts.lab.yaml"]["sha256"], hashes, change, dict(project_id=data["source"]["project_id"], lab_id=lab["lab_id"], generation_id=lab["generation_id"]))
    command = ""
    if hashes and all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}", n) for n in hashes):
        command = shlex.join(["alred", "clab-apply-config", "--topology", "topology.clab.yaml",
            "--hosts", "hosts.lab.yaml", "--input-dir", "startup-config", "--file-suffix", "_run.txt",
            "--target-hosts", ",".join(hashes), "--target-hosts-match", "exact", "--workers", "1",
            "--fail-fast", "--generated-lab-sha256", signature] + (["--change-lab-login"] if change else []))
    return dict(generation_id=lab["generation_id"], previous=prior["generation_id"] if prior else None,
                text=text, sha256=digest(text), diff=changes, cli=command,
                kind_configs=list(configs.values()),
                init_script=script, script_diff=script_diff,
                delivery=settings or dict(mode="startup",include_admin=False,change_login=False))
