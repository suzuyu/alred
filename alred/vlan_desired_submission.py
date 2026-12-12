"""Attach request-time claims to an immutable desired candidate externally."""

from .desired_store import DesiredStore
from .desired_work import DesiredWork
from .desired_allocation import allocation_document
from .allocation_overlay import validate_intent
from .desired_extension import validate
from .operation import OperationLock, load_operation_metadata
from .resource_allocation import fail
from .allocation_vlan import authorize
from .resource_allocation import effective_settings


def attach(
    service,
    workspace,
    allocation,
    observed,
    *,
    candidate_id,
    request_id,
    actor,
    reason,
    roles=None,
):
    from .vlan_allocation import validate_candidate

    validate_candidate(allocation)
    store = DesiredStore(service.project, allocation["fabric_id"])
    candidate = store.candidate(candidate_id)
    if candidate["actor"] != actor:
        fail("候補の作成者が申請してください。", "ALLOCATION_FORBIDDEN")
    if allocation.get("desired_extension"):
        validate(allocation, candidate, store.fabric)
    else:
        validate_intent(allocation, allocation_document(candidate), store.fabric)
    path = workspace.operation_root.resolve()
    if not path.is_relative_to(service.project.root) or any(
        p.is_symlink()
        for p in [workspace.operation_root, *workspace.operation_root.parents]
    ):
        fail("同じ Project の計画を指定してください。", "ALLOCATION_STORAGE")
    operation = str(path)
    with OperationLock(workspace, "desired-vlan-submission"):
        meta = load_operation_metadata(path)["spec"]
        work = DesiredWork(store).get(operation)
        if (
            meta["lifecycle"] == "cancelled"
            or meta["workflow_state"] not in {None, "planned", "plan_ready"}
            or not work
            or work["state"] != "prepared"
            or work["candidate"] != candidate_id
            or work["candidate_hash"] != candidate["candidate_hash"]
        ):
            fail("未投入の固定済み候補・計画を確認してください。", "ALLOCATION_STATE")
        plan_hash = work["artifacts"]["execution_plan"].removeprefix("sha256:")
        with service.ledger.read_snapshot() as (_, state):
            if roles is not None:
                authorize(effective_settings(state, store.fabric), allocation, roles)
            previous = state.get("desired_allocation_bindings", {}).get(candidate_id)
            if previous and (
                previous["operation"] != operation
                or previous["submission"] != request_id
            ):
                fail("候補は別の申請で使用中です。", "ALLOCATION_CONFLICT")
        entry = service.begin_submission(
            allocation,
            observed,
            request_id=request_id,
            plan_ref=operation,
            plan_hash=plan_hash,
            actor=actor,
            reason=reason,
            roles=roles,
        )
        binding = dict(
            candidate_hash=candidate["candidate_hash"],
            allocation_id=entry["reservation_id"],
            operation=operation,
            plan_hash=plan_hash,
            submission=request_id,
        )
        # Candidate/hash never changes. A crash leaves protected claims; retry
        # repairs this separate relation before exposing an approved plan.
        with service.ledger._db(write=True) as (db, state):
            bindings = state.setdefault("desired_allocation_bindings", {})
            if candidate_id in bindings and bindings[candidate_id] != binding:
                fail("候補は別の申請で使用中です。", "ALLOCATION_CONFLICT")
            if candidate_id not in bindings:
                bindings[candidate_id] = binding
                service.commit(
                    db, state, actor, "submission.desired", reason, candidate_id
                )
        service.confirm_submission(
            request_id, actor=actor, plan_ref=operation, plan_hash=plan_hash
        )
        return dict(
            id=entry["reservation_id"],
            owner=actor,
            actor=actor,
            plan_hash=plan_hash,
            desired_candidate_id=candidate_id,
        )


def publish_intents(state, candidate, reservation):
    """Called in the desired revision transaction; no inference from VLAN values."""
    if "vlan_policy" not in reservation:
        return
    intents = state.setdefault("vlan_intents", {})
    for change in candidate["changes"]:
        row = change.get("after")
        if change["kind"] != "l2vnis" or not row:
            continue
        matching = [
            i for i, s in enumerate(reservation["segments"]) if s["l2vni"] == row["vni"]
        ]
        if not matching:
            continue
        claims = reservation.get(
            "vlan_resolved_claims",
            [c for c in reservation["vlan_claims"] if c.get("segment", 0) in matching],
        )
        from .desired_state import effective

        intents[row["id"]] = dict(
            resource=row["id"],
            fabric=reservation["fabric_id"],
            vni=row["vni"],
            selection={
                k: v
                for k, v in reservation["selection"].items()
                if k not in {"fixed", "vnis"}
            },
            policy_hash=reservation["vlan_policy"]["hash"],
            claims=claims,
            assignments={
                h: effective(row, h)["vlan"] for h in row["targets"]["devices"]
            },
            actor=candidate["actor"],
            reason="申請した VLAN 方針と希望配置の採用",
            source_hash=reservation["source_hash"],
        )
