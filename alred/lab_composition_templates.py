"""Versioned declarative feature definitions. No user-supplied renderer code."""

import ipaddress
import re
from .lab_composition import require, identifier, CONFLICT
from .lab_composition_platforms import NX, EOS
from .project import fields

VERSIONS = {NX: "10.6(4)", EOS: "4.32.1F"}
# Renderer name, scope, typed variables and setting ownership are fixed together.
PARAMS = {
    "basic": {},
    "ospf": {"router_id": "ip"},
    "evpn": {"asn": "asn", "router_id": "ip"},
    "vtep": {"loopback": "ip"},
    "vpc": {"domain": "domain"},
    "ebgp": {"asn": "asn", "external_peer": "ip", "remote_as": "asn"},
    "rr-evpn": {"asn": "asn", "evpn_peer": "ip"},
    "rr-underlay": {"asn": "asn", "underlay_peer": "ip"},
    "trunk": {"vlan": "vlan"},
    "lacp": {"vlan": "vlan"},
    "p2p": {"subnet": "p2p"},
}
SCOPE = {"trunk": "links", "p2p": "links", "lacp": "bundles"}
FUNCTIONS = {
    "vtep": "vtep",
    "vpc": "vpc",
    "rr-evpn": "evpn-route-reflector",
    "rr-underlay": "underlay-route-reflector",
}
NEEDS = {"vtep": "evpn", "rr-evpn": "evpn"}
TYPES = {k: v for params in PARAMS.values() for k, v in params.items()}
LIMIT = {"vlan": 4094, "asn": 4294967295, "domain": 1000}


def ref(item):
    return f"{item['id']}@{item['revision']}"


def references(items, label):
    require(
        isinstance(items, list)
        and len(items) <= 128
        and all(
            isinstance(i, str)
            and re.fullmatch(r"[a-z][a-z0-9-]{0,62}@[1-9][0-9]{0,8}", i)
            for i in items
        )
        and len(items) == len(set(items)),
        f"{label} の参照は重複のない ID@版で指定してください。",
    )
    return items


def typed(value, kind, label):
    if kind in LIMIT:
        require(
            type(value) is int and 1 <= value <= LIMIT[kind],
            f"{label} は範囲内の整数が必要です。",
        )
    else:
        try:
            if not isinstance(value, str):
                raise ValueError
            if kind == "p2p":
                net = ipaddress.IPv4Network(value)
                if net.prefixlen != 31:
                    raise ValueError
            else:
                ipaddress.IPv4Address(value)
        except ValueError:
            require(
                False,
                f"{label} は IPv4 {'/31' if kind == 'p2p' else 'アドレス'} が必要です。",
            )
    return value


def expression(value, kind, label):
    if isinstance(value, dict):
        require(
            len(value) == 1 and set(value) <= {"ref", "pool"},
            f"{label} の外部参照や式は使用できません。",
        )
        identifier(next(iter(value.values())))
    elif kind:
        typed(value, kind, label)
    else:
        require(
            type(value) is int
            or isinstance(value, str)
            and re.fullmatch(r"[0-9./]{1,32}", value),
            f"{label} の入力形式を確認してください。",
        )


def options(item, valid=TYPES):
    name = item["id"]
    references(item.get("features", []), name)
    values = item.get("values", {})
    require(
        isinstance(values, dict) and values.keys() <= valid.keys(),
        f"{name} の変数名を確認してください。",
    )
    for k, v in values.items():
        expression(v, valid[k], f"{name} {k}")


