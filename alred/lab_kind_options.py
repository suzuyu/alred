"""Non-secret cluster identifiers and server-scoped workload image access."""

import ipaddress
import re
from urllib.parse import urlsplit

from .lab_endpoint_csv import name, invalid

KEY = re.compile(r"[a-z][a-z0-9-]{0,62}")
HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)


def options(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"names", "access"}
        or not isinstance(value["names"], dict)
    ):
        invalid("kind の命名・取得環境を確認してください。")
    for cluster, row in value["names"].items():
        name(cluster)
        if (
            not isinstance(row, dict)
            or row.get("mode") not in ("plain", "project", "lab", "custom")
            or set(row)
            != ({"mode", "custom"} if row.get("mode") == "custom" else {"mode"})
        ):
            invalid("kind の命名方式を確認してください。")
        if "custom" in row:
            name(row["custom"])
    access = value["access"]
    if not isinstance(access, str) or not KEY.fullmatch(access):
        invalid("Image 取得環境の ID を確認してください。")
    return value


def plan(value, project, lab, rows):
    choices = options(value)["names"]
    if not choices or set(choices) != {r["cluster"] for r in rows}:
        invalid("kind のクラスタごとに命名方式を選択してください。")
    result = {}
    for key, v in choices.items():
        mode = v["mode"]
        prefix = {"project": f"{project}-", "lab": f"{project}-{lab}-"}.get(mode, "")
        actual = prefix + v.get("custom", key)
        if len(actual) > 49 or not re.fullmatch(
            r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", actual
        ):
            invalid(
                "kind の実行名は小文字英字から始まる 49 文字以内の英数字とハイフンです。任意名も選べます。"
            )
        result[key] = actual
    return dict(names=result, access=value["access"])


def rename(layout, rows, fixed):
    if not fixed:
        return {}
    if (
        not isinstance(fixed, dict)
        or set(fixed) != {"names", "access"}
        or not isinstance(fixed["names"], dict)
        or not isinstance(fixed["access"], str)
        or not KEY.fullmatch(fixed["access"])
    ):
        invalid("kind の固定済み命名方式と取得設定を確認してください。")
    names = fixed["names"]
    if any(len(name(n)) > 49 for n in names.values()) or set(names) != {
        r["cluster"] for r in rows
    }:
        invalid("kind の実行名と追加構成を再確認してください。")
    mapping = dict(names)
    for row in rows:
        key = row["cluster"]
        role = "-" + row["hostname"]
        mapping[key + role] = name(name(names[key]) + role)
    nodes = layout["nodes"]
    if not mapping.keys() <= nodes.keys() or len(
        {mapping.get(k, k) for k in nodes}
    ) != len(nodes):
        invalid(
            "kind 実行名が他のノードと重複しています。Lab ID を追加するか任意名を指定してください。"
        )
    for key, actual in names.items():
        nodes[key]["kubeconfig"] = f"k8s_kind/{key}/kubeconfig-{actual}"
    layout["nodes"] = {mapping.get(k, k): v for k, v in nodes.items()}
    for link in layout["links"]:
        for i, endpoint in enumerate(link["endpoints"]):
            node, sep, port = endpoint.partition(":")
            link["endpoints"][i] = mapping.get(node, node) + sep + port
    return mapping


