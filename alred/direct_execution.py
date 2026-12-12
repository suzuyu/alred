"""Single-attempt direct changes using the existing CLI transport/executors.

No retry, implicit save, or automatic rollback. Explicit post-push save is supported. Callers supply durable evidence,
current authorization checks and the exact cooperative device resources.
"""

from copy import deepcopy
import logging
import os
from pathlib import Path

from .direct_config_plan import validate, DirectConfigPlanError
from .managed_config import (
    redact_config_command,
    redact_config_execution_result,
    load_cli_error_allowlist,
)
from .operation import atomic_write_bytes
from .collection_catalog import encoded
from .runtime_locks import LockRoot
from .location_guard import LocationConfigError


def execute(
    folder,
    hosts,
    *,
    action,
    username,
    password,
    enable_secret="",
    lock_root,
    resources,
    reservation_capability=None,
    plan=None,
    configs=None,
    allow_cli_error_patterns=None,
    write_memory=False,
    location_changes=None,
    ssh_route=None,
    checkpoint,
    on_event,
    logger=None,
):
    """Persist dispatch before sending; retain device locks on partial/unknown.

    A caller must fix/validate IAM, inventory, host keys and confirmation before
    entry and in checkpoint. A checkpoint does not expire an already-owned lease.
    This function never consumes Web sessions, DBs or arbitrary shell commands.
    """
    from . import cli

    if action not in {"push", "save"} or not hosts:
        raise DirectConfigPlanError("投入または保存と対象機器を指定してください。")
    if type(write_memory) is not bool or (write_memory and action != "push"):
        raise DirectConfigPlanError("投入後保存は直接投入でのみ指定できます。")
    names = [h["hostname"] for h in hosts]
    if len(set(names)) != len(names) or len(set(resources)) != len(names):
        raise DirectConfigPlanError("対象機器と排他資源の対応を確認してください。")
    if action == "push":
        validate(
            plan,
            hosts,
            configs,
            username=username,
            allow_cli_error_patterns=allow_cli_error_patterns,
            **plan["options"],
        )
    elif (
        plan is not None or configs is not None or allow_cli_error_patterns is not None
    ):
        raise DirectConfigPlanError("保存処理に投入 Config は指定できません。")
    if write_memory and plan and plan["options"]["ignore_all_cli_errors"]:
        raise DirectConfigPlanError("全 CLI エラー無視と投入後保存は併用できません。")
    if location_changes is not None:
        if action != "push" or set(location_changes) != set(names):
            raise DirectConfigPlanError("location 検証対象と投入対象を一致させてください。")
        for name in names:
            if plan["hosts"][name]["commands"] != ["snmp-server location " + location_changes[name]["after"]]:
                raise DirectConfigPlanError("location 計画と投入コマンドが一致しません。")
    if ssh_route is not None:
        for host in hosts:
            options = host.get("_ssh_options") or cli.get_ssh_options()
            if options.get("sock") is not None or options.get("ssh_config_file"):
                raise DirectConfigPlanError("SSH route は既存 socket／SSH config と併用できません。")
            ssh_route.authorize(host["ip"], int(options.get("port", 22)))
    folder = Path(folder)
    if any(p.is_symlink() for p in [folder, *folder.parents]):
        raise DirectConfigPlanError("実行記録には symlink を使用できません。")
    folder.mkdir(mode=0o700, exist_ok=True)
    # An interrupted attempt must never become a new attempt in the same folder.
    fd = os.open(
        folder / "dispatch.started",
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(b"single-attempt\n")
        stream.flush()
        os.fsync(stream.fileno())
    result = dict(
        schema_version=1,
        action=action,
        status="NOT_STARTED",
        plan_id=plan["id"] if plan else None,
        hosts={n: dict(status="NOT_STARTED", last_command=None) for n in names},
    )

    result["automatic_save"] = write_memory
    if write_memory:
        result["push_hosts"] = result["hosts"]
        result["save_hosts"] = {
            n: dict(status="NOT_STARTED", last_command=None) for n in names
        }

    removed = [value for value in (password, enable_secret) if value]
    if plan:
        for entry in plan["hosts"].values():
            for command in entry["commands"]:
                removed.extend(redact_config_command(command)[1])

    def scrub(value):
        if isinstance(value, str):
            for secret in removed:
                value = value.replace(secret, "[REDACTED]")
            return value
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        return value

    def persist():
        atomic_write_bytes(folder, folder / "execution.json", encoded(scrub(result)))

    rules = []
    if allow_cli_error_patterns is not None:
        path = folder / "allow-errors.yaml"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(allow_cli_error_patterns)
            stream.flush()
            os.fsync(stream.fileno())
        rules = load_cli_error_allowlist(path)
    persist()
    checkpoint()
    lease = LockRoot(lock_root).acquire(
        resources, "device-write", reservation_capability=reservation_capability
    )
    dispatched = False
    completed = False
    active = None
    try:
        for phase in ["push", "save"] if write_memory else [action]:
            result["phase"] = phase
            if write_memory and phase == "save":
                result["hosts"] = result["save_hosts"]
            persist()
            for host in hosts:
                active = host["hostname"]
                checkpoint()
                if (
                    phase == "save"
                    and write_memory
                    and result["push_hosts"][active]["status"] == "NO_CHANGE"
                ):
                    result["hosts"][active]["status"] = "NO_CHANGE"
                    persist()
                    continue
                if phase == "push" and not plan["hosts"][active]["commands"]:
                    result["hosts"][active]["status"] = "NO_CHANGE"
                    persist()
                    continue
                result["hosts"][active]["status"] = "CONNECTING"
                persist()

                def event(kind, record):
                    nonlocal dispatched
                    # Mark uncertain BEFORE the downstream callback and transport.
                    # A failed journal write must stop dispatch, never skip evidence.
                    if kind in {"command_started", "save_started"}:
                        if reservation_capability:
                            from .runtime_reservations import Reservations
                            Reservations(LockRoot(lock_root)).begin_mutation(reservation_capability,
                                operation_ref="direct:" + Reservations(LockRoot(lock_root)).check(reservation_capability)["id"], resources=resources)
                        result["hosts"][active]["status"] = "UNKNOWN"
                        dispatched = True
                    safe = redact_config_execution_result({"commands": [record]})[
                        "commands"
                    ][0]
                    result["hosts"][active]["last_command"] = safe
                    persist()
                    on_event(active, kind, scrub(deepcopy(safe)))

                def received(hostname, evidence):
                    result["hosts"][hostname]["evidence"] = (
                        redact_config_execution_result(evidence)
                    )
                    persist()

                try:
                    if phase == "push":
                        status = cli.push_config_to_host(
                            host,
                            username,
                            password,
                            enable_secret,
                            plan["hosts"][active]["commands"],
                            logger or logging.getLogger(__name__),
                            cli_error_allowlist=rules,
                            ignore_all_cli_errors=plan["options"][
                                "ignore_all_cli_errors"
                            ],
                            result_callback=received,
                            checkpoint=checkpoint,
                            on_event=event,
                            **({"ssh_route": ssh_route} if ssh_route is not None else {}),
                            **({"location_change": location_changes[active]} if location_changes is not None else {}),
                        )
                    else:
                        cli.save_config_on_host(
                            host,
                            username,
                            password,
                            enable_secret,
                            logger or logging.getLogger(__name__),
                            result_callback=received,
                            checkpoint=checkpoint,
                            on_event=event,
                            **({"ssh_route": ssh_route} if ssh_route is not None else {}),
                        )
                        status = "SUCCESS"
                except cli.ConfigSaveError:
                    evidence = result["hosts"][active].get("evidence", {})
                    result["hosts"][active]["status"] = (
                        "FAILED" if evidence.get("status") == "FAILED" else "UNKNOWN"
                    )
                    result["status"] = "PARTIAL"
                    persist()
                    completed = True
                    return scrub(deepcopy(result))
                except cli.ConfigPushCliError:
                    result["hosts"][active]["status"] = "FAILED"
                    result["status"] = "PARTIAL"
                    persist()
                    completed = True
                    return scrub(deepcopy(result))
                result["hosts"][active]["status"] = status or "NO_CHANGE"
                persist()
                if status == "IGNORED_ERROR":
                    # Do not expand ignored errors into a successful all-device change.
                    result["status"] = "PARTIAL"
                    persist()
                    completed = True
                    return scrub(deepcopy(result))
        result["status"] = (
            "WARN"
            if any(
                v["status"] == "WARN"
                for records in (result["hosts"], result.get("push_hosts", {}))
                for v in records.values()
            )
            else "SUCCESS"
        )
        persist()
        completed = True
        lease.release()
        return scrub(deepcopy(result))
    except LocationConfigError as exc:
        exc.mutation_not_started = not dispatched
        raise
    finally:
        if not completed:
            result["status"] = "UNKNOWN" if dispatched else "NOT_STARTED"
            if active and result["hosts"][active]["status"] == "CONNECTING":
                result["hosts"][active]["status"] = "NOT_STARTED"
            # Preserve the exception rather than pretending to return a completed
            # result. If persistence fails, the earlier UNKNOWN record and lock
            # remain evidence for manual recovery.
            persist()
            if not dispatched:
                lease.release()
