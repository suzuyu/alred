"""Managed change admission over the shared connection/reservation contract."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import shlex

from .direct_changes import DirectChanges, connection_context
from .overlay_operations import OverlayOperations, registered_state, fail
from .project_inventory import ProjectInventory
from .overlay_plans import publish_snapshot
from .offline_analysis import publish
from ..collection_catalog import encoded, sha
from ..operation import load_operation_metadata, OperationError
from ..managed_attempt import execute as execute_attempt
from ..approval import ApprovalError, PlanEvidenceError


ACTION_STATES = {
    "after": {"apply_completed", "after_completed", "rollback_required", "after_running"},
    "verify-rollback": {"rolled_back", "rollback_health_failed"},
    "apply": {"approved"},
    "save": {"after_completed"},
    "rollback": {"after_completed", "completed", "rollback_required"},
    "save-rollback": {"rolled_back_and_verified"},
}
RESULT_PATHS = {
    "apply": "apply/execution.json",
    "save": "apply/save-execution.json",
    "rollback": "rollback/execution.json",
    "save-rollback": "rollback/save-execution.json",
}


def dependency_hosts(workspace, action):
    if action != "apply":
        return set()
    from ..desired_route_preflight import required_hosts
    from ..desired_result import _document
    return set(required_hosts(workspace, _document(workspace.operation_root, "plan/execution-plan.json")))


def context(jobs, inventory, db, actor, ident, *, starting=False, action="apply", apply_dispatched=False):
    operations = OverlayOperations(inventory, jobs)
    row, payload, result, workspace = operations.resolve(db, actor, ident)
    if starting:
        from .auto_dispatch import require_control
        require_control(db, payload.get("preparation_job") or ident)
    if registered_state(inventory, db, row["project"]) != payload["state"]["current"]:
        fail("計画後に公開台帳が変わっています。再計画してください。")
    entry = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
    ).fetchone()
    receipt = json.loads(entry[0]) if entry else None
    try:
        approval = operations.validated_approval(
            db, ident, row, payload, result, workspace, receipt
        )
    except PlanEvidenceError as exc:
        fail(str(exc))
    except ApprovalError as exc:
        fail(
            "承認が期限切れ、または固定した成果物が変更されています。再計画してください。"
        )
    if action in {"save", "save-rollback"} and not approval["constraints"]["save_on_success"]:
        fail("この承認では設定保存が禁止されています。")
    if approval.get('purpose')=='rollback_only' and action not in {'rollback','verify-rollback','save-rollback'}:
        fail('切り戻し専用の承認では投入・After・変更保存を実行できません。')
    state = load_operation_metadata(workspace.operation_root)["spec"]["workflow_state"]
    if action == "apply" and not apply_dispatched:
        from .inspection_maintenance import require_overlay
        require_overlay(inventory, db, payload, apply=True, workspace=workspace)
    accepted_after = False
    if action == "save" and (workspace.operation_root / "health/report/health-result.json").is_file():
        health = json.loads((workspace.operation_root / "health/report/health-result.json").read_bytes())
        if health.get("result") == "FAIL":
            from .after_health_review import validate_for_save
            validate_for_save(operations, db, row, payload, workspace)
            accepted_after = state == "rollback_required"
    if starting and not accepted_after and load_operation_metadata(workspace.operation_root)["spec"][
        "workflow_state"
    ] not in ACTION_STATES.get(action, set()):
        fail(
            "選択した操作を開始できる状態ではありません。正常性確認・保存・rollback の状態を確認してください。自動再送はしません。"
        )
    if starting and action == "after":
        from ..overlay_health_retry import eligible
        eligible(workspace)
    return payload, workspace, receipt, approval


def verify_before_route(workspace, payload):
    from ..health.execution_context import load_health_execution_context
    fixed = load_health_execution_context(workspace.operation_root)
    expected = ((fixed or {}).get("spec", {}).get("collection") or {}).get("ssh_bastion")
    current = (payload.get("bastion") or {}).get("record")
    if expected != current:
        fail("before と同じ SSH 踏み台経路を指定してください。直接接続への切替はできません。")


class ManagedChanges(DirectChanges):
    kind = "managed-change"
    audit_prefix = "overlay.apply"

    def audit_action(self, phase, payload):
        return "overlay." + payload["action"] + "." + phase

    def prepare(self, token, project, body):
        try:
            return super().prepare(token, project, body)
        except OperationError as exc:
            fail(
                "Operation の保存状態・実行中の処理を確認してください。 ["
                + exc.code
                + "]"
            )

    def validate_submission(self, body, payload):
        if body.confirm_change_id != payload["change_id"]:
            fail("操作する Change ID を正確に入力してください。", 422)

    def connection_hosts(self, db, actor, project, body):
        source, workspace, _, _ = context(self.jobs, self.inventory, db, actor,
            body.plan_job, starting=True, action=body.action)
        if source["project"] != project or source["scope_id"] != body.scope_id:
            fail("選択範囲と計画の Fabric が一致しません。", 403)
        return self.fixed_connection_hosts(source, workspace, body)

    @staticmethod
    def fixed_connection_hosts(source, workspace, body):
        configured = {r["hostname"] for r in source["rows"]}
        if set(body.targets) != configured:
            fail("承認済みの設定対象を変更できません。", 422)
        return configured | dependency_hosts(workspace, body.action)

    def decorate_payload(self, db, actor, body, payload):
        if (
            body.action not in RESULT_PATHS
            or body.configs
            or body.write_memory
            or body.force
            or body.include_line_vty_config
            or body.ignore_all_cli_errors
            or body.allow_cli_error_patterns
        ):
            fail(
                "managed 投入には承認済み Config を使用します。任意 Config・保護解除は指定できません。",
                422,
            )
        source, workspace, receipt, _ = context(
            self.jobs,
            self.inventory,
            db,
            actor,
            body.plan_job,
            starting=True,
            action=body.action,
        )
        if source.get("before_lab_runtime") != payload.get("lab_runtime"):
            fail("Before 収集時の稼働先と一致しません。")
        verify_before_route(workspace, payload)
        if (
            source["project"] != payload["project"]
            or source["scope_id"] != body.scope_id
        ):
            fail("選択範囲と計画の Fabric が一致しません。", 403)
        configured = {r["hostname"] for r in source["rows"]}
        dependencies = dependency_hosts(workspace, body.action)
        if configured != set(body.targets) or configured | dependencies != {r["hostname"] for r in payload["rows"]}:
            fail("承認済みの設定対象を変更できません。計画を再確認してください。", 422)
        payload.update(
            plan_job=body.plan_job,
            approval_sha256=receipt["sha256"],
            approval_path=receipt["path"],
            operation_root=str(workspace.operations_root),
            change_id=workspace.change_id,
            plan_rows_sha256=sha(encoded(source["rows"])),
            observation_scopes=source["observation_scopes"],
            dependency_hosts=sorted(dependencies - configured),
        )
        if source.get("lab_probe") and body.action == "apply":
            payload["lab_probe"] = source["lab_probe"]
        if payload["dependency_hosts"] and not self.jobs.permitted(db, actor["user_id"], payload):
            fail("依存確認を含む全範囲の収集・機密情報閲覧・変更権限が必要です。", 403)

    def cli(self, folder, payload, body):
        if payload.get("bastion") or payload.get("lab_probe"):
            return ""  # Web-origin operation cannot be replayed under a CLI origin.
        args = [
            "alred",
            "overlay-change",
            payload["action"],
            "--operations-root",
            payload["operation_root"],
            "--change-id",
            payload["change_id"],
            "--approval-record",
            payload["approval_path"],
            "--username",
            body["username"],
            "--ask-pass",
        ]
        from .bastion_execution import cli_options
        args += cli_options(payload.get("bastion"))
        if body["use_enable"]:
            args.append("--ask-become-pass")
        return (
            "cd "
            + shlex.quote(payload["cli_cwd"])
            + " &&\nALRED_SSH_PORT="
            + str(body["ssh_port"])
            + " "
            + shlex.join(args)
        )


def execute(jobs, folder, payload, check, journal, credentials):
    from .. import cli

    inventory = ProjectInventory(jobs.iam, jobs)
    actor = {"user_id": payload["owner"]}
    apply_dispatched = False

    def validate(starting=False):
        check()
        with jobs.store.read_snapshot() as db:
            source, workspace, receipt, approval = context(
                jobs,
                inventory,
                db,
                actor,
                payload["plan_job"],
                starting=starting,
                action=payload["action"],
                apply_dispatched=apply_dispatched,
            )
            targets = {r["hostname"] for r in source["rows"]}
            dependencies = dependency_hosts(workspace, payload["action"])
            if (
                source.get("before_lab_runtime") != payload.get("lab_runtime")
                or receipt["sha256"] != payload["approval_sha256"]
                or (source.get("lab_probe") if payload["action"] == "apply" else None) != payload.get("lab_probe")
                or str(workspace.operations_root) != payload["operation_root"]
                or sha(encoded(source["rows"])) != payload["plan_rows_sha256"]
                or (targets | dependencies) != {r["hostname"] for r in payload["rows"]}
                or set(payload.get("dependency_hosts", [])) != dependencies - targets
            ):
                fail("確認した承認・計画対象が変わりました。再確認してください。")
            return workspace, approval

    # This check cannot connect to a device. Preserve this boundary so a
    # registry/approval failure is not reported as an uncertain configuration.
    from .config import WebUIError
    from .managed_preflight import ManagedPreflightError
    from .rollback_publication import RollbackPublicationError
    try:
        workspace, approval = validate(starting=True)
    except (WebUIError, OperationError, ApprovalError) as exc:
        raise ManagedPreflightError(exc.code, str(exc), 409) from exc
    hosts, _, reserved = connection_context(jobs, folder, payload, credentials)
    lookup = {r["hostname"]: r for r in hosts}
    logger = logging.getLogger("alred.webui.managed")

    def connect(host):
        return cli.connect_to_host(
            lookup[host],
            payload["username"],
            credentials["password"],
            credentials.get("enable_secret", ""),
            logger,
        )

    def event(host, kind, item):
        nonlocal apply_dispatched
        if kind == "command_started" and not item.get("command", "").lstrip().lower().startswith("show "):
            apply_dispatched = True
        journal.append(
            host,
            kind,
            command=item.get("command"),
            response=item.get("response"),
            status=item.get("status"),
            index=item.get("index"),
            total=item.get("total"),
        )

    from contextlib import ExitStack, nullcontext
    from types import SimpleNamespace
    from .bastion_execution import execution as bastion_execution
    from ..managed_route import RouteConnections
    args = SimpleNamespace()
    with bastion_execution(args, payload, credentials, check):
        trusted = getattr(args, "_trusted_bastion", None)
        connector = (RouteConnections(trusted[0], trusted[1], lookup,
            lambda host: cli.connect_to_host(host, payload["username"], credentials["password"],
                credentials.get("enable_secret", ""), logger), cli.get_ssh_options)
            if trusted else nullcontext(None))
        from .lab_route_probe import operation_runner
        with connector as routed, ExitStack() as stack:
            from ..desired_state import DesiredError
            try:
                probe = stack.enter_context(operation_runner(payload.get("lab_probe"), workspace, validate, poll=check))
            except (WebUIError, DesiredError) as exc:
                raise ManagedPreflightError(exc.code, str(exc), 409) from exc
            execution = execute_attempt(
                folder / "attempt",
                workspace,
                approval,
                action=payload["action"],
                inventory_hosts=lookup,
                lock_root=payload["lock_root"],
                resources=payload["resources"],
                reservation_capability=reserved["capability"],
                connect=connect,
                disconnect=lambda conn: conn.disconnect(),
                checkpoint=lambda: validate(),
                on_event=event,
                route_connection=routed,
                endpoint_probe=probe,
                now=lambda: datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
            )
    # Snapshot only after the common executor releases the Operation lock.
    try:
        publish_snapshot(folder, workspace.operations_root.parent, workspace, check)
        prefix = (
            "operations/"
            + workspace.operation_root.relative_to(workspace.operations_root).as_posix()
        )
        return publish(
            folder,
            payload,
            check,
            prefix + "/" + RESULT_PATHS[payload["action"]],
            "",
            dict(
                managed=dict(
                    phase=payload["action"],
                    plan_job=payload["plan_job"],
                    change_id=workspace.change_id,
                    status=execution["status"]["result"],
                )
            ),
        )
    except WebUIError as exc:
        if (exc.code == "WEBUI_JOB_RESULT" and payload["action"] == "rollback"
                and execution["status"]["result"] == "ROLLED_BACK_PENDING_HEALTH"):
            raise RollbackPublicationError() from exc
        raise
