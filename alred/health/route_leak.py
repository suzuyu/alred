"""Relation checks over validated RIB and BGP evidence; no raw-text parsing."""

from ipaddress import ip_network

from ..desired_leaks import prefix_map
from ..route_diff.snapshot import validate_snapshot
from ..schema import validate_document
from .route_leak_bgp import evaluate_prefix


def _matches(rule, prefix, af):
    (base, low, high), _ = next(iter(prefix_map([rule], af).items()))
    route = ip_network(prefix)
    return route.subnet_of(ip_network(base)) and low <= route.prefixlen <= high


def assess(relation, *, host, rib, bgp):
    """BGP list and detail records are a single host/phase collection contract.

    This service does not infer freshness or trust arbitrary JSON provenance;
    the caller supplies hash-verified Snapshot sources. Forwarding is separate.
    """
    af = relation["address_family"]
    source, receiver = (
        (relation["peer_vrf"]["name"], relation["vrf"]["name"])
        if relation["policy"]["type"] == "import"
        else (relation["vrf"]["name"], relation["peer_vrf"]["name"])
    )
    checks = []

    def record(plane, result, message, *, retryable=False, **evidence):
        checks.append(
            dict(plane=plane, result=result, message=message, evidence=evidence, retryable=retryable)
        )

    if rib is None:
        record("RIB", "UNKNOWN", "RIB の固定 Snapshot がありません。")
        return checks
    validate_snapshot(rib)
    scopes = [
        s
        for s in rib["scopes"]
        if s["device"] == host and s["family"] == af and s["vrf"] in {source, receiver}
    ]
    if len(scopes) != 2 or any(
        not s.get("health_eligible") or s.get("coverage") != "COMPLETE" for s in scopes
    ):
        record("RIB", "UNKNOWN", "両端 VRF の完全な RIB が必要です。", scopes=scopes)
        return checks
    bgp = bgp or []
    for document in bgp:
        validate_document(document, kind="RouteLeakBgpEvidence")
    tables = [
        d
        for d in bgp
        if any(
            e["vrf"] == receiver and e["af"] == af and not e["detail"]
            for e in d["entries"]
        )
    ]
    details = [d for d in bgp if all(e["detail"] for e in d["entries"])]
    source_routes = [
        r
        for r in rib["routes"]
        if (r["device"], r["vrf"], r["family"]) == (host, source, af)
    ]
    receiver_routes = [
        r
        for r in rib["routes"]
        if (r["device"], r["vrf"], r["family"]) == (host, receiver, af)
    ]
    # Full table is needed even if RIB is empty: non-best BGP leaks still count.
    if len(tables) != 1:
        record("BGP", "UNKNOWN", "受信 VRF の BGP 全表を一意に確認できません。")
    for rule in relation["prefixes"]:
        expected = rule.get("expectation", "allowed")
        originated = [r for r in source_routes if _matches(rule, r["prefix"], af)]
        installed = [r for r in receiver_routes if _matches(rule, r["prefix"], af)]
        if expected in {"allowed", "required"}:
            if expected == "required" and ("ge" in rule or "le" in rule):
                record(
                    "RIB",
                    "UNKNOWN",
                    "必須経路の範囲を具体的な prefix に解決してください。",
                    rule=rule,
                )
                continue
            if not originated:
                record(
                    "RIB",
                    "FAIL" if expected == "required" else "WARN",
                    "対象の起源経路がありません。動的許可と必須経路を区別してください。",
                    rule=rule,
                )
                continue
            for route in originated:
                selected = [r for r in installed if r["prefix"] == route["prefix"]]
                record(
                    "RIB",
                    "PASS" if selected else "FAIL",
                    "許可経路の受信 RIB 確認",
                    retryable=not selected,
                    prefix=route["prefix"],
                    source=route["evidence"],
                    receiver=[r["evidence"] for r in selected],
                )
            prefixes = sorted({r["prefix"] for r in originated})
        else:
            # A RIB prefix with a different source is not alone a leak proof.
            record(
                "RIB",
                "WARN" if installed else "PASS",
                "禁止条件の受信 RIB 候補。起源は BGP で別途確認します。",
                rule=rule,
                receiver=[r["evidence"] for r in installed],
            )
            prefixes = sorted(
                {
                    e["prefix"]
                    for d in tables
                    for e in d["entries"]
                    if e["vrf"] == receiver
                    and e["af"] == af
                    and _matches(rule, e["prefix"], af)
                    and any(p["valid"] and not p["deleted"] for p in e["paths"])
                }
            )
            if not prefixes and len(tables) == 1:
                record(
                    "BGP",
                    "PASS",
                    "禁止条件に一致する valid path は全表にありません。",
                    rule=rule,
                )
        for prefix in prefixes:
            matching = [
                d
                for d in details
                if any(
                    (e["vrf"], e["af"], e["prefix"]) == (receiver, af, prefix)
                    for e in d["entries"]
                )
            ]
            rts = (
                relation.get("source_rts", [])
                if relation["policy"]["type"] == "import"
                else relation["policy"].get("export_rts", [])
            )
            if not rts:
                record("BGP", "UNKNOWN", "起源を識別する実効 RT が未解決です。", prefix=prefix)
                continue
            result = evaluate_prefix(
                matching[0] if len(matching) == 1 else None,
                vrf=receiver,
                af=af,
                prefix=prefix,
                expectation="allowed" if expected == "required" else expected,
                source_rts=rts,
            )
            # Only a completely parsed absence is eligible for convergence.
            # A path from a wrong origin or a missing detail stops immediately.
            pending = (
                expected in {"allowed", "required"}
                and result["result"] == "FAIL"
                and len(matching) == 1
                and not any(
                    p["valid"] and not p["deleted"]
                    for e in matching[0]["entries"]
                    if (e["vrf"], e["af"], e["prefix"]) == (receiver, af, prefix)
                    for p in e["paths"]
                )
            )
            record(
                "BGP",
                result["result"],
                result["reason"],
                retryable=pending,
                prefix=prefix,
                paths=result["paths"],
            )
    return checks


def supplemental_commands(relations, documents):
    """Fixed VRF+canonical prefix commands derived from the complete BGP tables.

    Do not enumerate every address in a prefix or accept caller CLI fragments.
    Include non-best and invalid paths so deletion state can be evaluated.
    """
    import re

    scopes = {
        (r[endpoint]["name"], r["address_family"])
        for r in relations
        for endpoint in ("vrf", "peer_vrf")
    }
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", v) for v, _ in scopes):
        raise ValueError("VRF 名を安全な単一 CLI token として解決できません。")
    found = set()
    commands = set()
    for document in documents:
        validate_document(document, kind="RouteLeakBgpEvidence")
        for entry in document["entries"]:
            scope = entry["vrf"], entry["af"]
            if scope not in scopes or entry["detail"]:
                continue
            found.add(scope)
            commands.add(
                f"show bgp vrf {scope[0]} {scope[1]} unicast {entry['prefix']}"
            )
    if scopes - found:
        raise ValueError("補足収集の対象 VRF／AF の BGP 全表が不足しています。")
    if len(commands) > 10000:
        raise ValueError(
            "BGP 補足収集が 10,000 prefix を超えています。対象を分けてください。"
        )
    return sorted(commands)
