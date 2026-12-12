"""Route-leak desired input semantics; deliberately not an execution renderer."""

from copy import deepcopy
from ipaddress import ip_address, ip_network
from string import Formatter

from .desired_state import fail

IMPORT_NAMES = (
    "import_route_map",
    "own_rt_list",
    "source_rt_list",
    "import_prefix_list",
)
EXPORT_NAMES = ("export_route_map", "export_prefix_list")


def route_targets(values):
    result = []
    try:
        for raw in values:
            administrator, assigned = raw.split(":")
            number = int(assigned)
            if "." in administrator:
                administrator = str(ip_address(administrator))
                maximum = 65535
            else:
                asn = int(administrator)
                if not 0 <= asn <= 4294967295:
                    raise ValueError()
                administrator = str(asn)
                maximum = 4294967295 if asn <= 65535 else 65535
            if not 0 <= number <= maximum:
                raise ValueError()
            result.append(f"{administrator}:{number}")
    except (ValueError, TypeError):
        fail("RT の ASN／IPv4・番号の形式と範囲を確認してください。")
    if len(set(result)) != len(result) or not result:
        fail("RT は空でない重複なしの集合を指定してください。")
    return sorted(result)


def prefix_map(rows, af):
    result = {}
    for row in rows:
        try:
            network = ip_network(row["prefix"], strict=True)
            lower = row.get("ge", network.prefixlen)
            upper = row.get(
                "le", network.max_prefixlen if "ge" in row else network.prefixlen
            )
            if (
                network.version != (4 if af == "ipv4" else 6)
                or not network.prefixlen <= lower <= upper <= network.max_prefixlen
            ):
                raise ValueError()
        except (ValueError, TypeError):
            fail("prefix の AF・network address・ge／le の範囲を確認してください。")
        key = str(network), lower, upper
        if key in result:
            fail("同じ prefix 条件が重複しています。")
        value = dict(prefix=str(network))
        if lower > network.prefixlen:
            value["ge"] = lower
        if upper > network.prefixlen:
            value["le"] = upper
        if "expectation" in row:
            value["expectation"] = row["expectation"]
        result[key] = value
    return result


def update_prefixes(before, patch, af):
    if "prefixes" in patch:
        if {"prefixes_add", "prefixes_remove"} & patch.keys():
            fail("prefixes の置換と部分追加／削除は同時に指定できません。")
        result = prefix_map(patch["prefixes"], af)
    else:
        result = prefix_map(before, af)
        added = prefix_map(patch.get("prefixes_add", []), af)
        removed = prefix_map(patch.get("prefixes_remove", []), af)
        if added.keys() & removed.keys():
            fail("同じ prefix 条件の追加・削除を同時に指定できません。")
        for key in removed:
            result.pop(key, None)
        for key, value in added.items():
            if key in result and result[key] != value:
                fail(
                    "既存 prefix の expectation 変更は集合置換で指定してください。",
                    "DESIRED_CONFLICT",
                )
            result[key] = value
    if not result:
        fail("最後の prefix はルートリーク関係の remove で削除してください。")
    return [result[key] for key in sorted(result)]


