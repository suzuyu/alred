"""Protect existing RIB paths with the shared, provenance-aware Route Diff."""

from .desired_state import effective
from .health.route_leak import _matches
from .route_diff.comparator import compare_snapshots
from .route_diff.domain import RouteInputError
from .route_leak_config import graph
from .schema import DocumentValidationError


def _removed_origins(candidate, host, vrf, af, prefix):
    origins = []
    for change in candidate["changes"]:
        if change["kind"] != "route_leaks":
            continue
        old, new = (
            effective(change[side], host)
            if change[side] and host in change[side]["targets"]["devices"]
            else None
            for side in ("before", "after")
        )
        if not old or old["address_family"] != af:
            continue
        source, receiver = (
            (old["peer_vrf"]["name"], old["vrf"]["name"])
            if old["policy"]["type"] == "import"
            else (old["vrf"]["name"], old["peer_vrf"]["name"])
        )

        def permits(row):
            return any(
                r.get("expectation", "allowed") != "forbidden"
                and _matches(r, prefix, af)
                for r in (row or {}).get("prefixes", [])
            )

        if receiver == vrf and permits(old) and not permits(new):
            rts = (
                old.get("source_rts", [])
                if old["policy"]["type"] == "import"
                else old["policy"].get("export_rts", [])
            )
            origins.append((source, set(rts)))
    return origins


def origin_for_entry(proofs, host, entry):
    rows = (proofs or {}).get(host, {})
    return rows.get((entry["vrf"], entry["family"], entry["prefix"]), rows.get(entry["family"]))


def _owned_withdrawal(entry, origins, bundle, origin_proof=None):
    """Return PASS only for a proven withdrawal, never for a broad filter hit."""
    rib_paths = entry["before"]["paths"]
    if not rib_paths or any(p["protocol"] != "bgp" for p in rib_paths):
        return "FAIL", "削除対象 prefix に BGP 以外の既存経路があります。"
    details = [
        e
        for doc in bundle["bgp"]
        for e in doc["entries"]
        if e["detail"]
        and (e["vrf"], e["af"], e["prefix"])
        == (entry["vrf"], entry["family"], entry["prefix"])
    ]
    if len(details) != 1:
        return "UNKNOWN", "削除対象の Before BGP 詳細が一意ではありません。"
    paths = [p for p in details[0]["paths"] if p["valid"] and not p["deleted"]]
    if not paths:
        return "UNKNOWN", "削除対象の Before BGP 詳細に有効な path がありません。"
    unresolved = []
    for path in paths:
        designation = "best" if path["best"] else "非 best"
        label = f"{designation} path（next-hop {path['next_hop']}、RD {path.get('source_rd') or '未取得'}）"
        missing = []
        if not path.get("source_vrf"):
            missing.append("起源 VRF")
        if not path.get("rts_observed"):
            missing.append("RT")
        if missing:
            unresolved.append(f"{label}の{'・'.join(missing)}")
        elif not any(path["source_vrf"] == source and set(path["rts"]) & rts for source, rts in origins):
            return "FAIL", f"削除対象以外の起源を持つ {label} が消失しました。"
    if origin_proof:
        from .lab_a10_origin import RT, SOURCE, RECEIVER, TEARDOWN_WORK
        from .lab_route_coverage import ORIGINS
        from .lab_route_removal import RECEIVERS
        from .schema import canonical_sha256
        matches = origins == [(SOURCE, {RT})] and entry["vrf"] in RECEIVERS.values()
        if origin_proof.get("work") == TEARDOWN_WORK:
            from .lab_a10_teardown import PAIRS
            source = origin_proof.get("origin")
            matches = ((entry["vrf"], source) in PAIRS and origins == [(source, {ORIGINS[source][0]})]
                       and origin_proof.get("rt") == ORIGINS[source][0])
        if (matches
                and entry["vrf"] == origin_proof.get("receiver", RECEIVER)
                and entry["prefix"] == origin_proof["prefix"]
                and canonical_sha256(entry["before"]) == origin_proof["route_sha256"]
                and canonical_sha256(details[0]) == origin_proof["receiver_bgp_sha256"]):
            return "PASS", "両 Leaf の type 5 広告・起源 VRF と選択 RIB の送信元 SVI を Before で照合しました。"
    if unresolved:
        return "UNKNOWN", "削除対象の Before BGP 詳細で確認できない項目：" + "、".join(unresolved)
    if not {p["address"] for p in rib_paths} <= {p["next_hop"] for p in paths}:
        return "UNKNOWN", "Before RIB と BGP の選択 next-hop の対応が未確認です。"
    return "PASS", "明示削除するリーク起源だけの受信経路が消失しました。"


