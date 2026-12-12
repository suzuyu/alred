"""Distinguish a completed rollback from a failed WebUI publication."""

from datetime import datetime
import json
from pathlib import Path

from ..operation import (
    OperationError,
    OperationLock,
    load_operation_metadata,
    open_operation_workspace,
)
from ..schema import canonical_sha256, source_sha256, validate_document
from .config import WebUIError, read_private


class RollbackPublicationError(WebUIError):
    def __init__(self):
        super().__init__(
            "WEBUI_ROLLBACK_PUBLICATION",
            "切り戻しは送信完了です。成果物の公開に失敗しました。切り戻し後の正常性確認を実施してください。",
            409,
        )


def completed_rollback_publication(jobs, row):
    """Prove a finished rollback for this job before classifying publication failure."""

    payload = json.loads(row["payload"])
    if (
        row["error"] != "WEBUI_JOB_RESULT"
        or row["result"]
        or payload.get("kind") != "managed-change"
        or payload.get("action") != "rollback"
        or payload.get("mutation") is not True
    ):
        return False
    try:
        ws = open_operation_workspace(payload["operation_root"], payload["change_id"])
        root = ws.operation_root
        job = jobs.folder(row["id"], payload)

        def document(path):
            if any(p.is_symlink() for p in path.parents):
                raise ValueError("symlink in evidence path")
            return json.loads(
                read_private(path, maximum=64 * 1024**2, single_link=True)
            )

        with OperationLock(ws, "web-rollback-publication-review"):
            attempt = document(job / "attempt/attempt.json")
            pending = "ROLLED_BACK_PENDING_HEALTH"
            if (
                attempt.get("status") != pending
                or attempt.get("action") != "rollback"
                or attempt.get("change_id") != ws.change_id
                or load_operation_metadata(root)["spec"]["workflow_state"]
                != "rolled_back"
            ):
                return False
            execution = document(root / "rollback/execution.json")
            validate_document(execution, kind="OverlayConfigExecution")
            meta, spec, status = (
                execution["metadata"],
                execution["spec"],
                execution["status"],
            )
            approval_path = root / "approval/approval-record.json"
            approval = document(approval_path)
            if (
                meta["change_id"] != ws.change_id
                or meta["mode"] != "rollback"
                or not row["created"] - 1
                <= datetime.fromisoformat(meta["started_at"]).timestamp()
                <= datetime.fromisoformat(meta["completed_at"]).timestamp()
                <= row["updated"] + 1
                or status["result"] != pending
                or status["first_failure"] is not None
                or source_sha256(approval_path)
                != "sha256:" + payload["approval_sha256"]
                or approval["approval_id"] != spec["approval_id"]
                or approval["change_id"] != ws.change_id
            ):
                return False
            plans = {
                name: document(root / "plan" / (name + "-plan.json"))
                for name in ("execution", "rollback")
            }
            for kind, plan in plans.items():
                name = kind + "_plan"
                if (
                    canonical_sha256(plan) != approval["artifacts"][name]
                    or spec[name + "_sha256"] != approval["artifacts"][name]
                ):
                    return False
            hosts = {h["hostname"] for h in payload["rows"]} - set(
                payload.get("dependency_hosts", [])
            )
            if (
                not hosts
                or set(plans["rollback"]["devices"]) != hosts
                or set(status["devices"]) != hosts
            ):
                return False
            for host, device in status["devices"].items():
                pinned = plans["rollback"]["devices"][host]
                path = root / pinned["rollback_config"]
                if (
                    not path.resolve().is_relative_to(root)
                    or any(p.is_symlink() for p in (path, *path.parents))
                    or Path(device["config_path"]) != path
                    or device["status"] not in {"SUCCESS", "NO_CHANGE"}
                    or (device["status"] == "NO_CHANGE" and device["commands"])
                    or source_sha256(path) != device["config_sha256"]
                    or device["config_sha256"] != pinned["rollback_sha256"]
                ):
                    return False
            return True
    except (OSError, ValueError, TypeError, KeyError, OperationError, WebUIError):
        return False
