"""Authenticated review and reauthentication adapter for the shared After gate."""

from datetime import datetime, timezone
import difflib
import json

from .. import after_health_review as common
from ..operation import OperationLock, OperationError
from ..schema import DocumentValidationError
from ..qualification import QualificationError
from ..desired_state import DesiredError
from ..secret_scan import sanitize_text, scan_text
from .config import WebUIError
from .iam import roles_for
from .role_policy import permits
from .overlay_operations import OverlayOperations


def failure(exc):
    return WebUIError(
        "WEBUI_AFTER_REVIEW",
        "After の証跡・判定を確認できません。正常性確認を完了してから結果を更新してください。",
        409,
    )


def authorize_read(ops, db, actor, payload):
    scopes, grants = ops.jobs.iam._graph(db, actor["user_id"])
    if not all(
        any(
            s in scopes
            and permits(
                db, payload["project"], roles_for(scopes, grants, s), "secret_read"
            )
            for s in group
        )
        for group in payload["required_scopes"] + payload.get("observation_scopes", [])
    ):
        raise WebUIError(
            "WEBUI_IAM_FORBIDDEN",
            "判定根拠・Config 差分の確認には全対象の機密情報閲覧権限が必要です。",
            403,
        )


def idle(db, ident):
    if db.execute(
        "SELECT id FROM jobs WHERE json_extract(payload,'$.plan_job')=? AND state IN ('queued','running','cancel_requested','unknown')",
        (ident,),
    ).fetchone():
        raise WebUIError(
            "WEBUI_AFTER_REVIEW",
            "同じ計画の工程が実行中または結果不明です。完了・状態確認後に再確認してください。",
            409,
        )


def validate_actor(ops, db, row, payload, record):
    actor = db.execute("SELECT * FROM users WHERE id=?", (record["actor"],)).fetchone()
    if not actor or ops.store.account_info(actor)["statuses"] != ["active"]:
        raise WebUIError(
            "WEBUI_AFTER_REVIEW", "正常性確認の受入者が有効ではありません。", 409
        )
    ops.authorized_accept(db, {"user_id": actor["id"]}, row, payload)


def validate_for_save(ops, db, row, payload, workspace):
    record = common.require_acceptance(workspace, enforce_state=False)
    if not receipt_matches(db, row["id"], record):
        raise WebUIError(
            "WEBUI_AFTER_REVIEW",
            "After 受入の監査記録が未確定です。元の受入者が再認証して照合してください。",
            409,
        )
    validate_actor(ops, db, row, payload, record)
    return record


def receipt_key(ident, record):
    prefix = "rollback-route-observation-acceptance:" if record.get("kind") == "RollbackRouteObservationAcceptance" else "after-health-acceptance:"
    return prefix + ident + ":" + record["confirmation"]


def receipt_matches(db, ident, record):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", (receipt_key(ident, record),)
    ).fetchone()
    return row is not None and json.loads(row[0]) == record


def safe_config(text):
    clean, _ = sanitize_text(
        text,
        artifact_id="after-review",
        path="running-config",
        platform="nxos",
        content_type="running-config",
    )
    findings = scan_text(
        clean,
        artifact_id="after-review",
        path="running-config",
        platform="nxos",
        content_type="running-config",
    )
    hidden = {f.line for f in findings}
    return "\n".join(
        "[REDACTED]" if n in hidden else line
        for n, line in enumerate(clean.splitlines(), 1)
    )


def public(value):
    # Evidence paths and Config contents remain behind the dedicated read gate.
    for group in ("health", "overlay"):
        value[group]["checks"] = [
            {
                k: c[k]
                for k in (
                    "host",
                    "check_id",
                    "resource",
                    "result",
                    "classification",
                    "message",
                )
                if k in c
            }
            | {
                "commands": sorted(
                    {e.get("command", "") for e in c.get("evidence", [])}
                )
            }
            for c in value[group]["checks"]
        ]
    value["vni"] = dict(
        summary=value["vni"].get("summary", {}),
        changes=[
            {
                k: c.get(k)
                for k in (
                    "device",
                    "vni",
                    "vrf",
                    "field",
                    "change_type",
                    "status",
                    "before",
                    "after",
                )
            }
            for c in value["vni"].get("changes", [])
        ],
    )
    for config in value.get("configs", []):
        before = safe_config("\n".join(config.pop("before"))).splitlines()
        after = safe_config("\n".join(config.pop("after"))).splitlines()
        config["diff"] = "\n".join(
            difflib.unified_diff(
                before,
                after,
                fromfile=config["host"] + "/before",
                tofile=config["host"] + "/after",
                lineterm="",
            )
        )
        config["truncated"] = len(config["diff"]) > 200000
        config["diff"] = config["diff"][:200000]
    return value


