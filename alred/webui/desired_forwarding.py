"""Read-only forwarding intent review over a fully authorized saved Before."""
from copy import deepcopy
import json
from pathlib import Path

import yaml

from ..desired_route_plan import require_fabric_coverage
from ..desired_route_request import resolve
from ..desired_state import fail
from ..desired_store import DesiredStore
from ..schema import canonical_sha256
from .health_followup import load_before
from .large_files import MAX_MANIFEST
from .offline_analysis import checked_bytes


def review(service, token, project, fabric, body, registered, *, with_probe_reference=False):
    store = DesiredStore(registered, fabric)
    candidate = store.candidate(body.candidate_id)
    with registered.locked(readonly=True) as db:
        current = store._context(db)
    if candidate["inventory"] != current["inventory"] or candidate["devices"] != current["devices"]:
        fail("公開台帳が変わりました。候補を更新してください。", "DESIRED_STALE")
    if candidate["document"]["metadata"]["revision"] != store.export()["metadata"]["revision"]:
        fail("希望 revision が変わりました。候補を更新してください。", "DESIRED_STALE")
    visible = service.inventory.read(token, project, body.scope_id)
    before, source, seed = load_before(service, token, project, body.scope_id, body.before_job,
        visible["current"], include_inputs=True)
    if (before["input_source"] != "device" or "nxos-route-leak" not in before["profiles"]
            or source.get("fabric_groups")):
        fail("同じ Fabric 全機器の nxos-route-leak 作業 Before が必要です。", "DESIRED_INCOMPLETE")
    from .lab_route_probe import observation_scope, selected
    lab = selected(service.jobs.lab_route_profile, registered, fabric, candidate)
    if lab and "convergence_timeout_seconds" in lab[1] and source.get("ds07_rt_profile") != lab[1]:
        fail("この収束期限で取得した新しい Before を選択してください。", "DESIRED_STALE")
    scope = observation_scope(lab[1]) if lab else None
    if scope is None:
        require_fabric_coverage(candidate["devices"], before["hosts"])
    snapshot_ref = seed[before["operation"] + "/health/before/snapshot.json"]
    snapshot = json.loads(checked_bytes(snapshot_ref.path, snapshot_ref.sha256, MAX_MANIFEST))
    require_fabric_coverage(before["hosts"], snapshot["hosts"])
    meta = seed[before["operation"] + "/metadata.yaml"]
    original = Path(yaml.safe_load(checked_bytes(meta.path, meta.sha256, MAX_MANIFEST))["spec"]["output_root"])
    mapped = {}
    for name, entry in seed.items():
        if name.startswith(before["operation"] + "/"):
            relative = Path(name).relative_to(before["operation"])
            mapped[str(original / relative)] = entry
            mapped[str(entry.path)] = entry
    # Rebase the in-memory copy only and refuse references outside this result's
    # verified manifest. A supplied snapshot path is not a file-access grant.
    fixed = deepcopy(snapshot)
    for host in fixed["hosts"].values():
        for item in host.get("sources", {}).values():
            raw = Path(item.get("file", ""))
            key = str(raw if raw.is_absolute() else original / "health/before" / raw)
            entry = mapped.get(key)
            if entry is None or item.get("sha256", "").removeprefix("sha256:") != entry.sha256.removeprefix("sha256:"):
                fail("Before の原本が固定成果物の範囲外・変更済みです。再収集してください。", "DESIRED_INCOMPLETE")
            item["file"] = str(entry.path)
    coverage = None
    if scope is not None:
        from .lab_route_observation import evidence
        health_ref = seed[before["operation"] + "/health/before/health-result.json"]
        health = json.loads(checked_bytes(health_ref.path, health_ref.sha256, MAX_MANIFEST))
        coverage, _ = evidence(scope, registered, service.store.path, candidate, fixed, health, snapshot_ref.path, before["id"])
    if lab and body.forwarding_request.get("communication_required") is not True:
        fail("対象候補ではラボの通信試験が必須です。入力条件を再取得してください。", "DESIRED_INCOMPLETE")
    result = resolve(candidate, fixed, snapshot_ref.path, body.forwarding_request, communication_plan=lab[0] if lab else None)
    # Read-only review neither accepts a FAIL nor creates an executable plan.
    snapshot_hash = "sha256:" + snapshot_ref.sha256.removeprefix("sha256:")
    # Original artifact identity and forwarding intent survive private path rebasing.
    confirmation = canonical_sha256(dict(before_job=before["id"], before_snapshot_sha256=snapshot_hash,
        candidate_id=candidate["id"], request=result["request"], verification=result["forwarding_verification"]["hash"],
        **({"coverage": coverage, "profile": lab[1]["sha256"]} if coverage else {}),
        endpoint_context=lab[1]["context_sha256"] if lab else None))
    response = dict(result, confirmation=confirmation, before_job=before["id"], before_snapshot_sha256=snapshot_hash,
        **({"observation_sha256": coverage} if coverage else {}), executable=False, candidate_id=candidate["id"])
    return (response, lab[1] if lab else None) if with_probe_reference else response
