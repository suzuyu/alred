"""Fixed full-Fabric Config review for the route-leak Operation adapter.

No transport, publication, approval or execution switch lives here. The
adapter must separately validate the successful current attempt, held runtime
reservation, profile completeness and immutable Operation artifacts.
"""

from datetime import datetime
from hashlib import sha256

from .config_body import ConfigBodyError, extract_nxos_config
from .desired_auxiliary import analyze, supplement
from .desired_plan import render_review
from .desired_state import fail
from .health.route_leak_sources import load_config
from .health.snapshot import SnapshotBuildError
from .qualification import _normalized_running_config
from .route_leak_config import VERSION, project
from .route_leak_transition import contract
from .schema import canonical_sha256, validate_document


def _time(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        fail("作業 Before の日時を確認できません。", "DESIRED_INCOMPLETE")
    if parsed.tzinfo is None:
        fail("作業 Before の日時にタイムゾーンが必要です。", "DESIRED_INCOMPLETE")
    return parsed


def require_fabric_coverage(devices, hosts):
    expected, observed = set(devices), set(hosts)
    if not expected or expected != observed:
        details = []
        for label, names in (("未収集", expected - observed), ("範囲外", observed - expected)):
            if names:
                details.append(f"{label} {len(names)} 台（{', '.join(sorted(names)[:12])}）")
        fail("同じ Fabric 全機器の作業 Before が必要です。" + " / ".join(details), "DESIRED_INCOMPLETE")


def compile_review(current, candidate, before, before_path, registry, *, not_before, forwarding_verification=None, server_trunks=None, creation_svis=None):
    """Compile from trusted Operation inputs; never fall back to saved Config.

    not_before is the work/reservation start boundary supplied by the adapter,
    not a desired YAML field or a user override of the freshness check.
    """
    validate_document(before, kind="HealthSnapshot", allow_unknown_fields=True)
    scope = set(candidate.get("devices", {}))
    require_fabric_coverage(scope, before["hosts"])
    if before["phase"] != "before":
        fail("同じ Fabric 全機器の作業 Before が必要です。", "DESIRED_INCOMPLETE")
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        fail("ルートリーク変更を含む候補が必要です。", "DESIRED_INVALID")
    start, end = _time(not_before), _time(before.get("created_at"))
    if end < start:
        fail("作業開始後の Before を収集してください。", "DESIRED_STALE")
    bodies, dependencies = {}, {}
    for host in sorted(scope):
        try:
            body, source = load_config(before, before_path, host)
        except (SnapshotBuildError, ConfigBodyError, OSError, ValueError, KeyError):
            fail(
                f"{host}: 作業 Before Config の原本を照合できません。",
                "DESIRED_INCOMPLETE",
            )
        if not start <= _time(source.get("collected_at")) <= end:
            fail(
                f"{host}: Config の取得日時が作業 Before の範囲外です。",
                "DESIRED_STALE",
            )
        try:
            relations, notes = project(body)
        except ValueError:
            fail(f"{host}: 依存設定を一意に解析できません。", "DESIRED_INCOMPLETE")
        bodies[host] = body
        dependencies[host] = dict(
            device_id=candidate["devices"][host],
            source=source,
            body_sha256="sha256:" + sha256(body.encode()).hexdigest(),
            semantic_sha256=canonical_sha256(_normalized_running_config(body)),
            relations=relations,
            unresolved=notes,
        )
    result = render_review(current, candidate, bodies, snapshot=before, server_trunks=server_trunks,
                           creation_svis=creation_svis)
    report = analyze(current, candidate, bodies, candidate["devices"], registry)
    report["sources"] = {h: d["source"] for h, d in dependencies.items()}
    supplement(result, report)
    result["configuration_contract"] = contract(candidate, bodies, result["devices"])
    if forwarding_verification is not None:
        from .desired_route_forwarding import validate

        result["forwarding_verification"] = validate(candidate, forwarding_verification)
    result["operation_baseline"] = dict(
        version=1,
        change_id=before["change_id"],
        collection_id=before["collection_id"],
        snapshot_sha256=canonical_sha256(before),
        profile_sha256=before["profile_sha256"],
        candidate_hash=candidate["candidate_hash"],
        not_before=not_before,
        dependency_parser_version=VERSION,
        auxiliary_registry_sha256=canonical_sha256(registry),
        devices=dependencies,
        complete=not any(d["unresolved"] for d in dependencies.values()),
    )
    result["hash"] = canonical_sha256(result)
    return result


def verify_baseline(review, bodies):
    """Check trusted fresh Config for every observation host before dispatch.

    The caller owns collection and locks. Hashes alone do not prove either.
    Unknown/unrelated dependencies remain a blocking reason, never an empty
    set of consumers that could authorize deleting a shared static route.
    """
    baseline = review.get("operation_baseline", {})
    if (
        baseline.get("version") != 1
        or review.get("hash")
        != canonical_sha256({k: v for k, v in review.items() if k != "hash"})
        or baseline.get("candidate_hash") != review.get("candidate_hash")
        or baseline.get("dependency_parser_version") != VERSION
        or baseline.get("complete") is not True
        or not baseline.get("devices")
        or set(baseline["devices"]) != set(bodies)
    ):
        fail(
            "固定した全 Fabric の依存情報が不足・変更されています。",
            "DESIRED_INCOMPLETE",
        )
    for host, expected in baseline["devices"].items():
        try:
            body = extract_nxos_config(
                bodies[host].encode(), hostname=host
            ).body.decode()
        except (ConfigBodyError, AttributeError):
            fail(f"{host}: 投入前 Config を確認できません。", "DESIRED_INCOMPLETE")
        if (
            expected["unresolved"]
            or canonical_sha256(_normalized_running_config(body))
            != expected["semantic_sha256"]
        ):
            fail(
                f"{host}: 依存設定が作業 Before から変わりました。再計画してください。",
                "DESIRED_STALE",
            )
    return dict(
        result="PASS", baseline_hash=canonical_sha256(baseline), hosts=sorted(bodies)
    )
