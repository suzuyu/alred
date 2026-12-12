"""Explicit managed After recollection using an isolated, retained attempt.

The normal collector and evaluators run unchanged. The original Operation lock
prevents apply/save/rollback while compatibility outputs are published.
"""

from copy import copy
from hashlib import sha256
import json
import secrets
import shutil

from .operation import (
    OperationLock,
    OperationStateError,
    load_operation_metadata,
    create_operation_workspace,
    atomic_write_json,
    atomic_write_yaml,
    transition_workflow,
    now_in_timezone,
    atomic_write_bytes,
)


STATES = {"apply_completed", "after_completed", "rollback_required", "after_running"}


def _record(root, path, value):
    atomic_write_bytes(
        root,
        path,
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"),
    )


def eligible(workspace):
    root = workspace.operation_root
    spec = load_operation_metadata(root)["spec"]
    if spec["lifecycle"] == "cancelled" or spec["workflow_state"] not in STATES:
        raise OperationStateError("After の再収集を開始できる状態ではありません。")
    applied = root / "apply/execution.json"
    if not applied.is_file() or applied.is_symlink():
        raise OperationStateError("投入成功の記録が必要です。")
    try:
        from .schema import validate_document

        document = json.loads(applied.read_bytes())
        validate_document(document, kind="OverlayConfigExecution")
        result = document["status"]["result"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise OperationStateError(
            "投入結果の形式を確認できません。原本と実行状態を確認してください。"
        ) from exc
    if result not in {"APPLIED_PENDING_HEALTH", "APPLIED_AND_VERIFIED"}:
        raise OperationStateError(
            "投入失敗・成否不明は After の再収集で解除できません。"
        )
    if any(
        (root / p).exists()
        for p in (
            "apply/save-execution.json",
            "rollback/execution.json",
            "rollback/save-execution.json",
        )
    ):
        raise OperationStateError(
            "保存・rollback の開始後は After を再収集できません。"
        )


def _copy(source, destination):
    if source.is_symlink():
        raise OperationStateError("再収集の入力に symbolic link は使用できません。")
    if source.is_dir():
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        for child in source.iterdir():
            if child.name in {"attempts", "route_diff", "route-diff-attempts"}:
                continue
            _copy(child, destination / child.name)
    elif source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(source, destination)
        destination.chmod(0o600)


def _publication_path(root, path):
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts or any(
        p.is_symlink() for p in path.parents if p != root and root in p.parents
    ):
        raise OperationStateError("公開・復元先が作業の範囲外です。")


def _publication_backup(root, attempt, names):
    """Preserve compatibility trees, including pointers and nested attempts.

    Unlike input copying, this must not skip attempts or route-diff links.
    Links are copied as links, never followed into another evidence tree.
    """
    previous = {}
    for name in names:
        source = root / name
        destination = attempt / "publication-before" / name
        _publication_path(root, source)
        _publication_path(root, destination)
        previous[name] = source.exists() or source.is_symlink()
        if not previous[name]:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if source.is_symlink():
            raise OperationStateError("公開対象の最上位に symbolic link は使用できません。")
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=True)
        else:
            _copy(source, destination)
    return previous


def _restore_publication(root, attempt, previous):
    for name, existed in previous.items():
        destination = root / name
        source = attempt / "publication-before" / name
        _publication_path(root, destination)
        _publication_path(root, source)
        if destination.is_symlink() or destination.is_file():
            destination.unlink()
        elif destination.is_dir():
            shutil.rmtree(destination)
        if existed:
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if source.is_dir():
                shutil.copytree(source, destination, symlinks=True)
            else:
                atomic_write_bytes(root, destination, source.read_bytes())


def execute(workspace, args):
    root = workspace.operation_root.resolve()
    with OperationLock(workspace, "health-after-retry") as lock:
        if (root / "plan/desired_candidate.json").is_file():
            from .desired_result import _document
            candidate = _document(root, "plan/desired_candidate.json")
            if any(c["kind"] == "route_leaks" for c in candidate["changes"]):
                from .desired_route_convergence import execute as converge
                return converge(workspace, args, lock=lock, collect=_execute_locked)
        return _execute_locked(workspace, args, lock)