def checks(candidate, bodies, before_bundles, after_bundles, *, rollback=False, origin_proofs=None):
    result = []

    def emit(host, status, message, resource="fabric", evidence=None):
        result.append(
            dict(
                check_id="desired_route_leak_protection",
                section="operational",
                host=host,
                resource=resource,
                result=status,
                message=message,
                evidence=evidence or [],
            )
        )

    hosts = set(candidate.get("devices", {}))
    if not hosts or any(
        hosts != set(v) for v in (bodies, before_bundles, after_bundles)
    ):
        emit("fabric", "UNKNOWN", "保護経路の固定 Fabric 観測範囲が不足しています。")
        return result
    for bundles in (before_bundles, after_bundles):
        incomplete = []
        for host, bundle in bundles.items():
            failures = [f for f in bundle["failures"] if f.get("plane") not in {"EVPN", "FIB", "ADJACENCY"}]
            if failures or not bundle["rib"]:
                incomplete.append(dict(host=host, failures=failures, rib_present=bool(bundle["rib"])))
        if incomplete:
            emit("fabric", "UNKNOWN", "保護経路の固定 RIB／BGP 原本が不完全です。", evidence=incomplete)
            return result
        if len({b["rib"]["snapshot_id"] for b in bundles.values()}) != 1:
            emit("fabric", "UNKNOWN", "保護経路の RIB が同じ取得世代ではありません。")
            return result
    before = next(iter(before_bundles.values()))["rib"]
    after = next(iter(after_bundles.values()))["rib"]
    scopes = {
        (s["device"], s["vrf"], s["family"])
        for snapshot in (before, after)
        for s in snapshot["scopes"]
        if s["device"] in hosts
    }
    try:
        for host, body in bodies.items():
            scopes.update(
                (host, name, af)
                for name, vrf in graph(body)["vrfs"].items()
                for af in vrf["afs"]
            )
        if {h for h, _, _ in scopes} != hosts:
            raise ValueError("missing host scopes")
        compared = compare_snapshots(before, after, selected_scopes=scopes)
    except (RouteInputError, DocumentValidationError, ValueError):
        emit("fabric", "UNKNOWN", "固定 RIB の scope・版・形式を比較できません。")
        return result
    for scope in compared["scopes"]:
        if scope["coverage"] == "NOT_SELECTED":
            continue
        if scope["coverage"] != "COMPLETE" or any(
            not scope[side] or not scope[side]["health_eligible"]
            for side in ("before", "after")
        ):
            emit(
                scope["device"],
                "UNKNOWN",
                "保護対象 VRF の完全な RIB がありません。",
                f"{scope['vrf']} / {scope['family']}",
                [scope],
            )
    if compared["summary"]["coverage"] != "COMPLETE" and not result:
        emit(
            "fabric", "UNKNOWN", "割当先不明の RIB 証跡があり、完全性を確認できません。"
        )
    for entry in compared["entries"]:
        if entry["change_type"] not in {"REMOVED", "MODIFIED"}:
            continue
        host = entry["device"]
        status, message = "FAIL", "保護対象の既存経路が消失または変更しました。"
        proof = origin_for_entry(origin_proofs, host, entry)
        if not rollback and entry["change_type"] == "REMOVED":
            origins = _removed_origins(
                candidate, host, entry["vrf"], entry["family"], entry["prefix"]
            )
            if origins:
                status, message = _owned_withdrawal(
                    entry, origins, before_bundles[host], proof
                )
        emit(
            host,
            status,
            message,
            f"{entry['vrf']} / {entry['family']} / {entry['prefix']}",
            [entry, proof] if proof and status == "PASS" else [entry],
        )
    for host in sorted(hosts):
        if not any(
            c["result"] in {"FAIL", "UNKNOWN"} and c["host"] in {host, "fabric"}
            for c in result
        ):
            emit(
                host,
                "PASS",
                "Before の既存 RIB を確認しました。明示削除以外の経路は維持されています。",
                evidence=[
                    dict(
                        snapshot_ids=compared["snapshot_ids"],
                        mode=compared["comparison"]["primary_mode"],
                    )
                ],
            )
    return result
