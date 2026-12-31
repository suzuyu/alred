"""Generation-only L3VNI decisions. No live changes or inferred reachability."""

import re

from .lab_ports import parse, vlan_set
from .overlay_service import _l3vni_binding, _svi_ipv6_forwarding
from .project import fail
from .vlan_policy import numbers

NEW = "new_l3vni"
SVI = "traditional_vlan_svi"
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}")


def invalid(reason):
    fail(reason, "PROJECT_LAB_PROFILE")


def validate(options):
    if not isinstance(options, dict) or set(options) - {
        "purpose",
        "pool",
        "exclude",
        "vlans",
        "choices",
        "profile_sha256",
    }:
        invalid("再現条件の項目を確認してください。")
    p = options.get("purpose")
    if p not in ("config", "traffic", "custom"):
        invalid("検証目的を選択してください。")
    if "profile_sha256" in options and not re.fullmatch(
        "[a-f0-9]{64}", str(options["profile_sha256"])
    ):
        invalid("Image の判定を再取得してください。")
    for field in ("pool", "exclude"):
        try:
            numbers(options.get(field, []))
        except ValueError:
            invalid(
                "VLAN は 1～4094 の範囲で、重複しない昇順の区間を指定してください。"
            )
    for field in ("vlans", "choices"):
        data = options.get(field, {})
        if not isinstance(data, dict) or any(
            not isinstance(k, str) or not NAME.fullmatch(k) for k in data
        ):
            invalid("VRF 名と指定内容を確認してください。")
        if field == "vlans":
            if any(type(v) is not int or not 1 <= v <= 4094 for v in data.values()):
                invalid("VLAN は 1～4094 の整数で指定してください。")
        elif (p != "custom" and data) or any(
            v not in ("svi", "keep") for v in data.values()
        ):
            invalid("個別指定の方式を確認してください。")
    return options


def vrf_declarations(text):
    from collections import Counter, defaultdict

    declarations, members = Counter(), Counter()
    by_vrf = defaultdict(list)
    active = None
    for num, line in enumerate(text.splitlines(), 1):
        if line and not line[0].isspace():
            match = re.fullmatch(r"vrf context\s+(\S+)\s*", line)
            active = match[1] if match else None
            if active:
                declarations[active] += 1
        elif active and re.match(r"\s+vni\s+", line):
            by_vrf[active].append((num, line.strip()))
        elif match := re.match(r"\s+member vni (\d+) associate-vrf\s*$", line):
            members[match[1]] += 1
    return declarations, by_vrf, members


def _svi_issue(obs, vlan, vrf, af):
    svi = obs["overlay"]["svis"].get(str(vlan), {})
    if obs["svi_errors"].get(str(vlan)):
        return "SVI の重複や HSRP・VRRP の指定を確認してください。"
    if svi.get("vrf") != vrf:
        return "SVI の vrf member が対象の VRF と一致するか確認してください。"
    if svi.get("ipv6_use_link_local_only") and svi.get("ipv6_addresses"):
        return "SVI に IPv6 のリンクローカル限定と通常アドレスが併記されています。"
    if "ipv4" in af and not svi.get("ip_forward"):
        return "SVI の IPv4 転送設定（ip forward）を確認してください。"
    if "ipv6" in af and not _svi_ipv6_forwarding(svi):
        return "SVI の IPv6 転送設定（ipv6 forward または ipv6 address use-link-local-only）を確認してください。"
    return ""


def inspect(text, obs):
    state = obs["overlay"]
    declarations, by_vrf, members = vrf_declarations(text)
    result = []
    for vrf, attrs in state["vrfs"].items():
        vni = attrs.get("l3vni")
        if vni is None:
            continue
        nve = str(vni) in state["nve"]["l3vnis"]
        record, _ = _l3vni_binding(
            "", vrf, vni, state, nve_associate_vrf=nve, allow_ipv6_forward=True
        )
        mode = record["mode"]
        af = sorted(attrs["address_families"])
        positions = by_vrf[vrf]
        expected = "vni " + str(vni) + (" l3" if mode == NEW else "")
        reason = ""
        if not NAME.fullmatch(vrf) or declarations[vrf] != 1 or len(positions) != 1:
            reason = "VRF 名と VRF・VNI の定義の重複を確認してください。"
        elif not 1 <= vni <= 16777215 or str(vni) in state["nve"]["l2vnis"]:
            reason = "VNI の範囲と L2VNI との重複を確認してください。"
        elif not nve or members[str(vni)] != 1:
            reason = "NVE の member vni … associate-vrf が 1 件あるか確認してください。"
        elif not af or set(af) - {"ipv4", "ipv6"}:
            reason = "VRF の address-family を確認してください。"
        elif obs["errors"]:
            reason = "元資料の VLAN 定義や解析エラーを確認してください。"
        elif positions[0][1] != expected:
            reason = "VRF の vni 行の l3 指定と VLAN の vn-segment の対応を確認してください。"
        elif record["vlan"] is not None:
            reason = _svi_issue(obs, record["vlan"], vrf, af)
        if mode == "unknown" and not reason:
            reason = "VNI に対応する VLAN と SVI が一意か確認してください。"
        if reason:
            mode = "unknown"
        result.append(
            dict(
                parser_version=obs["parser_version"],
                evaluation_version="lab-l3vni-v2",
                **({"reason": reason} if reason else {}),
                vrf=vrf if NAME.fullmatch(vrf) else "?",
                vni=vni,
                mode=mode,
                af=af,
                line=positions[0][0] if positions else None,
                vlan=record["vlan"],
            )
        )
    return result


