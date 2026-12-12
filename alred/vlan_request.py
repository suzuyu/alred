"""Strict standalone YAML adapter for fixed-VNI VLAN allocation previews."""

from .schema import validate_document, DocumentValidationError
from .resource_allocation import fail
from .desired_store import DesiredStore
from .desired_state import effective
from .vlan_placement import extension_preview


def preview(service, document, observed, *, roles=None):
    try:
        validate_document(document, kind="VlanAllocationRequest")
    except DocumentValidationError as exc:
        fail(str(exc))
    meta, spec = document["metadata"], document["spec"]
    state = service.ledger.snapshot()
    policy = state.get("vlan_policies", {}).get(meta["fabric"])
    if (
        meta["project"] != service.ledger.project_id
        or not policy
        or meta["policy_revision"] != policy["revision"]
        or meta["allocation_revision"] != state["revision"]
    ):
        fail("Project・方針・割当 revision が変わりました。", "ALLOCATION_STALE")
    store = DesiredStore(service.project, meta["fabric"])
    targets = spec["targets"]["devices"]
    selected = {
        k: spec[k]
        for k in ("mode", "group_policies", "shared_rule", "pool")
        if k in spec
    }
    candidate = None
    if "candidate_id" in spec:
        candidate = store.candidate(spec["candidate_id"])
        if candidate["candidate_hash"].removeprefix("sha256:") != spec[
            "candidate_hash"
        ].removeprefix("sha256:"):
            fail("候補 hash が一致しません。", "ALLOCATION_STALE")
        if (
            candidate["document"]["metadata"]["revision"]
            != store.export()["metadata"]["revision"]
        ):
            fail("希望 revision が変わりました。", "ALLOCATION_STALE")
    elif store.export()["metadata"]["revision"] != spec["desired_revision"]:
        fail("希望 revision が変わりました。", "ALLOCATION_STALE")
    if spec["action"] == "extend":
        if candidate is None:
            fail("配置追加は保存した候補 ID と hash を指定してください。")
        prior = service.ledger._row(state, spec["allocation_id"])
        if (
            state["revision"] != spec["allocation_revision"]
            or prior["state"] != "used"
            or not any(s["l2vni"] == spec["resource"]["vni"] for s in prior["segments"])
        ):
            fail(
                "追加元の使用中予約と revision を確認してください。", "ALLOCATION_STALE"
            )
        result = extension_preview(
            service, meta["fabric"], candidate["id"], observed, roles=roles
        )
        c = result["candidate"]
        if (
            sorted(targets) != c["request"]["targets"]
            or c["segments"][0]["l2vni"] != spec["resource"]["vni"]
        ):
            fail("配置追加候補と対象・VNI が一致しません。")
        if any(c["selection"].get(k) != v for k, v in selected.items()):
            fail("継続方針と要求の方式が一致しません。")
        if "requested_vlan" in spec and any(
            v != spec["requested_vlan"]
            for v in c["segments"][0]["vlan_assignments"].values()
        ):
            fail("要求 VLAN と既存番号が一致しません。")
        return result
    selected["vnis"] = [spec["resource"]["vni"]]
    if "requested_vlan" in spec:
        selected["fixed"] = [{h: spec["requested_vlan"] for h in targets}]
    if candidate:
        rows = [
            c
            for c in candidate["changes"]
            if c["kind"] == "l2vnis"
            and c.get("after", {}).get("vni") == spec["resource"]["vni"]
        ]
        if (
            len(rows) != 1
            or rows[0]["before"]
            or set(rows[0]["after"]["targets"]["devices"]) != set(targets)
        ):
            fail("新規 L2 セグメントの候補・対象を確認してください。")
        values = {h: effective(rows[0]["after"], h)["vlan"] for h in targets}
        if "fixed" in selected and selected["fixed"] != [values]:
            fail("要求 VLAN と候補が一致しません。")
        selected["fixed"] = [values]
        if any(effective(rows[0]["after"], h).get("svi") for h in targets):
            fail("Gateway を含む候補は VNI/VLAN/IP 一括候補の要求を使用してください。")
    return service.preview(
        dict(fabric_id=meta["fabric"], targets=targets, count=1),
        observed,
        selection=selected,
        roles=roles,
    )
