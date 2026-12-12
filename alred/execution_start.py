"""Immutable approval-start proof. Time expiry never grants a new operation."""

import json
from datetime import datetime
from pathlib import Path

from .collection_catalog import encoded, sha
from .operation import atomic_write_bytes, load_operation_metadata

CONTINUING = {
    "apply_running",
    "apply_completed",
    "after_running",
    "after_completed",
    "rollback_required",
    "rollback_running",
    "rolled_back",
    "rollback_health_failed",
    "rolled_back_and_verified",
    "save_running",
    "save_failed",
}


def proof_path(root, record):
    root = Path(root)
    if record.get("purpose") == "rollback_only":
        return (
            root
            / "approval/execution-starts"
            / ("recovery-" + sha(encoded(record)) + ".json")
        )
    return root / "approval/execution-start.json"


def started_at(root, record, artifacts):
    from .approval import ApprovalError

    root = Path(root)
    path = proof_path(root, record)
    if not path.exists():
        return None
    if (
        any(p.is_symlink() for p in [path, *path.parents])
        or path.stat().st_size > 1024**2
    ):
        raise ApprovalError("invalid execution start proof")
    try:
        proof = json.loads(path.read_bytes())
    except (ValueError, UnicodeError) as exc:
        raise ApprovalError("invalid execution start proof") from exc
    if not isinstance(proof, dict):
        raise ApprovalError("invalid execution start proof")
    digest = proof.pop("sha256", None)
    if (
        digest != sha(encoded(proof))
        or proof.get("schema_version") != 1
        or proof.get("change_id") != record["change_id"]
        or proof.get("approval_sha256") != sha(encoded(record))
        or proof.get("artifacts") != dict(artifacts)
    ):
        raise ApprovalError("execution start proof does not match approval")
    state = load_operation_metadata(root)["spec"]["workflow_state"]
    if state not in CONTINUING:
        return None
    try:
        timestamp = datetime.fromisoformat(proof["started_at"])
        if timestamp.tzinfo is None:
            raise ValueError("timezone missing")
    except (KeyError, TypeError, ValueError) as exc:
        raise ApprovalError("invalid execution start timestamp") from exc
    if (
        not datetime.fromisoformat(record["approved_at"])
        <= timestamp
        < datetime.fromisoformat(record["expires_at"])
    ):
        raise ApprovalError("execution did not start within approval lifetime")
    return timestamp


def event(workspace, approval, artifacts, now, downstream):
    def emit(host, kind, item):
        from .approval import validate_approval

        command = str(item.get("command", "")).strip().lower()
        if kind in {"command_started", "save_started"} and not command.startswith(
            "show "
        ):
            current = now()
            validate_approval(
                approval,
                expected_change_id=workspace.change_id,
                expected_artifacts=artifacts,
                now=current,
                operation_root=workspace.operation_root,
            )
            path = proof_path(workspace.operation_root, approval)
            # Entering or leaving configuration mode still validates approval,
            # but cannot prove that any configuration change was dispatched.
            if (
                command not in {"configure terminal", "conf t", "end", "exit"}
                and not path.exists()
            ):
                proof = dict(
                    schema_version=1,
                    change_id=workspace.change_id,
                    approval_sha256=sha(encoded(approval)),
                    artifacts=dict(artifacts),
                    started_at=current.isoformat(),
                    approver=approval["approver"],
                    constraints=approval["constraints"],
                )
                proof["sha256"] = sha(encoded(proof))
                atomic_write_bytes(workspace.operation_root, path, encoded(proof))
        if downstream:
            downstream(host, kind, item)

    return emit
