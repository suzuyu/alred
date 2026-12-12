"""Portable, explicitly preparation-only planning from pinned saved config models."""

from copy import deepcopy
import json
from pathlib import Path
import secrets

from .device_groups import load_overlay_change_set, write_overlay_plan_inputs
from .overlay_render import resolve_changeset, render_changeset, write_rendered_configs
from .overlay_conflict import assess_overlay_conflicts, require_conflict_free
from .operation import (
    create_operation_workspace,
    OperationLock,
    atomic_write_json,
    operation_location_exists,
    open_operation_workspace,
    load_operation_metadata,
    transition_phase,
    now_in_timezone,
)
from .schema import validate_document, source_sha256


def validate(value, targets):
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "kind", "snapshot", "provenance"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "OverlayPreparationInput"
    ):
        raise ValueError("OverlayPreparationInput の形式を確認してください。")
    validate_document(value, kind="OverlayPreparationInput")
    snapshot = value["snapshot"]
    validate_document(snapshot, kind="HealthSnapshot")
    if not isinstance(value["provenance"], dict):
        raise ValueError("参照元はホスト別の mapping を指定してください。")
    if set(targets) != set(value["provenance"]) or not set(targets) <= set(
        snapshot["hosts"]
    ):
        raise ValueError("参照データと設定対象が一致しません。")
    for host in targets:
        data = snapshot["hosts"][host]
        source = data.get("sources", {}).get("running_config", {})
        if source.get("parse_status") != "parsed" or not data.get("profiles", {}).get(
            "nxos-overlay", {}
        ).get("config"):
            raise ValueError(f"{host}: 解析済み running-config が必要です。")
        record = value["provenance"][host]
        if (
            not isinstance(record, dict)
            or not record.get("collected_at")
            or not record.get("source")
        ):
            raise ValueError(f"{host}: 参照元と取得日時が必要です。")
    return snapshot


def build(args):
    if getattr(args, "reference_phase", None) or getattr(
        args, "allow_reference_state_warn", False
    ):
        raise ValueError(
            "--reference-input は --reference-phase／--allow-reference-state-warn と併用できません。"
        )
    loaded = load_overlay_change_set(Path(args.change_set))
    desired = loaded.document
    targets = sorted(resolve_changeset(desired))
    path = Path(args.reference_input)
    if path.is_symlink() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("準備用入力の形式・容量を確認してください。")
    value = json.loads(path.read_bytes())
    snapshot = deepcopy(validate(value, targets))
    change_id = desired["metadata"]["change_id"]
    snapshot["change_id"] = change_id
    workspace = (
        open_operation_workspace(args.operations_root, change_id)
        if operation_location_exists(args.operations_root, change_id)
        else create_operation_workspace(args.operations_root, change_id=change_id)
    )
    root = workspace.operation_root
    with OperationLock(workspace, "overlay-prepare-input") as lock:
        if (
            load_operation_metadata(root)["spec"].get("workflow_state") is not None
            or (root / "preparation/current.json").exists()
        ):
            raise ValueError(
                "既に公開された計画があります。新しい change ID を使用してください。"
            )
        attempt = "prepare-plan-" + secrets.token_hex(8)
        prefix = f"preparation/attempts/{attempt}"
        now = now_in_timezone(workspace.timezone)
        transition_phase(
            workspace,
            "prepare_plan",
            "running",
            lock=lock,
            attempt_id=attempt,
            reason="pinned_reference_started",
            now=now,
            allow_retry=True,
        )
        attempt_result = dict(
            schema_version=1,
            change_id=change_id,
            attempt_id=attempt,
            status="RUNNING",
            started_at=now.isoformat(),
            artifact_dir=str(root / prefix),
        )
        atomic_write_json(
            root,
            root / prefix / "result.json",
            attempt_result,
            kind="OverlayPreparationAttempt",
        )
        try:
            execution, output = _render(root, prefix, desired, loaded, snapshot, value)
        except Exception as exc:
            failed = now_in_timezone(workspace.timezone)
            attempt_result.update(
                status="FAILED",
                completed_at=failed.isoformat(),
                error=dict(
                    code=getattr(exc, "code", "VALIDATION_ERROR"), message=str(exc)
                ),
            )
            atomic_write_json(
                root,
                root / prefix / "result.json",
                attempt_result,
                kind="OverlayPreparationAttempt",
            )
            transition_phase(
                workspace,
                "prepare_plan",
                "failed",
                lock=lock,
                reason="pinned_reference_failed",
                now=failed,
            )
            raise
        completed = now_in_timezone(workspace.timezone)
        attempt_result.update(status="PASS", completed_at=completed.isoformat())
        atomic_write_json(
            root,
            root / prefix / "result.json",
            attempt_result,
            kind="OverlayPreparationAttempt",
        )
        atomic_write_json(
            root,
            root / "preparation/current.json",
            dict(
                schema_version=1,
                change_id=change_id,
                attempt_id=attempt,
                artifact_dir=str(root / prefix),
                completed_at=completed.isoformat(),
            ),
            kind="OverlayPreparationCurrent",
        )
        transition_phase(
            workspace,
            "prepare_plan",
            "completed",
            lock=lock,
            reason="pinned_reference_completed",
            now=completed,
        )
    return dict(workspace=workspace, execution_path=output, execution_plan=execution)


def _render(root, prefix, desired, loaded, snapshot, value):
    change_id = desired["metadata"]["change_id"]
    directory = root / prefix / "plan"
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "reference-input.json").write_text(
        json.dumps(value, ensure_ascii=False), encoding="utf-8"
    )
    (directory / "reference-input.json").chmod(0o600)
    write_overlay_plan_inputs(
        root,
        loaded,
        artifact_dir=prefix + "/plan",
        inputs_dir=prefix + "/plan/inputs",
    )
    report = assess_overlay_conflicts(desired, snapshot)
    atomic_write_json(
        root, directory / "conflict-report.json", report, kind="OverlayConflictReport"
    )
    require_conflict_free(report)
    rendered = render_changeset(desired, snapshot)
    from .overlay_preparation_baseline import make, encoded
    baseline_path = directory / "preparation-baseline.json"
    baseline_path.write_bytes(encoded(make(desired, rendered, now_in_timezone("UTC").isoformat())))
    baseline_path.chmod(0o600)
    manifest = write_rendered_configs(
        root,
        change_id,
        rendered,
        artifact_dir=prefix + "/plan",
        config_dir=prefix + "/generated-config",
        rollback_dir=prefix + "/rollback-config",
        input_hashes={
            "reference_input": source_sha256(directory / "reference-input.json")
        },
    )
    execution = dict(
        schema_version=1,
        change_id=change_id,
        preparation_only=True,
        capability_level="PLAN_ONLY",
        devices={
            host: dict(
                status="PLANNED" if item.forward_config else "NO_CHANGE",
                forward_config=manifest["devices"][host]["forward_config"],
                forward_sha256=item.forward_sha256,
                model_sha256=item.model_sha256,
                actions=list(item.actions),
            )
            for host, item in rendered.items()
        },
        warnings=[
            dict(
                code="PREPARATION_ONLY",
                message="保存済みデータによる準備用計画です。投入前に新しい before で通常計画を作成してください。",
            )
        ],
        artifacts={"reference_input": str(directory / "reference-input.json")},
        constraints=dict(
            preparation_only=True,
            approval_allowed=False,
            advance_approval_allowed=True,
            fresh_before_required=True,
        ),
    )
    output = directory / "execution-plan.json"
    atomic_write_json(root, output, execution, kind="ExecutionPlan")
    return execution, output
