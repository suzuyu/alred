"""Pinned managed health follow-up using the existing CLI collector/evaluators.

The API caller supplies already authorized observation hosts and a revalidated
reservation capability. This module neither grants permissions nor sends config.
"""

import json
import threading
from pathlib import Path

from ..health.execution_context import (
    load_health_execution_context,
    HealthExecutionContextError,
)
from ..inventory import load_inventory_data
from ..operation import load_operation_metadata, OperationStateError
from ..runtime_config import load_runtime_config


def prepare(
    workspace,
    *,
    phase,
    observation_hosts,
    username,
    password,
    enable_secret="",
    reservation_capability,
    checkpoint,
    bastion_session=None,
    authorize_route_acceptance=None,
    verify_foundation_after=None,
    endpoint_probe=None,
):
    from .. import cli
    import yaml

    states = {
        "after": {"apply_completed", "after_completed", "rollback_required", "after_running"},
        "rollback": {"rolled_back", "rollback_health_failed"},
    }
    if phase not in states:
        raise ValueError("Unsupported managed health phase")
    checkpoint()
    if (
        load_operation_metadata(workspace.operation_root)["spec"]["workflow_state"]
        not in states[phase]
    ):
        raise OperationStateError(
            "managed health requires a completed apply or rollback"
        )
    context = load_health_execution_context(workspace.operation_root)
    if context is None or context["spec"]["input_mode"] != "collect":
        raise HealthExecutionContextError(
            "managed health requires a fixed device collection context"
        )
    spec = context["spec"]
    connection = spec["collection"]
    if (
        connection["transport"] != "ssh"
        or not connection.get("ssh_known_hosts")
        or not connection.get("runtime_config")
        or spec["authentication"]["credentials_file"]
    ):
        raise HealthExecutionContextError(
            "managed health requires pinned SSH keys, runtime mapping and runtime-only credentials"
        )
    if not username.strip() or not password or not reservation_capability:
        raise HealthExecutionContextError(
            "managed health requires runtime credentials and an active reservation"
        )
    args = cli.build_parser().parse_args(
        [
            "health-check",
            phase,
            "--collect",
            "--change-id",
            workspace.change_id,
            "--operations-root",
            str(workspace.operations_root),
            "--username",
            username,
        ]
    )
    if bastion_session is not None:
        args._trusted_bastion = bastion_session
    args.password, args.enable_secret = password, enable_secret
    args._runtime_credentials_only = True
    args._route_communication_runner = endpoint_probe
    if endpoint_probe is not None:
        from ..desired_route_preflight import inputs
        from ..desired_result import _document
        root = workspace.operation_root.resolve()
        fixed_review = inputs(workspace, _document(root, "plan/execution-plan.json"))
        args._ds07_rt_evidence = (fixed_review or {}).get("ds05a_coverage", {}).get("origin") == "webui-ds07"
    args._catalog_registration_managed = True
    args._health_sites_default_disabled = True
    args._collection_checkpoint = checkpoint
    args._authorize_route_acceptance = authorize_route_acceptance
    args._verify_foundation_after = verify_foundation_after
    args._reservation_capability = reservation_capability
    if phase == "after":
        # Every explicit Web request is an immutable collection attempt.
        args.retry = True
    cli._apply_health_followup_execution_context(args, workspace)
    # Interactive prompts and implicit CWD credentials cannot replace this job's
    # submitted credentials. Web before contexts must also be noninteractive.
    if args.ask_pass or args.ask_become_pass or args.credentials:
        raise HealthExecutionContextError(
            "managed health cannot inherit interactive or file-based authentication"
        )
    rows = load_inventory_data(yaml.safe_load(Path(args.hosts).read_bytes()))
    if {row["hostname"] for row in rows} != set(observation_hosts):
        raise HealthExecutionContextError(
            "fixed observation inventory differs from the authorized before hosts"
        )
    runtime = load_runtime_config(args.runtime_config)
    runtime.resources(rows)
    args._resolved_runtime_config = runtime
    return args


def execute(workspace, **options):
    from .. import cli

    args = prepare(workspace, **options)
    check = options["checkpoint"]
    check()
    args.func(args)
    check()
    root = workspace.operation_root
    if options["phase"] == "after":
        evaluate = cli.build_parser().parse_args(
            [
                "overlay-check",
                "evaluate",
                "--operations-root",
                str(workspace.operations_root),
                "--change-id",
                workspace.change_id,
            ]
        )
        if not args.retry:
            evaluate.func(evaluate)
        result_path = root / "overlay/health-result.json"
        common_path = root / "health/report/health-result.json"
    else:
        result_path = root / "rollback/verification.json"
        common_path = root / "health/rollback-report/health-result.json"
    check()
    return dict(
        state=load_operation_metadata(root)["spec"]["workflow_state"],
        result=json.loads(result_path.read_bytes()),
        health=json.loads(common_path.read_bytes()),
        collection=getattr(args, "_collection_result", None),
    )


from .managed_changes import ManagedChanges, context  # noqa: E402
from .overlay_operations import fail  # noqa: E402