def catalog(items, *, previous=None):
    require(
        isinstance(items, list) and len(items) <= 128,
        "機能テンプレートは 128 定義以内です。",
    )
    result = {}
    for row in items:
        fields(
            row,
            (
                "id",
                "revision",
                "renderer",
                "platform",
                "os_version",
                "requires",
                "excludes",
                "defaults",
                "order",
                "retired",
            ),
        )
        name = identifier(row.get("id"))
        require(
            type(row.get("revision")) is int
            and type(row.get("retired", False)) is bool
            and type(row.get("order", 0)) is int
            and 0 <= row.get("order", 0) <= 10000,
            f"{name} の版・廃止・順序を確認してください。",
        )
        token = ref(row)
        references([token], name)
        renderer = row.get("renderer")
        platform = row.get("platform")
        require(
            token not in result
            and platform in (NX, EOS)
            and row.get("os_version") == VERSIONS[platform]
            and isinstance(renderer, str)
            and renderer in PARAMS
            and (platform == NX or renderer == "trunk"),
            f"{token} が重複しているか、未対応の機種・OS 版・機能です。",
        )
        options(dict(id=token, values=row.get("defaults", {})), PARAMS[renderer])
        for field in ("requires", "excludes"):
            references(row.get(field, []), token)
        result[token] = row
    if previous is not None:
        for row in previous:
            token = ref(row)
            require(
                token in result
                and (row == result[token] or dict(row, retired=True) == result[token]),
                f"{token} は固定版です。新しい版で登録してください。",
                CONFLICT,
            )
    seen = set()

    def visit(token, path):
        require(
            token in result and token not in path,
            "依存の欠落または循環 " + " → ".join([*path, token]),
        )
        if token in seen:
            return
        row = result[token]
        for name in row.get("requires", []):
            visit(name, path + [token])
            require(
                name not in row.get("excludes", [])
                and result[name]["platform"] == row["platform"]
                and SCOPE.get(result[name]["renderer"]) == SCOPE.get(row["renderer"]),
                f"{token} と {name} の依存条件が矛盾します。",
            )
        for name in row.get("excludes", []):
            require(
                name in result and name != token,
                f"{token} の排他 {name} を確認してください。",
            )
        seen.add(token)

    for token in result:
        visit(token, [])
    return result


def validate(spec, previous=None):
    if not {"templates", "parameters", "reserved", "pools", "assignments"}.intersection(
        spec
    ) and not any(
        "features" in r or "values" in r or r.get("config_mode") == "templates"
        for s in ("profiles", "nodes", "links", "bundles")
        for r in spec.get(s, [])
    ):
        return
    definitions = catalog(spec.get("templates", []))
    if previous:
        for key in ("nodes", "profiles", "links", "bundles"):
            pinned = {
                row["id"]: row.get("features", []) for row in previous.get(key, [])
            }
            for item in spec.get(key, []):
                for token in item.get("features", []):
                    require(
                        token in pinned.get(item["id"], [])
                        or not definitions.get(token, {}).get("retired"),
                        f"{item['id']} では廃止した {token} を新たに選べません。",
                    )
        for old in previous.get("templates", []):
            token = ref(old)
            if token in definitions:
                require(
                    definitions[token] in (old, dict(old, retired=True)),
                    f"{token} の内容は固定されています。新しい版を作成してください。",
                    CONFLICT,
                )
    params = spec.get("parameters", {})
    pools = spec.get("pools", {})
    require(
        isinstance(params, dict) and isinstance(pools, dict),
        "変数・プールの形式が不正です。",
    )
    for name, value in params.items():
        identifier(name)
        expression(value, None, name)
        dereference(value, params, name)
    for name, values in [*pools.items(), ("reserved", spec.get("reserved", []))]:
        identifier(name)
        require(
            isinstance(values, list) and len(values) <= 10000,
            f"{name} はアドレス一覧で指定してください。",
        )
        for v in values:
            try:
                if not isinstance(v, str):
                    raise ValueError
                ipaddress.IPv4Network(v)
            except ValueError:
                require(False, f"{name} の IPv4 範囲を確認してください。")
    assigned = spec.get("assignments", {})
    require(isinstance(assigned, dict), "割当の形式が不正です。")
    for key, value in assigned.items():
        require(
            isinstance(key, str)
            and re.fullmatch(r"[A-Za-z0-9_.-]+/(?:router_id|loopback|subnet)", key),
            "割当の所有 ID を確認してください。",
        )
        typed(value, "p2p" if key.endswith("/subnet") else "ip", key)
    for s in ("profiles", "nodes", "links", "bundles"):
        for item in spec.get(s, []):
            options(item)
            for token in item.get("features", []):
                require(
                    token in definitions,
                    f"{item['id']} に必要な {token} がありません。",
                )


def dereference(value, params, label):
    seen = set()
    while isinstance(value, dict) and "ref" in value:
        key = value["ref"]
        require(
            key in params and key not in seen,
            f"{label} の参照 {key} が未定義または循環しています。",
        )
        seen.add(key)
        value = params[key]
    return value


