"""Network kinds accepted in offline compositions. Never authorizes device access."""

import re
from .lab_images import image
from .project import fail, load_text
from .lab_sizing import integer

NX = "cisco_n9kv"
EOS = "arista_ceos"
KINDS = {NX: dict(os="nxos", managed=True), EOS: dict(os="eos", managed=False)}
RESOURCES = ("cpu", "memory_mib", "disk_gib")


def validate(condition, message):
    if not condition:
        fail(message, "PROJECT_LAB_COMPOSITION")


def spec_kind(node):
    kind = node.get("kind", NX)
    validate(
        isinstance(kind, str) and kind in KINDS,
        "対応機種は N9Kv と外部模擬用 cEOS です。",
    )
    if not KINDS[kind]["managed"]:
        validate(
            node.get("management") == "simulation"
            and "fabric" not in node
            and "preset" not in node,
            "cEOS は模擬専用です。操作用 Fabric と N9Kv のプリセットは指定できません。",
        )
        if "image" in node:
            ref = image(node["image"])
            repo = ref.split("@")[0].split("/")[-1].split(":")[0]
            validate(
                "ceos" in repo and not ref.endswith(":latest"),
                "cEOS 用の固定 Image を指定してください。",
            )
        if "os_version" in node:
            version = node["os_version"]
            validate(
                isinstance(version, str)
                and re.fullmatch(r"4\.[0-9]{1,3}\.[0-9]{1,3}[FM]", version),
                "EOS の版は 4.x.yF または 4.x.yM を指定してください。",
            )
            if node.get("image") and "@" not in node["image"]:
                validate(
                    node["image"].rsplit(":", 1)[-1] == version,
                    "cEOS の Image タグと OS 版が異なります。",
                )
        if "disk_gib" in node:
            integer(node["disk_gib"], 1)
    else:
        validate(
            not {"image", "disk_gib", "os_version"}.intersection(node),
            "N9Kv の Image は Lab profile で指定してください。",
        )
    return kind


def eos_port(raw):
    match = (
        re.fullmatch(r"(?:Ethernet|eth|et)([1-9][0-9]?)", raw, re.I)
        if isinstance(raw, str)
        else None
    )
    validate(
        match and int(match[1]) <= 64,
        "cEOS は eth1～eth64 を使用します。eth0 は管理専用です。",
    )
    return "eth" + match[1]


def attributes(node):
    validate(spec_kind(node) == EOS, "外部模擬の種別が異なります。")
    values = {**node.get("allocation", {}), "disk_gib": node.get("disk_gib")}
    validate(
        node.get("image") and node.get("os_version"),
        "cEOS の Image と OS 版が必要です。",
    )
    validate(
        all(values.get(k) for k in RESOURCES),
        "cEOS の CPU・メモリ・ディスクは未算定です。個別に指定してください。",
    )
    return dict(
        image=node["image"],
        labels={"alred." + k: str(integer(values[k], 1)) for k in RESOURCES},
    )


def eos_cost(node):
    labels = node.get("labels")
    validate(
        isinstance(labels, dict) and set(labels) == {"alred." + k for k in RESOURCES},
        "cEOS の見積もりを確認してください。",
    )
    result = {}
    for k in RESOURCES:
        value = labels["alred." + k]
        validate(
            isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value),
            "cEOS の見積もり値が不正です。",
        )
        result[k] = integer(int(value), 1)
    return result


def add_estimate(need, layout):
    for node in layout["nodes"].values():
        if node.get("kind") == EOS:
            values = eos_cost(node)
            for k, v in values.items():
                need["docker_gib" if k == "disk_gib" else k] += v
    return need


def verify_network(root, data, layout):
    """Match both sets against the fixed intent, never infer kind from an image."""
    nodes = layout["nodes"]
    if "composition.json" not in data["source"]["files"]:
        validate(
            all(nodes.get(h, {}).get("kind") == NX for h in data["hosts"]),
            "旧台帳は N9Kv に限定します。",
        )
        return
    from .lab_composition import parse
    from .project import encoded

    doc = load_text((root / "inputs/composition.json").read_text())
    spec = parse(encoded(doc["document"]))["spec"]
    additions = {n["hostname"]: n for n in spec.get("nodes", [])}
    from .lab_delivery import fixed_policy, verify
    verify(layout, fixed_policy(root, data["source"]))
    expected = set(spec["selected"]) | additions.keys()
    sim = {h for h, n in additions.items() if n.get("management") == "simulation"}
    result = load_text((root / "generated/composition-result.json").read_text())
    validate(
        set(data["hosts"]) == expected
        and sim == set(result["simulation"])
        and expected - sim == set(result["managed"])
        and expected - sim,
        "全ノードと管理対象の照合に失敗しました。",
    )
    validate(
        {name for name, n in nodes.items() if n.get("kind") in KINDS} == expected,
        "生成機器の過不足があります。",
    )
    for name, attrs in data["hosts"].items():
        n = additions.get(name, {})
        kind = spec_kind(n)
        node = nodes[name]
        validate(
            node.get("kind") == kind
            and node.get("mgmt-ipv4") == attrs["ansible_host"],
            "固定機器の種類・管理 IP・設定ファイルが一致しません。",
        )
        if kind == EOS:
            from .lab_composition_render import _config

            config = (root / "generated/startup-config" / f"{name}_run.txt").read_text()
            from .lab_composition_config import append, eos_delta

            validate(
                config == append(_config(n, None, None), eos_delta(spec, name)),
                "cEOS の startup Config が固定入力と一致しません。",
            )
            validate(
                node
                == {
                    "kind": EOS,
                    "group": n.get("role", "other"),
                    "mgmt-ipv4": attrs["ansible_host"],
                    "startup-config": f"startup-config/{name}_run.txt",
                    **attributes(n),
                }
                and attrs.get("device_type") == "eos"
                and EOS not in layout.get("kinds", {})
                and not layout.get("groups")
                and not layout.get("defaults"),
                "cEOS の属性・Image・継承元を確認してください。",
            )