def _execute_locked(workspace, args, lock):
    from . import cli

    lock.assert_held()
    root = workspace.operation_root
    eligible(workspace)
    attempt_id = "after-" + secrets.token_hex(12)
    attempt = root / "health/after-retries" / attempt_id
    attempt.mkdir(parents=True, mode=0o700)
    # Preserve the prior public generation, including any partial first run.
    for name in (
        "health/after",
        "health/report",
        "overlay/health-result.json",
        "overlay/overlay-summary.md",
    ):
        _copy(root / name, attempt / "previous" / name)
    staged = create_operation_workspace(
        attempt / "operations",
        change_id=workspace.change_id,
        timezone_name=workspace.timezone,
    )
    for name in (
        "inputs",
        "plan",
        "health/before",
        "health/resolved-profiles.yaml",
        "health/resolved-roles.yaml",
        "health/execution-context.yaml",
        "overlay/discovered-changes.yaml",
    ):
        _copy(root / name, staged.operation_root / name)
    metadata = load_operation_metadata(staged.operation_root)
    metadata["spec"]["workflow_state"] = "apply_completed"
    atomic_write_yaml(
        staged.operation_root,
        staged.metadata_path,
        metadata,
        kind="OperationMetadata",
    )
    execution = json.loads(staged.execution_path.read_bytes())
    execution["workflow_state"] = "apply_completed"
    atomic_write_json(
        staged.operation_root,
        staged.execution_path,
        execution,
        kind="OperationExecution",
    )
    state = load_operation_metadata(root)["spec"]["workflow_state"]
    if state != "after_running":
        transition_workflow(
            workspace,
            "after_running",
            lock=lock,
            reason="explicit_after_recollection",
            now=now_in_timezone(workspace.timezone),
        )
    record = dict(
        schema_version=1,
        attempt_id=attempt_id,
        status="RUNNING",
        source=str(staged.operation_root),
        started_at=now_in_timezone(workspace.timezone).isoformat(),
        before_sha256=sha256(
            (root / "health/before/snapshot.json").read_bytes()
        ).hexdigest(),
    )
    _record(root, attempt / "result.json", record)
    _record(root, root / "health/after-retries/latest.json", record)
    completed = False
    previous = None
    try:
        run = copy(args)
        run.retry = False
        run._desired_staged = True
        run._desired_contract_origin = (workspace, lock)
        run.operations_root = str(staged.operations_root)
        run.output = None
        run._catalog_registration_managed = True
        cli.cmd_health_check_phase(run)
        probe_runner = getattr(args, "_route_communication_runner", None)
        if probe_runner is not None:
            from .desired_route_communication import record_operation
            record_operation(staged, staged.operation_root / "health/after/snapshot.json",
                run=probe_runner, checkpoint=getattr(args, "_collection_checkpoint", lambda: None),
                lock=lock, origin=workspace)
        evaluate = cli.build_parser().parse_args(
            [
                "overlay-check",
                "evaluate",
                "--operations-root",
                str(staged.operations_root),
                "--change-id",
                workspace.change_id,
            ]
        )
        # Retained collection has its own workspace, but approval/journal
        # ownership remains with the original locked Operation.
        evaluate._desired_contract_origin = (workspace, lock)
        cli.cmd_overlay_check_evaluate(evaluate)
        check = getattr(args, "_collection_checkpoint", None)
        if check:
            check()
        health = json.loads(
            (
                staged.operation_root / "health/report/health-result.json"
            ).read_bytes()
        )
        overlay = json.loads(
            (staged.operation_root / "overlay/health-result.json").read_bytes()
        )
        from .desired_route_expected_diff import publish as publish_expected_diff

        health = publish_expected_diff(workspace, staged, health, overlay, lock=lock)
        from .schema import validate_document

        validate_document(health, kind="HealthResult")
        validate_document(overlay, kind="OverlayHealthResult")
        record.update(
            status="COMPLETED",
            health_result=health["result"],
            overlay_result=overlay["result"],
            completed_at=now_in_timezone(workspace.timezone).isoformat(),
            outputs={
                name: sha256((staged.operation_root / name).read_bytes()).hexdigest()
                for name in (
                    "health/after/snapshot.json",
                    "health/report/health-result.json",
                    "overlay/health-result.json",
                )
            },
        )
        from .desired_route_expected_diff import ORIGINAL
        if (staged.operation_root / ORIGINAL).is_file():
            record["outputs"][ORIGINAL] = sha256((staged.operation_root / ORIGINAL).read_bytes()).hexdigest()
        _record(root, attempt / "result.json", record)
        completed = True
        plan_path = root / "plan/execution-plan.json"
        plan = json.loads(plan_path.read_bytes()) if plan_path.is_file() else {}
        if plan.get("artifacts", {}).get("desired_candidate"):
            from .desired_result import verify

            verify(
                workspace, plan, staged.operation_root / "health/after/snapshot.json",
                lock=lock, _pending_after_attempt=record,
            )
        if check:
            check()
        previous = _publication_backup(root, attempt, (
            "health/after", "health/report", "overlay/health-result.json",
            "overlay/overlay-summary.md", "health/after-retries/current.json",
        ))
        # All new outputs are complete before touching public compatibility paths.
        # Save remains blocked by workflow state and the Operation lock.
        for name in ("health/after", "health/report"):
            destination = root / name
            destination.mkdir(parents=True, exist_ok=True, mode=0o700)
            cli._copy_attempt_artifacts(
                workspace, staged.operation_root / name, destination, excluded=set()
            )
        for name in ("overlay/health-result.json", "overlay/overlay-summary.md"):
            atomic_write_bytes(
                root, root / name, (staged.operation_root / name).read_bytes()
            )
        passed = health["result"] in {"PASS", "WARN"} and overlay["result"] in {
            "VERIFIED",
            "OBSERVED_HEALTHY",
        }
        from .lab_src_foundation import assess_attempt
        assessment = assess_attempt(workspace, plan, record,
                                    verify=getattr(args, "_verify_foundation_after", None), lock=lock)
        if assessment is not None:
            if check:
                check()
            passed = assessment
        transition_workflow(
            workspace,
            "after_completed" if passed else "health_failed",
            lock=lock,
            reason="approved_stage_assessment" if assessment is not None else "after_recollection_evaluated",
            now=now_in_timezone(workspace.timezone),
        )
        if not passed:
            transition_workflow(
                workspace,
                "rollback_required",
                lock=lock,
                reason="after_recollection_unhealthy",
                now=now_in_timezone(workspace.timezone),
            )
        args._collection_result = getattr(run, "_collection_result", None)
        _record(root, root / "health/after-retries/latest.json", record)
        # No fallible verification or publication may follow current.
        _record(root, root / "health/after-retries/current.json", record)
        return 0 if passed else 4
    except BaseException:
        failed = dict(record,
            status="FAILED",
            completed_at=now_in_timezone(workspace.timezone).isoformat(),
        )
        _record(root, attempt / ("publication-failure.json" if completed else "result.json"), failed)
        _record(root, root / "health/after-retries/latest.json", failed)
        state = load_operation_metadata(root)["spec"]["workflow_state"]
        if state == "after_running":
            transition_workflow(
                workspace,
                "health_failed",
                lock=lock,
                reason="after_recollection_failed",
                now=now_in_timezone(workspace.timezone),
            )
        if state in {"after_running", "after_completed"}:
            transition_workflow(
                workspace,
                "rollback_required",
                lock=lock,
                reason="after_recollection_requires_review",
                now=now_in_timezone(workspace.timezone),
            )
        if previous is not None:
            _restore_publication(root, attempt, previous)
        raise
