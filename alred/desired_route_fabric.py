"""Conservative whole-Fabric VRF BGP isolation over fixed canonical evidence."""

from copy import deepcopy

from .desired_state import effective, identity
from .health.route_leak import _matches
from .health.route_leak_bgp import evaluate_prefix
from .route_leak_config import graph, project
from .health.overlay import parse_overlay_running_config


def checks(candidate, before_bodies, before_bundles, after_bundles, *, rollback=False):
    from .lab_route_coverage import RtTrialCandidate

    result = []

    def emit(host, status, message, resource="fabric", evidence=None):
        result.append(
            dict(
                check_id="desired_route_leak_fabric",
                section="operational",
                host=host,
                result=status,
                message=message,
                resource=resource,
                evidence=evidence or [],
            )
        )

    scope = set(candidate.get("devices", {}))
    if not scope or any(
        scope != set(items) for items in (before_bodies, before_bundles, after_bundles)
    ):
        emit(
            "fabric",
            "UNKNOWN",
            "固定台帳と Fabric 全体の Config／経路観測範囲が一致しません。",
        )
        return result
    changed = [c for c in candidate["changes"] if c["kind"] == "route_leaks"]
    origins = {}
    for change in changed:
        for row in (change["before"], change["after"]):
            if not row:
                continue
            for host in row["targets"]["devices"]:
                rel = effective(row, host)
                source = (
                    rel["peer_vrf"]["name"]
                    if rel["policy"]["type"] == "import"
                    else rel["vrf"]["name"]
                )
                rts = (
                    rel.get("source_rts", [])
                    if rel["policy"]["type"] == "import"
                    else rel["policy"].get("export_rts", [])
                )
                origins.setdefault((source, rel["address_family"]), set()).update(rts)
    facts, allowed, unresolved, bgp_vrfs = {}, {}, set(), {}
    for host in sorted(scope):
        try:
            g = graph(before_bodies[host])
            rows, notes = project(before_bodies[host])
        except ValueError:
            emit(host, "UNKNOWN", "Before の policy 依存を一意に解析できません。")
            continue
        facts[host] = g
        config = parse_overlay_running_config(before_bodies[host])
        bgp_vrfs[host] = {
            af: {
                name
                for process in config["bgp_processes"].values()
                for name, value in process["vrfs"].items()
                if af in value["address_families"]
            }
            for af in ("ipv4", "ipv6")
        }
        for process in config["bgp_neighbor_config"]["processes"].values():
            for name, peers in process["vrfs"].items():
                for af in ("ipv4", "ipv6"):
                    if any(
                        af + "-unicast" in peer["address_families"]
                        for peer in peers["neighbors"].values()
                    ):
                        bgp_vrfs[host][af].add(name)
        if notes:
            unresolved.add(host)
            emit(
                host,
                "UNKNOWN",
                "Before に未解析の policy があります。伝搬の許可範囲を確定できません。",
                evidence=[dict(notes=notes)],
            )
        values = {identity("route_leaks", r): r for r in rows}
        if not rollback:
            for change in changed:
                for side in ("before", "after"):
                    row = change[side]
                    if row and host in row["targets"]["devices"]:
                        values.pop(identity("route_leaks", effective(row, host)), None)
                row = change["after"]
                if row and host in row["targets"]["devices"]:
                    resolved = effective(row, host)
                    values[identity("route_leaks", resolved)] = resolved
        allowed[host] = list(values.values())
    for (source, af), rts in sorted(origins.items()):
        if not rts:
            emit(
                "fabric",
                "UNKNOWN",
                "影響範囲の起源 RT が未解決です。",
                source + " / " + af,
            )
            continue
        ambiguous = sorted(
            {
                name
                for g in facts.values()
                for name, vrf in g["vrfs"].items()
                if name != source
                and rts.intersection(
                    vrf["afs"].get(af, {}).get("export_rts", [])
                    + vrf["afs"].get(af, {}).get("export_evpn", [])
                )
            }
        )
        if ambiguous:
            emit(
                "fabric",
                "UNKNOWN",
                "複数の起源 VRF が同じ RT を使用しています。",
                source + " / " + af,
                [dict(other_origins=ambiguous, rts=sorted(rts))],
            )
            continue
        for host, g in sorted(facts.items()):
            start = len(result)
            bundle = after_bundles[host]
            failures = [
                f
                for f in bundle["failures"]
                if f.get("plane") is None
                or (
                    f.get("plane") == "BGP"
                    and (
                        not f.get("command_id")
                        or f["command_id"].startswith(f"bgp_{af}_")
                    )
                )
            ]
            if failures:
                emit(
                    host,
                    "UNKNOWN",
                    "Fabric 観測の固定原本が不完全です。",
                    evidence=failures,
                )
                continue
            if len(bundle["bgp"]) != len(bundle["sources"]):
                emit(
                    host,
                    "UNKNOWN",
                    "BGP 文書と固定コマンドの対応が不足しています。",
                    af,
                )
                continue
            paired = list(zip(bundle["bgp"], bundle["sources"]))
            tables = [
                (d, source_info)
                for d, source_info in paired
                if source_info["command_id"] == f"bgp_{af}_all_vrfs"
            ]
            detail_index = {}
            for d, source_info in paired:
                if (
                    source_info["command_id"]
                    in {"bgp_ipv4_all_vrfs", "bgp_ipv6_all_vrfs"}
                    or not d["entries"]
                    or not all(e["detail"] for e in d["entries"])
                ):
                    continue
                for key in {(e["vrf"], e["af"], e["prefix"]) for e in d["entries"]}:
                    detail_index.setdefault(key, []).append((d, source_info))
            configured = {
                v for v, info in g["vrfs"].items() if af in info["afs"]
            } | bgp_vrfs[host][af]
            for change in changed:
                row = change["before"] if rollback else change["after"]
                if row and host in row["targets"]["devices"]:
                    rel = effective(row, host)
                    if rel["address_family"] == af:
                        configured.add(rel["vrf"]["name"])
            exempt = [e for e in bundle.get("not_applicable", []) if e["af"] == af]
            if not configured and len(exempt) == 1 and not tables:
                emit(
                    host,
                    "NOT_APPLICABLE",
                    "同じ収集世代の原本で unicast AF の未設定を確認しました。",
                    af,
                    exempt,
                )
                continue
            if len(tables) != 1:
                emit(host, "UNKNOWN", "Fabric 観測に必要な BGP 全表がありません。", af)
                continue
            table, table_source = tables[0]
            seen = {s["vrf"] for s in table["scopes"] if s["af"] == af}
            if configured - seen:
                emit(
                    host,
                    "UNKNOWN",
                    "構成済み VRF の BGP 観測範囲が不足しています。",
                    af,
                    [dict(missing_vrfs=sorted(configured - seen))],
                )
            for entry in table["entries"]:
                if entry["af"] != af or entry["vrf"] == source:
                    continue
                permitted = False
                for rel in allowed[host]:
                    src, dst = (
                        (rel["peer_vrf"]["name"], rel["vrf"]["name"])
                        if rel["policy"]["type"] == "import"
                        else (rel["vrf"]["name"], rel["peer_vrf"]["name"])
                    )
                    if (src, dst, rel["address_family"]) == (source, entry["vrf"], af):
                        permitted |= any(
                            r.get("expectation", "allowed") != "forbidden"
                            and _matches(r, entry["prefix"], af)
                            for r in rel["prefixes"]
                        )
                if permitted:
                    continue
                matching = detail_index.get((entry["vrf"], af, entry["prefix"]), [])
                answer = evaluate_prefix(
                    matching[0][0] if len(matching) == 1 else None,
                    vrf=entry["vrf"],
                    af=af,
                    prefix=entry["prefix"],
                    expectation="forbidden",
                    source_rts=rts,
                )
                message = "許可していない受信先の BGP path 確認: " + answer["reason"]
                if answer["reason"] == "RT attributes missing":
                    message = (
                        f"{entry['vrf']} の {entry['prefix']} に RT 属性を確認できない有効な BGP path があります。"
                        f"起源 {source} の RT（{', '.join(sorted(rts))}）が含まれるかを判定できません。"
                    )
                extra = []
                if (isinstance(candidate, RtTrialCandidate) and answer["result"] == "UNKNOWN"
                        and answer["reason"] == "RT attributes missing" and len(matching) == 1):
                    proof = bundle.get("rt_proofs", {}).get((entry["vrf"], af, entry["prefix"]))
                    if proof:
                        extra.append(proof)
                        answer = dict(answer, result="PASS")
                        message = "同一観測の空属性検索で、全有効 path に起源 RT がないことを確認しました。"
                emit(
                    host,
                    answer["result"],
                    message,
                    f"{source} → {entry['vrf']} / {af} / {entry['prefix']}",
                    [
                        dict(
                            paths=deepcopy(answer["paths"]),
                            sources=[table_source] + [s for _, s in matching],
                        ), *extra
                    ],
                )
            if (
                host not in unresolved
                and configured <= seen
                and not any(c["result"] in {"FAIL", "UNKNOWN"} for c in result[start:])
            ):
                emit(
                    host,
                    "PASS",
                    "取得した全 VRF BGP に非許可先の有効 path を検出しませんでした。",
                    source + " / " + af,
                    [dict(scopes=sorted(seen), rts=sorted(rts), source=table_source)],
                )
    if not result:
        # Empty output is not an affirmative proof of full isolation.
        emit("fabric", "UNKNOWN", "非許可伝搬を判定する受信 VRF の証跡がありません。")
    return result