def selections(spec, expectations):
    """Build a deterministic dependency order for every owner."""
    registry = catalog(spec.get("templates", []))
    profiles = {p["id"]: p for p in spec.get("profiles", [])}
    nodes = {n["id"]: n for n in spec.get("nodes", [])}
    output = {}
    for section in ("nodes", "links", "bundles"):
        for item in spec.get(section, []):
            name = item["id"]
            profile = profiles.get(item.get("profile", {}).get("id"), {})
            requested = item.get("features", profile.get("features", []))
            if section == "nodes" and item.get("config_mode") != "templates":
                require(
                    not item.get("features")
                    and not item.get("values")
                    and not item.get("pair"),
                    f"{name} は初期設定で機能テンプレートを選択してください。",
                )
                continue
            if not requested:
                require(
                    section != "nodes" and not item.get("values"),
                    f"{name} のテンプレートを選択してください。",
                )
                continue
            require(name not in output, f"{name} は設定の所有 ID が重複しています。")
            label = item.get("hostname", name)
            owners = (
                [item]
                if section == "nodes"
                else [nodes.get(item.get(s, {}).get("node"), {}) for s in ("a", "b")]
            )
            platforms = {n.get("kind", NX) for n in owners}
            remaining = set(requested)
            features = {}
            order = []
            defaults = {}
            types = {}
            while remaining:
                ready = []
                for token in sorted(remaining):
                    row = registry.get(token)
                    require(row, f"{label} に必要な {token} がありません。")
                    deps = set(row.get("requires", []))
                    implicit = NEEDS.get(row["renderer"])
                    if implicit:
                        deps.update(
                            t for t in requested if registry[t]["renderer"] == implicit
                        )
                    other = set(row.get("excludes", [])) & set(requested)
                    require(
                        not other, f"{label} {token} は {sorted(other)} と排他です。"
                    )
                    require(
                        deps <= set(requested),
                        f"{label} {token} には {sorted(deps - set(requested))} が必要です。",
                    )
                    if not deps & remaining:
                        ready.append((row.get("order", 0), token))
                require(ready, f"{label} の依存が循環しています。")
                token = min(ready)[1]
                remaining.remove(token)
                order.append(token)
                row = registry[token]
                kind, fn = row["platform"], row["renderer"]
                require(
                    kind in platforms
                    and SCOPE.get(fn, "nodes") == section
                    and all(
                        n.get("os_version", VERSIONS[NX]) == row["os_version"]
                        for n in owners
                        if n.get("kind", NX) == kind
                    ),
                    f"{label} {token} は対象機種・版・範囲が異なります。",
                )
                require(
                    (kind, fn) not in features,
                    f"{label} {token} の設定所有範囲が重複しています。",
                )
                features[kind, fn] = token
                types.update(PARAMS[fn])
                for k, v in row.get("defaults", {}).items():
                    require(
                        k not in defaults or defaults[k] == v,
                        f"{label} {token} の {k} が競合しています。",
                    )
                    defaults[k] = v
            used = {fn for _, fn in features}
            require(
                {p for p, _ in features} == platforms,
                f"{label} の両端の機種別テンプレートを指定してください。",
            )
            if section == "nodes":
                for fn, dep in NEEDS.items():
                    require(
                        fn not in used or dep in used,
                        f"{label} の {fn} には {dep} が必要です。",
                    )
                for fn, key in FUNCTIONS.items():
                    expected = expectations.get(label, {}).get(key, "optional")
                    require(
                        expected == "optional"
                        or (fn in used) == (expected == "required"),
                        f"{label} の {key} は Role・機器別の期待と競合します。",
                    )
            else:
                method = (
                    "lacp"
                    if section == "bundles"
                    else {"l2": "trunk", "l3": "p2p"}.get(item.get("mode"))
                )
                require(
                    used == {method}
                    and (section != "bundles" or item.get("mode", "lacp") == "lacp"),
                    f"{label} の結線方式と設定が一致しません。",
                )
            values = {
                **defaults,
                **{k: v for k, v in profile.get("values", {}).items() if k in types},
                **item.get("values", {}),
            }
            require(
                values.keys() == types.keys(),
                f"{label} の変数の不足・余分な項目 {sorted(values.keys() ^ types.keys())} を確認してください。",
            )
            output[name] = dict(
                section=section,
                templates=order,
                renderers=sorted(used),
                values=values,
                types=types,
                explicit=sorted(item.get("values", {})),
            )
    return output
