"""Read-only allocation references on desired candidates, not Operation bindings."""

from .allocation_overlay import validate_intent
from .desired_state import effective, fail, omit_rendered_defaults
from .resource_allocation import AllocationError
from .schema import DocumentValidationError
from .overlay_render import OverlayRenderError


def expands_allocation(candidate):
    """Metadata edits/removals retain existing reservations, never free them.

    Only unchanged per-device number/address footprints can bypass a new
    reservation. New placements, VRFs, numbers and addresses require coverage.
    The renderer and pinned Before independently verify ownership/dependencies.
    """

    def footprint(item):
        svi = item.get("svi") or {}
        return (
            item.get("vni"),
            item.get("vlan"),
            item.get("vrf"),
            tuple(sorted(svi.get("ipv4_addresses", []))),
            tuple(sorted(svi.get("ipv6_addresses", []))),
        )

    for change in candidate["changes"]:
        # A leak references resources already deployed in the participating VRFs.
        if change.get("kind") == "route_leaks":
            continue
        old, new = change["before"], change["after"]
        for host in (new or {}).get("targets", {}).get("devices", {}):
            if not old or host not in old["targets"]["devices"]:
                return True
            if footprint(effective(old, host)) != footprint(effective(new, host)):
                return True
    return False


def reservation_id(state, candidate):
    direct = candidate.get("allocation_id")
    binding = state.get("desired_allocation_bindings", {}).get(candidate["id"])
    if binding:
        if binding["candidate_hash"] != candidate["candidate_hash"] or (direct and direct != binding["allocation_id"]):
            fail("候補と割当申請の関連が一致しません。", "DESIRED_CONFLICT")
        return binding["allocation_id"]
    return direct


def require_coverage(service, state, candidate):
    from .removal_holds import blocks_changes
    if blocks_changes(state, candidate["changes"], service.fabric):
        fail("停止機器の撤去後保護と重複しています。", "DESIRED_CONFLICT")
    managed = service.fabric in state.get("vlan_policies", {}) or service.fabric in state["settings"] or any(
        row.get("fabric_id") == service.fabric for row in state["reservations"]
    )
    if managed and not reservation_id(state, candidate) and expands_allocation(candidate):
        fail(
            "番号・アドレス・配置を増やす変更は対応する割当予約が必要です。",
            "DESIRED_INCOMPLETE",
        )


def allocation_document(candidate):
    spec = dict(device_groups={}, l2vnis=[], l3vnis=[])
    for change in candidate["changes"]:
        if (
            change["kind"] not in spec
            or change["before"] is not None
            or not change["after"]
        ):
            fail(
                "割当予約の参照は新規 L2／L3 候補で使用してください。",
                "DESIRED_CONFLICT",
            )
        resource = change["after"]
        for host in resource["targets"]["devices"]:
            row = effective(resource, host)
            omit_rendered_defaults(row)
            if "vlan" in row:
                row["default_vlan"] = row.pop("vlan")
            row["targets"] = {"devices": {host: {}}}
            spec[change["kind"]].append(row)
    return dict(
        api_version="alred/v1",
        kind="OverlayChangeSet",
        metadata=dict(change_id="desired-reservation", source="declared"),
        spec=spec,
    )


def validate_reservation(service, state, candidate, actor):
    """Caller holds the same allocation transaction used to save the candidate."""
    try:
        row = service.allocation._row(state, reservation_id(state, candidate))
        if row.get("submission_ref"):
            entry = state.get("allocation_submissions", {}).get(row["submission_ref"])
            binding = state.get("desired_allocation_bindings", {}).get(candidate["id"])
            if not entry or entry["state"] != "submitted" or not binding or binding["submission"] != entry["id"]:
                fail("割当申請の関連確定を確認してください。", "DESIRED_CONFLICT")
        if row["state"] != "reserved" or row["actor"] != actor:
            fail(
                "本人の未使用の割当予約が必要です。解除・計画使用状態を確認してください。",
                "DESIRED_CONFLICT",
            )
        if row.get("desired_extension"):
            from .desired_extension import validate

            validate(row, candidate, service.fabric)
        else:
            validate_intent(row, allocation_document(candidate), service.fabric)
    except (AllocationError, DocumentValidationError, OverlayRenderError) as exc:
        fail(str(exc), "DESIRED_CONFLICT")
    return row