def added_vlans(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if key in (
                "vlan",
                "vlan_id",
                "native_vlan",
                "access_vlan",
                "allowed_vlans",
                "vlans",
            ) and isinstance(value, (int, str, list)):
                try:
                    for part in value if isinstance(value, list) else [value]:
                        yield from vlan_set(str(part))
                except ValueError:
                    invalid("追加構成の VLAN を確認できません。")
            else:
                yield from added_vlans(value)
    elif isinstance(data, list):
        for item in data:
            yield from added_vlans(item)


def port_reservations(port):
    # Effective membership is limited to created VLANs. Also keep numbers
    # explicitly reserved on a trunk before the VLAN was created.
    yield from added_vlans(port["effective"])
    for line in port["provenance"]:
        match = re.fullmatch(
            r"switchport trunk allowed vlan (?:add )?([0-9][0-9,-]*)", line.strip()
        )
        if match:
            yield from vlan_set(match[1])


def plan(configs, hosts, options, composition=None):
    validate(options)
    selected = set(hosts)
    free = numbers(options.get("pool", [])) - numbers(options.get("exclude", [])) - {1}
    rows = {}
    peers = {}
    pairs = {}
    vnids = {}
    incomplete = set()
    for host in sorted(configs):
        text = configs[host]
        obs = parse(text)
        if obs["errors"]:
            incomplete.add(host)
        if obs["vpc_domain"]:
            peers.setdefault(obs["vpc_domain"], set()).add(host)
        rows[host] = inspect(text, obs)
        if host not in selected or options["purpose"] == "config":
            continue
        if set(obs["overlay"]["nve"]["l3vnis"]) - {str(r["vni"]) for r in rows[host]}:
            invalid("NVE の L3VNI に対応する VRF がありません。")
        free.difference_update(obs["vlans"], map(int, obs["overlay"]["svis"]))
        for port in obs["ports"].values():
            if port["errors"]:
                incomplete.add(host)
                continue
            free.difference_update(port_reservations(port))
        for row in rows[host]:
            vrf, vni = row["vrf"], row["vni"]
            signature = (vni, row["mode"], row["af"], row["vlan"])
            if (
                row["mode"] == "unknown"
                or pairs.setdefault(vrf, signature) != signature
                or vnids.setdefault(vni, vrf) != vrf
            ):
                invalid(
                    "VRF・VNI・SVI の対応が不明または競合しています。完全な Config を確認してください。"
                )
    if selected - rows.keys():
        invalid("対象機器の Config が不足しています。")
    candidates = {k for k, v in pairs.items() if v[1] == NEW}
    if options["purpose"] == "custom":
        choices = options.get("choices", {})
        if set(choices) != candidates:
            invalid("すべての New L3VNI の方式を指定してください。")
        candidates = {k for k in candidates if choices[k] == "svi"}
    if candidates:
        free.difference_update(added_vlans(composition))
        if selected & incomplete:
            invalid("完全な Config と予約 VLAN の確認が必要です。")
        for members in peers.values():
            affected = [
                {r["vrf"] for r in rows[h]} & candidates
                for h in sorted(members & selected)
            ]
            if any(affected) and (
                len(members) != 2 or len(affected) != 2 or affected[0] != affected[1]
            ):
                invalid("変換する vPC ペアの両側を同じ VRF で選択してください。")
    allocation = dict(options.get("vlans", {}))
    if (
        set(allocation) - candidates
        or len(set(allocation.values())) != len(allocation)
        or set(allocation.values()) - free
    ):
        invalid("指定 VLAN が対象外、範囲外、使用中または重複しています。")
    free.difference_update(allocation.values())
    for vrf in sorted(candidates - allocation.keys()):
        if not free:
            invalid(
                "全機器で共通の空き VLAN が不足しています。許可範囲を確認してください。"
            )
        allocation[vrf] = min(free)
        free.remove(allocation[vrf])
    return {
        h: [dict(r, target=allocation.get(r["vrf"])) for r in rows[h]]
        for h in sorted(selected)
    }


def convert(text, decisions):
    """Change only the VNI marker and insert the canonical mapping before end."""
    from .overlay_render import render_lab_svi

    targets = [r for r in decisions if r["target"] is not None]
    if not targets:
        return text
    obs = parse(text)
    before = obs["overlay"]
    by_vrf = {r["vrf"]: r for r in inspect(text, obs)}
    lines = text.splitlines()
    additions = []
    for r in targets:
        row = by_vrf.get(r["vrf"])
        if (
            not row
            or any(row[k] != r[k] for k in ("mode", "vni", "af"))
            or row["mode"] != NEW
        ):
            invalid("変換前の L3VNI が確認時と一致しません。")
        index = row["line"] - 1
        lines[index] = lines[index].rstrip().removesuffix(" l3")
        additions.extend(render_lab_svi(r["vrf"], r["vni"], r["target"], r["af"]))
    index = next(
        (i for i, line in enumerate(lines) if line.strip() == "end"), len(lines)
    )
    lines[index:index] = ["!", *additions]
    output = "\n".join(lines) + "\n"
    obs = parse(output)
    after = obs["overlay"]
    if before["vrfs"] != after["vrfs"] or before["nve"] != after["nve"]:
        invalid("VRF・RD・RT・NVE の再照合に失敗しました。")
    found = {r["vrf"]: r for r in inspect(output, obs)}
    for r in targets:
        item = found.get(r["vrf"])
        if not item or item["mode"] != SVI or item["vlan"] != r["target"]:
            invalid("変換後の VLAN・SVI を確認できません。")
    return output
