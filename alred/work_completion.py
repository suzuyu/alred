"""Explicit successful apply closure without saving startup-config."""

import json
from datetime import datetime
from .operation import (
    atomic_write_bytes,
    transition_workflow,
    load_operation_metadata,
    OperationStateError,
)
from .collection_catalog import encoded, sha
from .after_health_review import review, require_acceptance


def complete_without_save(
    workspace, *, actor, reason, now: datetime, lock, allow_warn=False, lab_proof=None
):
    lock.assert_held()
    state = load_operation_metadata(workspace.operation_root)["spec"]["workflow_state"]
    path = workspace.operation_root / "work-completion.json"
    if state == "completed" and path.exists():
        record = json.loads(path.read_bytes())
        from .lab_rs_completion import retained_after_proof
        value = review(workspace, enforce_state=False, lab_proof=retained_after_proof(workspace, record))
        digest = record.pop("sha256", None)
        if (
            digest != sha(encoded(record))
            or record.get("saved") is not False
            or record.get("actor") != actor
            or record.get("review_confirmation") != value["confirmation"]
        ):
            raise OperationStateError("保存せず終了した証跡の一致を確認できません。")
        return dict(record, sha256=digest)
    if state not in {"after_completed", "rollback_required"}:
        raise OperationStateError(
            "正常性確認と差分確認を完了してから保存せず終了してください。"
        )
    from .lab_src_foundation import requires_stage_assessment
    if state != "after_completed" and requires_stage_assessment(workspace):
        raise OperationStateError("この工程で保存せず終了するには After の工程照合の完了が必要です。")
    from .lab_rs_completion import require_closure_evidence
    require_closure_evidence(workspace.operation_root, lab_proof)
    value = review(workspace, lab_proof=lab_proof)
    if value["blocking"] or (lab_proof is not None and value["continuation_only"]):
        raise OperationStateError("設定不一致・不明・証跡不足を解消してください。")
    if lab_proof is None and not value["all_pass"] and not (
        allow_warn and value["health"]["result"] == "WARN"
    ):
        require_acceptance(workspace)
    path = workspace.operation_root / "work-completion.json"
    record = dict(
        schema_version=1,
        change_id=workspace.change_id,
        actor=actor,
        reason=reason,
        closed_at=now.isoformat(),
        saved=False,
        health_result=value["health"]["result"],
        review_confirmation=value["confirmation"],
    )
    if lab_proof is not None:
        from .lab_src_foundation import ARTIFACT, RULES
        key = ARTIFACT if lab_proof.get("rule") in RULES else "ds05a_planned_rs"
        record[key] = value["artifacts"][key]
    record["sha256"] = sha(encoded(record))
    atomic_write_bytes(workspace.operation_root, path, encoded(record))
    transition_workflow(
        workspace, "completed", lock=lock, now=now, reason="completed_without_save"
    )
    return record


def verified_unsaved_completion(work):
    """Verify the closure, the unchanged review and absence of any later save or rollback."""
    from . import after_health_review
    root = work.operation_root
    record = after_health_review.read(root, "work-completion.json")
    digest = record.pop("sha256", None)
    if (
        load_operation_metadata(root)["spec"]["workflow_state"] != "completed"
        or record.get("change_id") != work.change_id
        or record.get("saved") is not False
        or sha(encoded(record)) != digest
        or any(
            (root / p).exists()
            for p in ("apply/save-execution.json", "rollback/save-execution.json", "rollback/execution.json")
        )
    ):
        raise ValueError("準備工程の「保存せず終了」の確定記録を確認してください。")
    from .lab_rs_completion import retained_after_proof
    checked = after_health_review.review(work, enforce_state=False, lab_proof=retained_after_proof(work, record))
    if checked["blocking"] or record["review_confirmation"] != checked["confirmation"]:
        raise ValueError("準備工程の終了後に After の根拠が変わっています。")
    return dict(
        change_id=work.change_id,
        closed_at=record["closed_at"],
        sha256=digest,
        after_sha256=checked["artifacts"]["after"],
    )

