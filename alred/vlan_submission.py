"""Pin a reviewed allocation to an existing plan, without device access."""

import json

from .allocation_overlay import MARKER, validate_intent, _marker
from .operation import OperationLock, atomic_write_bytes, load_operation_metadata
from .resource_allocation import fail


def attach(
    service,
    workspace,
    candidate,
    observed,
    *,
    request_id,
    actor,
    reason,
    document,
    roles=None,
    early_id=None,
):
    """Durable pending -> marker -> submitted -> bound; safe to retry each step.

    The caller verifies immutable plan artifacts and authorization. This function
    owns the Operation lock and validates the exact resource footprint again.
    """
    from .vlan_allocation import validate_candidate

    validate_candidate(candidate)
    path = workspace.operation_root.resolve()
    if not path.is_relative_to(service.project.root) or any(
        p.is_symlink()
        for p in [workspace.operation_root, *workspace.operation_root.parents]
    ):
        fail(
            "計画は同じ Project 内の通常ディレクトリに保存してください。",
            "ALLOCATION_STORAGE",
        )
    plan_hash = validate_intent(candidate, document, candidate["fabric_id"])
    with OperationLock(workspace, "vlan-submission"):
        meta = load_operation_metadata(path)["spec"]
        if (
            meta["workflow_state"] not in {None, "planned", "plan_ready"}
            or meta["lifecycle"] == "cancelled"
        ):
            fail("未承認・未投入の計画だけ申請できます。", "ALLOCATION_STATE")
        previous = _marker(workspace)
        if previous and previous["status"] == "cancelled":
            fail("取消済みの予約計画は再申請できません。", "ALLOCATION_STATE")
        state = service.ledger.snapshot()
        from .allocation_vlan import authorize
        from .resource_allocation import effective_settings

        if roles is not None:
            authorize(
                effective_settings(state, candidate["fabric_id"]), candidate, roles
            )
        old = state.get("allocation_submissions", {}).get(request_id)
        if previous and (
            not old or previous["reservation_id"] != old["reservation_id"]
        ):
            fail("計画は別の予約に関連付けられています。", "ALLOCATION_CONFLICT")
        if early_id:
            early = service.ledger._row(state, early_id)
            if validate_intent(early, document, candidate["fabric_id"]) != plan_hash:
                fail("先行予約と計画の対象・番号が異なります。", "ALLOCATION_CONFLICT")
            entry = service.submit_early(
                early_id,
                expected_revision=state["revision"],
                request_id=request_id,
                plan_ref=str(path),
                plan_hash=plan_hash,
                actor=actor,
                reason=reason,
                roles=roles,
            )
        else:
            entry = service.begin_submission(
                candidate,
                observed,
                request_id=request_id,
                plan_ref=str(path),
                plan_hash=plan_hash,
                actor=actor,
                reason=reason,
                roles=roles,
            )
        marker = dict(
            schema_version=1,
            project_root=str(service.project.root),
            project_id=service.ledger.project_id,
            reservation_id=entry["reservation_id"],
            operation_ref=str(path),
            operations_root=str(workspace.operations_root.resolve()),
            change_id=workspace.change_id,
            plan_hash=plan_hash,
            actor=actor,
            status="bound",
        )
        atomic_write_bytes(path, path / MARKER, json.dumps(marker).encode())
        service.confirm_submission(
            request_id, actor=actor, plan_ref=str(path), plan_hash=plan_hash
        )
        state = service.ledger.snapshot()
        row = service.ledger._row(state, entry["reservation_id"])
        if row["state"] == "reserved":
            row = service.ledger.bind(
                row["id"], str(path), plan_hash, state["revision"], actor=actor
            )["reservation"]
        elif (
            row["state"] != "bound"
            or row["operation_ref"] != str(path)
            or row["plan_hash"] != plan_hash
        ):
            fail("予約の関連が変更されています。", "ALLOCATION_STATE")
        return dict(id=row["id"], owner=row["actor"], actor=actor, plan_hash=plan_hash)