def validate_profiles(items):
    from .clab_servers import ServerError

    def check(condition):
        if not condition:
            raise ServerError(
                "kind の取得環境、許可 Project、Proxy、Registry を確認してください。資格情報や URL のパスは入力できません。"
            )

    def host(value):
        check(
            isinstance(value, str) and len(value) <= 253 and bool(HOST.fullmatch(value))
        )

    def address(value):
        check(
            isinstance(value, str)
            and bool(re.fullmatch(r"[a-z0-9.-]+(:[1-9][0-9]{0,4})?", value))
        )
        domain, sep, port = value.partition(":")
        host(domain)
        check(not sep or int(port) <= 65535)

    check(isinstance(items, list) and len(items) <= 16)
    seen = set()
    for p in items:
        check(
            isinstance(p, dict)
            and set(p) - {"approved_image"}
            == {
                "id",
                "mode",
                "proxy",
                "exclude",
                "registry",
                "mirrors",
                "pull_secret",
                "ca",
                "projects",
            }
        )
        if p.get("approved_image", "") != "":
            from .lab_images import image
            from .project import ProjectError

            pin = p["approved_image"]
            try:
                check(isinstance(pin, str) and "@sha256:" in pin and image(pin) == pin)
            except ProjectError:
                check(False)
        key = p["id"]
        check(
            isinstance(key, str)
            and KEY.fullmatch(key)
            and key not in seen | {"inherit", "offline"}
        )
        seen.add(key)
        check(p["mode"] in ("direct", "proxy", "offline"))
        if p["mode"] == "proxy":
            check(
                isinstance(p["proxy"], str)
                and re.fullmatch(r"https?://[a-z0-9.:-]+", p["proxy"])
            )
            address(urlsplit(p["proxy"]).netloc)
        else:
            check(p["proxy"] == "" and p["exclude"] == [])
        check(isinstance(p["exclude"], list) and len(p["exclude"]) <= 64)
        for item in p["exclude"]:
            check(isinstance(item, str))
            try:
                ipaddress.ip_network(item)
            except ValueError:
                host(item.removeprefix("."))
        check(
            isinstance(p["projects"], list)
            and 0 < len(p["projects"]) <= 1000
            and (
                p["projects"] == ["*"]
                or all(
                    isinstance(k, str)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", k)
                    for k in p["projects"]
                )
            )
        )
        check(len(set(p["projects"])) == len(p["projects"]))
        check(isinstance(p["mirrors"], dict) and len(p["mirrors"]) <= 16)
        for src, dest in p["mirrors"].items():
            address(src)
            address(dest)
            check(src != dest)
        if p["registry"] != "":
            address(p["registry"])
        check(not p["pull_secret"] or bool(p["registry"]))
        for field in ("pull_secret", "ca"):
            check(
                p[field] == "" or isinstance(p[field], str) and KEY.fullmatch(p[field])
            )
    return items


def permitted(profile, project):
    return project in profile["projects"] or "*" in profile["projects"]


def resolve(server, project, choice):
    profiles = server.get("kind_profiles", [])
    if choice == "offline":
        return dict(
            id="offline",
            mode="offline",
            mirrors={},
            registry="",
            proxy="",
            exclude=[],
            ca="",
            pull_secret="",
        )
    if not profiles and choice == "inherit":
        return None
    for i, p in enumerate(profiles):
        if (p["id"] == choice or i == 0 and choice == "inherit") and permitted(
            p, project
        ):
            return p
    invalid(
        "実行サーバーの Image 取得環境が未登録か、この Project に許可されていません。"
    )


def proxy_vars(profile, topology):
    if profile["mode"] != "proxy":
        return {}
    from .lab_endpoint_routes import KIND_NETWORKS

    excluded = [
        *(str(cidr) for _, cidr in KIND_NETWORKS),
        "localhost",
        "127.0.0.1",
        "::1",
        ".svc",
        ".cluster.local",
        *profile["exclude"],
    ]
    subnet = topology.get("mgmt", {}).get("ipv4-subnet")
    if subnet:
        excluded.append(str(ipaddress.IPv4Network(subnet)))
    for hostname, node in topology["topology"]["nodes"].items():
        if node.get("kind") == "ext-container":
            excluded.append(hostname)
        for key in ("IP_CIDR", "IPV6_CIDR"):
            item = node.get("env", {}).get(key)
            if item:
                excluded.append(str(ipaddress.ip_interface(item).network))
            for cmd in node.get("exec", []):
                for cidr in re.findall(r"export " + key + r'="([^"]+)"', cmd):
                    excluded.append(str(ipaddress.ip_interface(cidr).network))
    if len(",".join(sorted(set(excluded)))) > 16384:
        invalid("Proxy の除外リストが長すぎます。対象を確認してください。")
    return dict(
        HTTP_PROXY=profile["proxy"],
        HTTPS_PROXY=profile["proxy"],
        NO_PROXY=",".join(sorted(set(excluded))),
    )


def mount_mirrors(profile, config, files, directory):
    if profile["id"] == "offline":
        return
    validate_profiles([profile])
    for i, (origin, target) in enumerate(sorted(profile["mirrors"].items())):
        path = f".alred/registry-{i}.toml"
        files[path] = f'server = "https://{target}"\n'.encode()
        for node in config["nodes"]:
            node["extraMounts"].append(
                dict(
                    hostPath=f"{directory}/{path}",
                    containerPath=f"/etc/containerd/certs.d/{origin}/hosts.toml",
                    readOnly=True,
                )
            )