def name_from_template(pattern, row):
    fields = dict(
        vrf=row["vrf"]["name"],
        peer_vrf=row["peer_vrf"]["name"],
        af="IPv4" if row["address_family"] == "ipv4" else "IPv6",
    )
    try:
        for _, field, fmt, conversion in Formatter().parse(pattern):
            if field is not None and (field not in fields or fmt or conversion):
                raise ValueError()
        value = pattern.format(**fields)
        if (
            not value
            or len(value) > 254
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        fail("命名 template は vrf／peer_vrf／af の置換だけを使用してください。")
    return value


def normalize(row):
    value = deepcopy(row)
    if value["vrf"]["name"] == value["peer_vrf"]["name"]:
        fail("同じ VRF をルートリークの両端には指定できません。")
    value["prefixes"] = update_prefixes(
        [], {"prefixes": value["prefixes"]}, value["address_family"]
    )
    if "intent_prefixes" in value:
        if value["policy"]["type"] != "import":
            fail("intent_prefixes は import 関係の対向別確認に使用します。")
        intended = prefix_map(value["intent_prefixes"], value["address_family"])
        permitted = prefix_map(value["prefixes"], value["address_family"])
        if not intended or not intended.keys() <= permitted.keys():
            fail("intent_prefixes は実設定の prefixes に含まれる空でない条件を指定してください。")
        value["intent_prefixes"] = list(intended.values())
    return value


def resolve_leak(old, row, patch, *, defaults, context):
    row = deepcopy(row)
    row.pop("prefixes_add", None)
    row.pop("prefixes_remove", None)
    row["prefixes"] = update_prefixes(
        (old or {}).get("prefixes", []), patch, row["address_family"]
    )
    policy = row.setdefault("policy", {})
    direction = policy.setdefault("type", defaults.get("type"))
    if direction not in {"import", "export"}:
        fail("policy.type を指定するか Fabric の既定値を設定してください。")
    source, receiver = (
        ("peer_vrf", "vrf") if direction == "import" else ("vrf", "peer_vrf")
    )
    if "auxiliary_routes" in row[receiver]:
        fail("auxiliary_routes は経路の送信元 VRF に指定してください。")
    row[source].setdefault("auxiliary_routes", defaults.get("auxiliary_routes", False))
    forbidden = (
        set(EXPORT_NAMES) | {"export_rts"}
        if direction == "import"
        else set(IMPORT_NAMES) | {"rt_list_type", "preserve_self", "match_mode"}
    )
    if forbidden & policy.keys() or direction == "export" and "source_rts" in row:
        fail("import／export の方向と policy 項目が一致しません。")
    if direction == "import":
        for field, fallback in (
            ("rt_list_type", None),
            ("preserve_self", True),
            ("match_mode", "rt_and_prefix"),
        ):
            policy.setdefault(field, defaults.get(field, fallback))
            if policy[field] is None:
                fail("rt_list_type を指定するか Fabric の既定値を設定してください。")
    if direction == "import" and policy.get("rt_list_type") == "expanded":
        policy.setdefault(
            "expanded_rt_pattern_template",
            defaults.get(
                "expanded_rt_pattern_template", "(^|[^0-9]){{ RT }}([^0-9]|$)"
            ),
        )
    elif "expanded_rt_pattern_template" in policy:
        fail("expanded RT template は expanded import にだけ指定してください。")
    for field in IMPORT_NAMES if direction == "import" else EXPORT_NAMES:
        if field == "source_rt_list" and policy.get("match_mode") == "prefix":
            continue
        if field not in policy:
            pattern = defaults.get(field + "_template")
            if pattern is None:
                fail("policy 名または Fabric の命名 template を指定してください。")
            policy[field] = name_from_template(pattern, row)
    container, field = (
        (row, "source_rts") if direction == "import" else (policy, "export_rts")
    )
    if field not in container:
        peer = context.get("vrfs", {}).get(row["peer_vrf"]["name"], {})
        actual = peer.get(row["address_family"], {}).get(
            "export" if direction == "import" else "import"
        )
        if "fabric_as" not in context or not peer.get("l3vni") or not actual:
            fail(
                "対向 VRF の通常 RT と Fabric AS を固定した根拠が必要です。",
                "DESIRED_INCOMPLETE",
            )
        expected = route_targets([f"{context['fabric_as']}:{peer['l3vni']}"])
        if route_targets(actual) != expected:
            fail(
                "対向 VRF の通常 RT が曖昧または AS:L3VNI と不一致です。",
                "DESIRED_CONFLICT",
            )
        container[field] = expected
    else:
        container[field] = route_targets(container[field])
    if policy.get("rt_list_type") == "expanded":
        peer = context.get("vrfs", {}).get(row["peer_vrf"]["name"], {})
        for rt in row["source_rts"]:
            expanded_pattern(
                policy["expanded_rt_pattern_template"], rt=rt, vni=peer.get("l3vni")
            )
    return normalize(row)


def expanded_pattern(pattern, *, rt, vni=None):
    """Restricted placeholder substitution; no Jinja execution or CLI fragments."""
    import re

    rt = route_targets([rt])[0]
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= 512:
        fail("expanded RT template の長さを確認してください。")
    if any(ord(c) < 32 or ord(c) == 127 or c in '";\\' for c in pattern):
        fail("expanded RT template に引用符・制御文字・CLI 区切りは使用できません。")
    fields = {"RT": rt}
    administrator, number = rt.split(":")
    if administrator.isdigit():
        fields["ASN"] = administrator
    if (
        vni is not None
        and isinstance(vni, int)
        and not isinstance(vni, bool)
        and 1 <= vni <= 16777215
    ):
        fields["VNI"] = str(vni)

    def substitute(match):
        name = match[1]
        if name not in fields:
            fail(
                "expanded RT template の変数が未定義です。RT／ASN／VNI を確認してください。"
            )
        if name == "VNI" and str(vni) != number:
            fail(
                "専用 RT の末尾番号と VNI は異なります。template には RT を使用してください。"
            )
        return fields[name].replace(".", r"\.")

    result = re.sub(r"\{\{\s*(RT|ASN|VNI)\s*\}\}", substitute, pattern)
    if any(c in result for c in "{}%"):
        fail("expanded RT template は RT／ASN／VNI の変数置換だけを使用してください。")
    if not result or len(result) > 512:
        fail("expanded RT 式の長さを確認してください。")
    # Never execute a user regex against unbounded Config/log input. NX-OS is
    # the authority for regex semantics; the review retains the exact formula.
    return result
