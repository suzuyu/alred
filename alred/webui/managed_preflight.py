"""Distinguish verified pre-connection failures from uncertain device writes."""

import json

from ..operation import OperationLock, OperationError, load_operation_metadata
from ..runtime_locks import alive
from .config import WebUIError, read_private


class ManagedPreflightError(WebUIError):
    """Raised only before managed connection preparation or executor entry."""


def recover(jobs, token, ident, body, ip):
    from .overlay_operations import OverlayOperations
    from .project_inventory import ProjectInventory

    def reject():
        raise WebUIError(
            "WEBUI_MANAGED_PREFLIGHT",
            "接続前の停止を証明できません。worker・コンソール・投入記録を確認してください。結果不明の保留は解除していません。",
            409,
        )

    def operation(db, actor):
        _, row = jobs.access(db, token, ident, stopping=True)
        payload = json.loads(row["payload"])
        if (
            row["state"] != "unknown"
            or row["error"] != "WEBUI_PROJECT_PATH"
            or row["result"]
            or payload.get("kind") != "managed-change"
            or payload.get("action") != "apply"
            or not row["worker"]
            or alive(json.loads(row["worker"])) is not False
            or not jobs.permitted(db, actor["user_id"], payload)
        ):
            reject()
        if db.execute(
            "SELECT 1 FROM jobs WHERE id<>? AND json_extract(payload,'$.plan_job')=? AND state IN ('queued','running','cancel_requested','unknown')",
            (ident, payload["plan_job"]),
        ).fetchone():
            reject()
        service = OverlayOperations(ProjectInventory(jobs.iam, jobs), jobs)
        try:
            _, source, result, workspace = service.resolve(
                db, actor, payload["plan_job"]
            )
            service.pinned(payload["plan_job"], source, result, workspace)
        except OperationError as exc:
            raise WebUIError(
                "WEBUI_MANAGED_PREFLIGHT",
                "固定計画を確認できません。結果不明の保留は解除していません。",
                409,
            ) from exc
        if (
            str(workspace.operations_root) != payload["operation_root"]
            or workspace.change_id != payload["change_id"]
        ):
            reject()
        try:
            with OperationLock(workspace, "web-managed-preflight-recovery"):
                folder = jobs.folder(ident, payload)
                # Old affected workers created an empty journal, then failed
                # registry validation. Any other artifact is insufficient proof.
                if (
                    folder.is_symlink()
                    or {p.name for p in folder.iterdir()} != {"events.jsonl"}
                    or read_private(
                        folder / "events.jsonl", maximum=1, single_link=True
                    )
                    != b""
                ):
                    reject()
                if (
                    load_operation_metadata(workspace.operation_root)["spec"][
                        "workflow_state"
                    ]
                    != "approved"
                ):
                    reject()
                for name in ("apply", "rollback"):
                    path = workspace.operation_root / name
                    if path.is_symlink() or (
                        path.exists() and (not path.is_dir() or any(path.iterdir()))
                    ):
                        reject()
                result = {
                    "managed_preflight": {
                        "not_started": True,
                        "previous_state": row["state"],
                        "previous_error": row["error"],
                    }
                }
                jobs.transition(
                    db,
                    row,
                    "failed",
                    actor=actor["user_id"],
                    error=row["error"],
                    result=result,
                )
        except (OSError, OperationError, WebUIError) as exc:
            raise WebUIError(
                "WEBUI_MANAGED_PREFLIGHT",
                "保存先・実行中の処理を確認できません。結果不明の保留は解除していません。",
                409,
            ) from exc
        return {"id": ident, "state": "failed"}, {
            "job": ident,
            "previous_state": "unknown",
            "error": row["error"],
            "not_started": True,
        }

    return jobs.store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "overlay.preflight.recover",
        operation,
    )
