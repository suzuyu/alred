"""
Interactive approval record creation and validation.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import getpass
import json
from pathlib import Path
import secrets
import socket
from typing import Any, Callable, Mapping

import yaml

from .operation import (
    OperationLock,
    OperationPathError,
    OperationWorkspace,
    atomic_write_json,
    format_utc_offset,
    load_operation_metadata,
    now_in_timezone,
    transition_workflow,
)
from .schema import SCHEMA_VERSION, canonical_sha256, validate_document


from .approval_deadline import DEFAULT_HOURS as DEFAULT_APPROVAL_HOURS, MAX_HOURS as MAX_APPROVAL_HOURS


class ApprovalError(RuntimeError):
    """Base class for approval failures."""

    code = "APPROVAL_INVALID"


class ApprovalRequiredError(ApprovalError):
    """Raised when an explicit interactive confirmation is absent."""

    code = "APPROVAL_REQUIRED"


class PlanEvidenceError(ApprovalError):
    """The plan cannot be matched to its sealed evidence or preparation record."""


class CapabilityApprovalError(ApprovalError):
    """A safe, user-facing explanation of the current capability gate."""


def _load_artifact(path: Path) -> Any:
    if not path.is_file() or path.is_symlink():
        raise OperationPathError(f"approval artifact must be a regular file: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    if path.suffix.lower() in {".yaml", ".yml"}:
        return yaml.safe_load(text)
    raise ApprovalError(f"approval artifact must be JSON or YAML: {path}")


def _artifact_hash(
    workspace: OperationWorkspace,
    path: str | Path,
) -> tuple[Path, str, Any]:
    candidate = Path(path)
    resolved_root = workspace.operation_root.resolve()
    resolved_path = candidate.resolve()
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as exc:
        raise OperationPathError(
            f"approval artifact is outside operation root: {candidate}"
        ) from exc
    document = _load_artifact(resolved_path)
    if not isinstance(document, (dict, list)):
        raise ApprovalError(
            f"approval artifact must contain an object or array: {candidate}"
        )
    if isinstance(document, dict):
        artifact_change_id = document.get("change_id")
        if artifact_change_id is not None and artifact_change_id != workspace.change_id:
            raise ApprovalError(f"artifact change_id mismatch: {candidate}")
    return resolved_path, canonical_sha256(document), document


def _plan_approval_artifact_paths(
    execution_plan: Mapping[str, Any],
    workspace: OperationWorkspace | None = None,
) -> dict[str, str]:
    artifacts = execution_plan.get("artifacts", {})
    if not isinstance(artifacts, Mapping):
        raise ApprovalError("execution plan artifacts must be an object")
    raw = artifacts.get("approval_artifacts", {})
    if not isinstance(raw, Mapping):
        raise ApprovalError("execution plan approval_artifacts must be an object")
    paths: dict[str, str] = {}
    for name, path in raw.items():
        if not isinstance(name, str) or not isinstance(path, str) or not path:
            raise ApprovalError(
                "execution plan approval artifact names and paths must be strings"
            )
        paths[name] = path
    from .lab_acceptance_policy import validate_plan_pins
    validate_plan_pins(workspace, paths, artifacts)
    if workspace is not None:
        from .health.execution_context import load_health_execution_context, CONTEXT_RELATIVE_PATH
        context = load_health_execution_context(workspace.operation_root)
        if context and (context["spec"].get("collection") or {}).get("ssh_bastion"):
            if "ssh_bastion_context" in paths:
                raise ApprovalError("reserved approval artifact name: ssh_bastion_context")
            paths["ssh_bastion_context"] = str(workspace.operation_root / CONTEXT_RELATIVE_PATH)
    return paths


def calculate_approval_artifact_hashes(
    workspace: OperationWorkspace,
    execution_plan: Mapping[str, Any],
    rollback_plan: Mapping[str, Any],
) -> dict[str, str]:
    """Recalculate every mandatory and plan-declared approval hash."""
    hashes = {
        "execution_plan": canonical_sha256(execution_plan),
        "rollback_plan": canonical_sha256(rollback_plan),
    }
    for name, path in sorted(_plan_approval_artifact_paths(execution_plan, workspace).items()):
        if name in hashes:
            raise ApprovalError(f"duplicate approval artifact name: {name}")
        _resolved_path, digest, _document = _artifact_hash(workspace, path)
        hashes[name] = digest
    return hashes


def capability_warning(workspace, plan):
    """Verification absence is acknowledgeable; incomplete plans are not."""
    level = plan.get("capability_level")
    if level == "APPLY_VERIFIED":
        return None
    if level != "PLAN_ONLY":
        raise CapabilityApprovalError("この計画の Capability は投入対象外です。再計画してください。")
    artifacts = plan.get("artifacts", {})
    if not artifacts.get("inventory") or not artifacts.get("capability_evaluation"):
        raise CapabilityApprovalError("未検証の計画を承認するには固定台帳・Capability 情報が必要です。最新の実装で再計画してください。")
    _artifact_hash(workspace, artifacts["inventory"])
    from .schema import source_sha256
    if source_sha256(artifacts["inventory"]) != artifacts.get("inventory_sha256"):
        raise CapabilityApprovalError("固定台帳が変更されています。再計画してください。")
    _, _, evaluation = _artifact_hash(workspace, artifacts["capability_evaluation"])
    devices = evaluation.get("devices", {})
    if evaluation.get("level") != "PLAN_ONLY" or set(devices) != set(plan.get("devices", {})) or not devices:
        raise CapabilityApprovalError("Capability の対象と計画が一致しません。再計画してください。")
    if any(d.get("level") not in {"APPLY_VERIFIED", "PLAN_ONLY"} or not d.get("model") or not d.get("release") for d in devices.values()):
        raise CapabilityApprovalError("機種・OS または Capability の情報が不完全です。再収集してください。")
    return {"code": "APPLY_CAPABILITY_UNVERIFIED", "devices": devices,
            "message": "機種・OS・役割・必要機能の組み合わせに投入検証済みの登録がありません。非対応の判定ではありません。生成 Config と復旧手順を確認して明示承認できます。"}


def validate_capability_acknowledgement(workspace, plan, approval):
    if capability_warning(workspace, plan) and approval.get("capability_acknowledgement") != canonical_sha256(plan):
        raise CapabilityApprovalError("この計画の機種・OS の未検証について明示承認がありません。再承認してください。")


def build_approval_summary(
    workspace: OperationWorkspace,
    *,
    plan_path: str | Path,
    rollback_plan_path: str | Path,
    artifacts: Mapping[str, str] | None = None,
    max_devices: int = 50,
    save_on_success: bool | None = True,
    rollback_policy: str = "manual",
) -> dict[str, Any]:
    """Resolve and hash the exact artifacts shown for approval."""
    if not 1 <= max_devices <= 50:
        raise ApprovalError("max_devices must be between 1 and 50")
    if rollback_policy != "manual":
        raise ApprovalError("only rollback_policy=manual is supported initially")
    resolved: dict[str, str] = {}
    paths: dict[str, str] = {}
    required = {
        "execution_plan": plan_path,
        "rollback_plan": rollback_plan_path,
    }
    loaded_documents: dict[str, Any] = {}
    for name, raw_path in required.items():
        resolved_path, digest, document = _artifact_hash(workspace, raw_path)
        resolved[name] = digest
        paths[name] = str(resolved_path)
        loaded_documents[name] = document
    for name, raw_path in sorted((artifacts or {}).items()):
        if name in resolved:
            raise ApprovalError(f"duplicate approval artifact name: {name}")
        resolved_path, digest, _document = _artifact_hash(workspace, raw_path)
        resolved[name] = digest
        paths[name] = str(resolved_path)

    execution_plan = loaded_documents["execution_plan"]
    rollback_plan = loaded_documents["rollback_plan"]
    if not isinstance(execution_plan, dict) or not isinstance(
        rollback_plan,
        dict,
    ):
        raise ApprovalError("execution and rollback plans must be JSON objects")
    validate_document(execution_plan, kind="ExecutionPlan")
    validate_document(rollback_plan, kind="RollbackPlan")
    for name, document in (
        ("execution plan", execution_plan),
        ("rollback plan", rollback_plan),
    ):
        if document.get("schema_version") != SCHEMA_VERSION:
            raise ApprovalError(f"{name} requires schema_version=1")
        if document.get("change_id") != workspace.change_id:
            raise ApprovalError(f"{name} change_id mismatch")

    fixed_artifacts = _plan_approval_artifact_paths(execution_plan, workspace)
    no_save = execution_plan.get("prohibit_save", False) or bool({"ds05a_rs_before", "ds07_src_foundation"} & fixed_artifacts.keys())
    if save_on_success is None:
        # WebUI derives the displayed constraint from the validated plan.
        save_on_success = not no_save
    if no_save and save_on_success:
        raise ApprovalError("保存禁止の計画の承認には --no-save-on-success を指定してください。")
    for name, raw_path in sorted(fixed_artifacts.items()):
        if name in resolved:
            raise ApprovalError(f"duplicate approval artifact name: {name}")
        resolved_path, digest, _document = _artifact_hash(
            workspace,
            raw_path,
        )
        resolved[name] = digest
        paths[name] = str(resolved_path)

    if execution_plan.get("artifacts", {}).get("desired_context"):
        from .desired_operation import verify_prepared_artifacts
        from .desired_state import DesiredError
        fixed = {key: resolved[key] for key in ("execution_plan", "rollback_plan", *fixed_artifacts)}
        try:
            verify_prepared_artifacts(workspace, execution_plan, fixed)
        except DesiredError as exc:
            raise PlanEvidenceError(str(exc)) from exc

    capability_level = execution_plan.get("capability_level")
    warning = capability_warning(workspace, execution_plan)
    devices = execution_plan.get("devices", [])
    if not isinstance(devices, (list, dict)):
        raise ApprovalError("execution plan devices must be an array or object")
    device_count = len(devices)
    if device_count > max_devices or device_count > 50:
        raise ApprovalError(
            f"execution plan device count {device_count} exceeds "
            f"approved maximum {min(max_devices, 50)}"
        )
    return {
        "change_id": workspace.change_id,
        "paths": paths,
        "artifacts": resolved,
        "device_count": device_count,
        "capability_level": capability_level,
        "capability_warning": warning,
        "constraints": {
            "max_devices": max_devices,
            "save_on_success": save_on_success,
            "rollback_policy": rollback_policy,
        },
    }


def create_approval_record(
    workspace: OperationWorkspace,
    summary: Mapping[str, Any],
    *,
    lock: OperationLock,
    confirm: Callable[[Mapping[str, Any]], bool],
    acknowledge_unverified: bool = False,
    approval_hours: int | None = None,
    now: datetime | None = None,
    random_hex: str | None = None,
    expires_at: datetime | None = None,
) -> Path:
    """Preserve the standalone CLI interactive approval contract."""
    return _create_approval_record(
        workspace,
        summary,
        lock=lock,
        confirm=confirm,
        approval_method="interactive",
        approver={"os_user": getpass.getuser(), "hostname": socket.gethostname()},
        acknowledge_unverified=acknowledge_unverified,
        approval_hours=approval_hours,
        expires_at=expires_at,
        now=now,
        random_hex=random_hex,
    )


def create_web_approval_record(
    workspace: OperationWorkspace,
    summary: Mapping[str, Any],
    *,
    lock: OperationLock,
    confirmed_summary_sha256: str,
    approver: Mapping[str, str],
    acknowledge_unverified: bool = False,
    approval_hours: int | None = None,
    now: datetime | None = None,
    random_hex: str | None = None,
    expires_at: datetime | None = None,
) -> Path:
    """Called only after the Web adapter verifies identity, policy and reauthentication.

    This shared file service intentionally has no session or database dependency.
    """
    lock.assert_held()
    if confirmed_summary_sha256 != canonical_sha256(dict(summary)):
        raise ApprovalRequiredError(
            "approval confirmation does not match the displayed plan"
        )
    # Rebuild using fixed paths under the operation lock, not the caller's hashes.
    current = build_approval_summary(
        workspace,
        plan_path=summary["paths"]["execution_plan"],
        rollback_plan_path=summary["paths"]["rollback_plan"],
        artifacts={
            key: path
            for key, path in summary["paths"].items()
            if key not in {"execution_plan", "rollback_plan"}
            and key
            not in _plan_approval_artifact_paths(
                _load_artifact(Path(summary["paths"]["execution_plan"])), workspace
            )
        },
        **summary["constraints"],
    )
    if current != dict(summary):
        raise ApprovalRequiredError("approval artifacts changed; review the plan again")
    return _create_approval_record(
        workspace,
        current,
        lock=lock,
        confirm=lambda shown: canonical_sha256(dict(shown)) == confirmed_summary_sha256,
        approval_method="web_reauthenticated",
        approver=approver,
        acknowledge_unverified=acknowledge_unverified,
        approval_hours=approval_hours,
        expires_at=expires_at,
        now=now,
        random_hex=random_hex,
    )


def _create_approval_record(
    workspace: OperationWorkspace,
    summary: Mapping[str, Any],
    *,
    lock: OperationLock,
    confirm: Callable[[Mapping[str, Any]], bool],
    approval_method: str,
    approver: Mapping[str, str],
    acknowledge_unverified: bool = False,
    approval_hours: int | None = None,
    now: datetime | None = None,
    random_hex: str | None = None,
    expires_at: datetime | None = None,
    preparation_verification: Mapping[str, Any] | None = None,
) -> Path:
    """Create an immutable approval record after explicit confirmation."""
    lock.assert_held()
    metadata = load_operation_metadata(workspace.operation_root)
    if metadata["spec"]["lifecycle"] == "cancelled":
        raise ApprovalError("cancelled operation cannot be approved")
    if metadata["spec"]["workflow_state"] != "plan_ready":
        raise ApprovalError("workflow must be plan_ready before approval")
    if summary.get("change_id") != workspace.change_id:
        raise ApprovalError("approval summary change_id mismatch")
    if summary.get("capability_warning") and not acknowledge_unverified:
        raise CapabilityApprovalError("未検証の機種・OS と生成 Config・復旧手順を確認し、確認チェックを選択してください。")
    if not confirm(summary):
        raise ApprovalRequiredError("explicit interactive approval was not provided")

    approved_at = now_in_timezone(workspace.timezone, now=now)
    from .approval_deadline import deadline
    explicit_expiry = expires_at is not None
    try:
        expires_at = deadline(approved_at, hours=approval_hours, expires_at=expires_at)
    except ValueError as exc:
        raise ApprovalError(str(exc)) from exc
    _iso_offset, offset_token = format_utc_offset(approved_at)
    token = random_hex or secrets.token_hex(3)
    if len(token) != 6 or any(char not in "0123456789abcdef" for char in token):
        raise ApprovalError(
            "approval random token must be six lowercase hexadecimal characters"
        )
    approval_id = f"APR-{approved_at.strftime('%Y%m%dT%H%M%S')}-{offset_token}-{token}"
    document = {
        "schema_version": 2 if explicit_expiry or expires_at - approved_at > timedelta(hours=24) else 1,
        "approval_id": approval_id,
        "change_id": workspace.change_id,
        "approved_at": approved_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "approval_method": approval_method,
        "approver": dict(approver),
        "artifacts": dict(summary["artifacts"]),
        "constraints": dict(summary["constraints"]),
    }
    if summary.get("capability_warning"):
        document["capability_acknowledgement"] = summary["artifacts"]["execution_plan"]
    if preparation_verification is not None:
        document["preparation_verification"] = dict(preparation_verification)
    validate_document(document, kind="ApprovalRecord")
    approval_dir = workspace.operation_root / "approval"
    primary_path = approval_dir / "approval-record.json"
    if primary_path.exists():
        output_path = approval_dir / f"approval-record.{approval_id}.json"
    else:
        output_path = primary_path
    if output_path.exists():
        raise ApprovalError(
            f"approval record already exists and will not be overwritten: {output_path}"
        )
    atomic_write_json(
        workspace.operation_root,
        output_path,
        document,
        kind="ApprovalRecord",
    )
    transition_workflow(
        workspace,
        "approved",
        lock=lock,
        reason=f"approval_record_created:{output_path.name}",
        now=approved_at,
    )
    return output_path


def load_approval_record(path: str | Path) -> dict[str, Any]:
    """Load and schema-validate an approval record."""
    candidate = Path(path)
    if not candidate.is_file() or candidate.is_symlink():
        raise ApprovalError(f"approval record not found: {candidate}")
    document = json.loads(candidate.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ApprovalError("approval record must be a JSON object")
    validate_document(
        document,
        kind="ApprovalRecord",
        allow_unknown_fields=True,
    )
    return document


def validate_approval(
    record: Mapping[str, Any],
    *,
    expected_change_id: str,
    expected_artifacts: Mapping[str, str],
    now: datetime,
    operation_root=None,
) -> None:
    """Validate expiry, identity, and all approved artifact hashes."""
    if operation_root is not None and load_operation_metadata(operation_root)["spec"]["lifecycle"] == "cancelled":
        raise ApprovalError("cancelled operation cannot use an old approval")
    validate_document(
        record,
        kind="ApprovalRecord",
        allow_unknown_fields=True,
    )
    if record["change_id"] != expected_change_id:
        raise ApprovalError("approval change_id mismatch")
    expires_at = datetime.fromisoformat(record["expires_at"])
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    start_time = datetime.fromisoformat(record["approved_at"])
    limit = 24 if record["schema_version"] == 1 or record.get("purpose") == "rollback_only" else MAX_APPROVAL_HOURS
    if not timedelta(0) < expires_at - start_time <= timedelta(hours=limit) or now < start_time:
        raise ApprovalError("approval lifetime or creation time is invalid")
    evaluation_time = now
    if now >= expires_at:
        from .execution_start import started_at
        start = started_at(operation_root, record, expected_artifacts) if operation_root is not None else None
        if start is None:
            raise ApprovalError("approval has expired before mutation start")
        evaluation_time = start
    if record.get("approval_method") == "preparation_verified":
        proof = record["preparation_verification"]
        prior = proof["advance_approval"]
        try:
            start = datetime.fromisoformat(prior["approved_at"])
            end = datetime.fromisoformat(prior["expires_at"])
            verified = datetime.fromisoformat(proof["verified_at"])
            valid = (
                prior.get("schema_version") in (1, 2)
                and prior.get("kind") == "OverlayAdvanceApproval"
                and prior.get("content_sha256") == canonical_sha256({k: v for k, v in prior.items() if k != "content_sha256"})
                and prior.get("approver") == record["approver"]
                and end == expires_at
                and proof["artifacts"] == dict(expected_artifacts)
                and start <= verified <= evaluation_time < end
                and timedelta(0) < end - start <= timedelta(hours=24 if prior.get("schema_version") == 1 else MAX_APPROVAL_HOURS)
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ApprovalError("preparation verification has invalid identity or timestamps") from exc
        if not valid:
            raise ApprovalError("preparation verification identity, lifetime or artifacts mismatch")
    accepted = record.get("preparation_verification", {}).get("warning_acceptance")
    if accepted:
        if (accepted["execution_plan"] != expected_artifacts["execution_plan"]
                or accepted["approval_id"] != record["preparation_verification"]["advance_approval"]["approval_id"]
                or not datetime.fromisoformat(record["preparation_verification"]["advance_approval"]["approved_at"]) <= datetime.fromisoformat(accepted["accepted_at"]) <= datetime.fromisoformat(record["preparation_verification"]["verified_at"]) <= evaluation_time
                or record.get("capability_acknowledgement") != expected_artifacts["execution_plan"]):
            raise ApprovalError("warning acceptance does not match approval evidence")
    if dict(record["artifacts"]) != dict(expected_artifacts):
        raise ApprovalError("approval artifact hash mismatch")


def create_rollback_approval_record(workspace, summary, *, lock, approver,
                                    confirmed_summary_sha256, acknowledge_unverified=False,
                                    approval_hours=24, now=None, interactive=False):
    """Renew only inverse actions; retain the original immutable approval."""
    lock.assert_held()
    if load_operation_metadata(workspace.operation_root)['spec']['workflow_state'] not in {'completed','after_completed','rollback_required','save_failed'}:
        raise ApprovalError('rollback-only approval requires an applied operation')
    root = workspace.operation_root
    original = load_approval_record(root / "approval/approval-record.json")
    if original["change_id"] != workspace.change_id or original["artifacts"] != summary["artifacts"]:
        raise ApprovalError("rollback-only approval differs from the original approval")
    current = build_approval_summary(workspace, plan_path=root / "plan/execution-plan.json",
                                     rollback_plan_path=root / "plan/rollback-plan.json", **original["constraints"])
    if current != summary or confirmed_summary_sha256 != canonical_sha256(current):
        raise ApprovalError('rollback-only approval artifacts changed')
    if not 1 <= approval_hours <= 24:
        raise ApprovalError('approval validity must be between 1 and 24 hours')
    if summary.get('capability_warning') and not acknowledge_unverified:
        raise CapabilityApprovalError('未検証の機種・OS と切り戻し Config を確認してください。')
    timestamp=now_in_timezone(workspace.timezone,now=now)
    _, offset=format_utc_offset(timestamp)
    ident='APR-'+timestamp.strftime('%Y%m%dT%H%M%S')+'-'+offset+'-'+secrets.token_hex(3)
    record=dict(schema_version=1,approval_id=ident,change_id=workspace.change_id,approved_at=timestamp.isoformat(),expires_at=(timestamp+timedelta(hours=approval_hours)).isoformat(),approval_method='interactive' if interactive else 'web_reauthenticated',approver=dict(approver),artifacts=dict(summary['artifacts']),constraints=dict(summary['constraints']),purpose='rollback_only')
    if summary.get('capability_warning'):record['capability_acknowledgement']=summary['artifacts']['execution_plan']
    path=workspace.operation_root/'approval'/('approval-record.'+ident+'.json')
    atomic_write_json(workspace.operation_root,path,record,kind='ApprovalRecord')
    return path