class ManagedHealthChanges(ManagedChanges):
    kind = "managed-health"
    audit_prefix = "overlay.health"

    @staticmethod
    def fixed_connection_hosts(source, workspace, body):
        observers = set(source["before_ref"]["hosts"])
        if set(body.targets) != observers:
            fail("Before で固定した全観測対象を選択してください。", 422)
        return observers

    @staticmethod
    def require_write(db, payload):
        from .device_access import enabled

        if not enabled(db, payload["access_key"]):
            fail("ヘッダーで機器の読み取りアクセスを許可してください。", 403)

    def decorate_payload(self, db, actor, body, payload):
        if (
            body.action not in {"after", "verify-rollback"}
            or body.configs
            or body.write_memory
            or body.force
            or body.include_line_vty_config
            or body.ignore_all_cli_errors
            or body.allow_cli_error_patterns
        ):
            fail(
                "managed 正常性確認は固定観測対象の読み取り収集だけを実行します。", 422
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
        if db.execute("SELECT 1 FROM jobs WHERE json_extract(payload,'$.plan_job')=? AND state IN ('queued','running','cancel_requested','unknown') LIMIT 1", (body.plan_job,)).fetchone():
            fail("この計画の工程が実行中または結果不明です。状態確認を完了してから再実行してください。")
        if (
            source["project"] != payload["project"]
            or source["scope_id"] != body.scope_id
        ):
            fail("計画と収集対象の範囲が一致しません。", 403)
        if {r["hostname"] for r in payload["rows"]} != set(
            source["before_ref"]["hosts"]
        ):
            fail("before で固定した全観測対象を選択してください。", 422)
        from .managed_changes import verify_before_route
        if source.get("before_lab_runtime") != payload.get("lab_runtime"):
            fail("Before 収集時の稼働先と一致しません。")
        verify_before_route(workspace, payload)
        fixed = load_health_execution_context(workspace.operation_root)
        connection = (fixed or {}).get("spec", {}).get("collection") or {}
        if (
            connection.get("ssh_port", 22) != body.ssh_port
            or connection.get("ssh_known_hosts", {}).get("sha256")
            != "sha256:" + payload["known_hosts_sha256"]
        ):
            fail(
                "before の SSH ポート・公開ホスト鍵と一致しません。固定接続条件を確認してください。"
            )
        from .collection_catalog import storage_policy

        payload.update(
            mutation=False,
            action=body.action,
            purpose="after" if body.action == "after" else "rollback",
            profiles=source["before_ref"]["profiles"],
            before_ref=source["before_ref"],
            plan_job=body.plan_job,
            approval_sha256=receipt["sha256"],
            operation_root=str(workspace.operations_root),
            managed_operation=str(workspace.operation_root),
            change_id=workspace.change_id,
            observation_scopes=source["observation_scopes"],
            config_storage_policy=storage_policy(payload["project_root"]),
        )
        if source.get("lab_probe"):
            payload["lab_probe"] = source["lab_probe"]
        if not self.jobs.permitted(db, actor["user_id"], payload):
            fail("観測対象全台の収集・原文参照権限が必要です。", 403)

    def cli(self, folder, payload, body):
        return cli_command(payload, body)


def cli_command(payload, body):
    if payload.get("bastion") or payload.get("lab_probe"):
        return ""  # Preserve the fixed Web origin instead of advertising an invalid CLI.
    import shlex

    common = [
        "--operations-root",
        payload["operation_root"],
        "--change-id",
        payload["change_id"],
    ]
    collect = [
        "alred",
        "health-check",
        payload["purpose"],
        "--collect",
        *common,
        "--username",
        body["username"],
        "--ask-pass",
    ]
    from .bastion_execution import cli_options
    collect += cli_options(payload.get("bastion"))
    if payload["purpose"] == "after":
        collect.append("--retry")
    if body["use_enable"]:
        collect.append("--ask-become-pass")
    return (
        "cd "
        + shlex.quote(payload["cli_cwd"])
        + " &&\n"
        + shlex.join(collect)
    )


def execute_job(jobs, folder, payload, check, journal, credentials):
    from .direct_changes import connection_context
    from .project_inventory import ProjectInventory
    from .overlay_plans import publish_snapshot
    from .offline_analysis import publish
    from .collection_progress import CollectionProgress

    inventory = ProjectInventory(jobs.iam, jobs)
    actor = {"user_id": payload["owner"]}

    # Host threads must not queue writer checkpoints behind each other's
    # approval reads on SQLite installations using the rollback journal.
    guard = threading.Lock()

    def validate(starting=False):
        with guard:
            return validate_current(starting)

    def validate_current(starting):
        check()
        with jobs.store.read_snapshot() as db:
            source, workspace, receipt, _ = context(
                jobs,
                inventory,
                db,
                actor,
                payload["plan_job"],
                starting=starting,
                action=payload["action"],
            )
            if (
                source.get("before_lab_runtime") != payload.get("lab_runtime")
                or receipt["sha256"] != payload["approval_sha256"]
                or source.get("lab_probe") != payload.get("lab_probe")
                or str(workspace.operation_root) != payload["managed_operation"]
            ):
                fail("固定した承認・Operation が変わりました。")
            return workspace

    workspace = validate(starting=True)
    _, _, reserved = connection_context(jobs, folder, payload, credentials)
    progress = CollectionProgress(jobs.store.state, folder.name, payload["rows"])

    from ..collection_control import CollectionStopped

    class Interrupted(CollectionStopped):
        def __init__(self, cause):
            self.cause = cause
            super().__init__("managed follow-up guard interrupted")

    def checkpoint():
        try:
            validate()
        except Exception as exc:
            # Per-host collection catches Exception to record command failures.
            # Authorization/cancellation must instead stop the whole phase.
            raise Interrupted(exc) from exc

    connection_results = {}
    expected_hosts = {r["hostname"] for r in payload["rows"]}

    def connection_result(*, host, ok, stage):
        if host in expected_hosts:
            connection_results[host] = (ok, stage)

    checkpoint.event = progress.event
    checkpoint.console = journal.append
    checkpoint.connection_result = connection_result

    def authorize_route_acceptance(record):
        from .after_health_review import receipt_matches, validate_actor
        from .overlay_operations import OverlayOperations
        from .config import WebUIError
        with jobs.store.transaction() as db:
            ops = OverlayOperations(inventory, jobs)
            row, source, _, _ = ops.resolve(db, actor, payload["plan_job"])
            if not receipt_matches(db, row["id"], record):
                raise WebUIError("WEBUI_AFTER_REVIEW", "観測受入の監査記録を確認できません。", 409)
            validate_actor(ops, db, row, source, record)

    def verify_foundation_after(work, attempt, lock):
        from datetime import datetime, timezone
        from ..lab_src_foundation import publish_observation
        from ..project import Project
        from .overlay_operations import OverlayOperations

        checkpoint()
        with jobs.store.read_snapshot() as db:
            ops = OverlayOperations(inventory, jobs)
            row, source, _, _ = ops.resolve(db, actor, payload["plan_job"])
            ops.authorized_accept(db, actor, row, source)
        return publish_observation(work, Project(payload["project_root"]), jobs.store.path, None,
                                   datetime.fromtimestamp(jobs.store.clock(), timezone.utc),
                                   lock=lock, pending_attempt=attempt)

    try:
        from types import SimpleNamespace
        from .bastion_execution import execution as bastion_execution
        args = SimpleNamespace()
        from .lab_route_probe import operation_runner
        with bastion_execution(args, payload, credentials, checkpoint), operation_runner(
            payload.get("lab_probe"), workspace, checkpoint, poll=check
        ) as probe:
            outcome = execute(
                workspace,
                phase=payload["purpose"],
                observation_hosts=[r["hostname"] for r in payload["rows"]],
                username=payload["username"],
                password=credentials["password"],
                enable_secret=credentials.get("enable_secret", ""),
                reservation_capability=reserved["capability"],
                checkpoint=checkpoint,
                bastion_session=getattr(args, "_trusted_bastion", None),
                authorize_route_acceptance=authorize_route_acceptance,
                verify_foundation_after=verify_foundation_after,
                endpoint_probe=probe,
            )
    except Interrupted as exc:
        raise exc.cause from exc
    except SystemExit as exc:
        from .config import WebUIError

        if expected_hosts and set(connection_results) == expected_hosts and all(not ok for ok, _ in connection_results.values()):
            if all(stage == "auth" for _, stage in connection_results.values()):
                raise WebUIError(
                    "WEBUI_MANAGED_HEALTH_AUTH",
                    "観測対象すべてで SSH 認証に失敗しました。機器用ユーザー名・パスワードと機器側の認証状態を確認し、正常性確認を再実行してください。WebUI のログイン情報とは別です。",
                    409,
                ) from exc
            raise WebUIError(
                "WEBUI_MANAGED_HEALTH_CONNECTION",
                "観測対象すべてで接続前チェックに失敗しました。機器の稼働・SSH 接続経路・ホスト鍵・認証情報を確認し、正常性確認を再実行してください。",
                409,
            ) from exc
        raise WebUIError(
            "WEBUI_MANAGED_HEALTH",
            "固定した観測対象の収集・判定を完了できません。Operation のログと入力条件を確認してください。自動再試行はしません。",
            409,
        ) from exc
    finally:
        progress.close()
    publish_snapshot(folder, workspace.operations_root.parent, workspace, check)
    path = (
        "operations/"
        + workspace.operation_root.relative_to(workspace.operations_root).as_posix()
        + (
            "/health/report/health-result.json"
            if payload["purpose"] == "after"
            else "/health/rollback-report/health-result.json"
        )
    )
    return publish(
        folder,
        payload,
        check,
        path,
        cli_command(payload, payload),
        dict(
            assessment=outcome["health"]["result"],
            counts=outcome["health"]["counts"],
            collection=outcome["collection"],
            managed_health=dict(
                state=outcome["state"],
                overlay=(
                    outcome["result"]["result"]
                    if payload["purpose"] == "after"
                    else outcome["result"]["status"]["result"]
                ),
            ),
        ),
    )
