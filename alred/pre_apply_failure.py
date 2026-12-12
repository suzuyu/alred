"""Conservative proof that a completed apply failed before sending commands."""

import json

from .approval import ApprovalError, calculate_approval_artifact_hashes
from .schema import DocumentValidationError, validate_document


def never_sent(workspace):
    root = workspace.operation_root
    # Missing/partial evidence is not proof of no mutation. A prior rollback or
    # mutation-start receipt also prevents treating this as an unused plan.
    if any(
        (root / name).exists() or (root / name).is_symlink()
        for name in (
            "approval/execution-start.json",
            "approval/execution-starts",
            "rollback/execution.json",
            "apply/save-execution.json",
        )
    ):
        return False

    def read(name):
        path = root / name
        if (
            any(p.is_symlink() for p in (path, *path.parents))
            or path.stat().st_size > 4 * 1024**2
        ):
            raise ValueError("unsafe evidence")
        return json.loads(path.read_text())

    try:
        execution = read("apply/execution.json")
        validate_document(execution, kind="OverlayConfigExecution")
        plan, rollback = (
            read("plan/execution-plan.json"),
            read("plan/rollback-plan.json"),
        )
        hashes = calculate_approval_artifact_hashes(workspace, plan, rollback)
        metadata, status = execution["metadata"], execution["status"]
        return (
            metadata["change_id"] == workspace.change_id
            and metadata["mode"] == "apply"
            and execution["spec"]["execution_plan_sha256"] == hashes["execution_plan"]
            and execution["spec"]["rollback_plan_sha256"] == hashes["rollback_plan"]
            and status["result"] in {"APPLY_FAILED", "DEVICE_STATE_UNKNOWN"}
            and bool(status["devices"])
            and set(status["devices"])
            == {
                host
                for host, item in plan["devices"].items()
                if item["status"] == "PLANNED"
            }
            and isinstance(status["first_failure"], dict)
            and (
                status["first_failure"].get("stage") == "connect"
                or (
                    status["first_failure"].get("stage") == "command"
                    and str(status["first_failure"].get("message", "")).startswith(
                        "precheck failed:"
                    )
                )
            )
            and all(not device["commands"] for device in status["devices"].values())
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        DocumentValidationError,
        ApprovalError,
    ):
        return False