def _stage_review(workspace):
    from ..lab_src_foundation import current_proof, requires_stage_assessment
    from ..schema import canonical_sha256
    import re

    root = workspace.operation_root
    if not requires_stage_assessment(workspace):
        from ..lab_route_closure import after_proof
        proof = after_proof(workspace)
        value = common.review(workspace, configs=True, lab_proof=proof)
        if proof is not None:
            value["stage_assessment"] = dict(result="MATCH", reason="ルートリークの独立観測と工程承認を照合しました。")
            value["eligible"] = False
        return value
    current = common.read(root, "health/after-retries/current.json")
    ident = current["attempt_id"]
    if not re.fullmatch(r"after-[a-f0-9]{24}", ident):
        raise failure(None)
    decision = common.read(root, f"health/after-retries/{ident}/stage-assessment.json")
    if decision.get("attempt_sha256") != canonical_sha256(current) or decision.get("result") not in {"MATCH", "MISMATCH"}:
        raise failure(None)
    proof = current_proof(workspace) if decision["result"] == "MATCH" else None
    value = common.review(workspace, configs=True, lab_proof=proof)
    value["stage_assessment"] = {"result": decision["result"], "reason": decision.get("reason", "")}
    value["eligible"] = False
    return value


def _generation(root, confirmation):
    # Operations publish these files with atomic replacement. Include latest so
    # a failed retry is observable even when current still identifies a success.
    files = (
        "metadata.yaml",
        "health/after-retries/current.json",
        "health/after-retries/latest.json",
        "health/route-convergence/latest.json",
        f"approval/after-health-acceptances/{confirmation.removeprefix('sha256:')}.json",
    )
    versions = []
    for name in files:
        try:
            stat = (root / name).lstat()
            versions.append((stat.st_ino, stat.st_ctime_ns, stat.st_size))
        except FileNotFoundError:
            versions.append(None)
    return versions


def view(inventory, jobs, token, ident):
    ops = OverlayOperations(inventory, jobs)
    try:
        with jobs.store.read_snapshot() as db:
            actor, denied = jobs.store._session(db, token, readonly=True)
            if denied:
                raise denied
            row, payload, result, workspace = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            idle(db, ident)
        with OperationLock(workspace, "web-after-review"):
            ops.pinned(ident, payload, result, workspace)
            value = _stage_review(workspace)
            generation = _generation(workspace.operation_root, value["confirmation"])
        value = public(value)
        with jobs.store.transaction("after-review.audit") as db:
            actor = jobs.access(db, token)
            current, _, _, current_work = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            idle(db, ident)
            if (current_work.operation_root != workspace.operation_root
                    or any(current[k] != row[k] for k in ("revision", "project", "payload", "result"))
                    or generation != _generation(workspace.operation_root, value["confirmation"])):
                raise WebUIError("WEBUI_AFTER_REVIEW", "確認中に作業が更新されました。結果を再取得してください。", 409)
            value["reconciliation_required"] = False
            if value["accepted"] and not receipt_matches(db, ident, value["accepted"]):
                if value["accepted"]["actor"] != actor["user_id"]:
                    value["eligible"] = False
                value["accepted"] = None
                value["reconciliation_required"] = True
            try:
                ops.authorized_accept(db, actor, row, payload)
                value["can_accept"] = value["eligible"] and not value["accepted"]
            except WebUIError:
                value["can_accept"] = False
            if value["accepted"]:
                validate_actor(ops, db, row, payload, value["accepted"])
            jobs.store.audit(
                db, actor["user_id"], "overlay.after-review.read", "success", ident
            )
            return value
    except (OperationError, QualificationError, DocumentValidationError, DesiredError) as exc:
        raise failure(exc) from exc


def accept(inventory, jobs, token, ident, body, ip):
    ops = OverlayOperations(inventory, jobs)

    def operation(db, actor):
        try:
            row, payload, result, workspace = ops.resolve(db, actor, ident)
            authorize_read(ops, db, actor, payload)
            ops.authorized_accept(db, actor, row, payload)
            idle(db, ident)
            if not body.acknowledged:
                raise WebUIError(
                    "WEBUI_AFTER_REVIEW",
                    "FAIL の根拠・差分を確認したチェックが必要です。",
                    422,
                )
            with OperationLock(workspace, "web-accept-after-health") as lock:
                ops.pinned(ident, payload, result, workspace)
                record = common.accept(
                    workspace,
                    confirmation=body.confirmation,
                    actor=actor["user_id"],
                    reason=body.reason,
                    now=datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
                    lock=lock,
                )
                if record["actor"] != actor["user_id"]:
                    raise WebUIError(
                        "WEBUI_AFTER_REVIEW",
                        "元の受入者が再認証して記録を照合してください。",
                        409,
                    )
                db.execute(
                    "INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
                    (
                        receipt_key(ident, record),
                        json.dumps(record, ensure_ascii=False),
                    ),
                )
            return record, dict(
                plan_job=ident,
                change_id=workspace.change_id,
                confirmation=body.confirmation,
            )
        except (OperationError, QualificationError, DocumentValidationError, DesiredError) as exc:
            raise failure(exc) from exc

    return jobs.store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "overlay.after-health.accept",
        operation,
        authorize=lambda db, token, action: jobs.store._session(db, token),
    )
