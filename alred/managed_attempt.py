"""One durable managed attempt around shared CLI executors and device locks.

Authentication and authorization remain caller responsibilities. This adapter
has no Web DB/session dependency and does not implement another SSH transport.
"""

from copy import deepcopy
import os
from pathlib import Path

from .collection_catalog import encoded
from .managed_operation import (
    execute_approved_apply,
    execute_approved_save,
    execute_approved_rollback,
    execute_approved_rollback_save,
)
from .operation import (
    OperationLock,
    atomic_write_bytes,
    load_operation_metadata,
    transition_workflow,
    transition_operation,
)
from .runtime_locks import LockRoot


SUCCESS = {
    "APPLIED_PENDING_HEALTH",
    "APPLIED_AND_VERIFIED",
    "ROLLED_BACK_PENDING_HEALTH",
    "ROLLED_BACK_AND_SAVED",
}


from .managed_route import CheckedConnection


def execute(
    folder,
    workspace,
    approval,
    *,
    action,
    inventory_hosts,
    lock_root,
    resources,
    connect,
    disconnect,
    checkpoint,
    on_event,
    now,
    reservation_capability=None,
    save_command="copy running-config startup-config",
    success_marker=None,
    route_connection=None,
    endpoint_probe=None,
):
    if action not in {"apply", "save", "rollback", "save-rollback"}:
        raise ValueError("Unsupported managed phase")
    if (
        not inventory_hosts
        or len(resources) != len(set(resources))
        or len(resources) != len(inventory_hosts)
    ):
        raise ValueError("Managed targets and device resources must match")
    folder = Path(folder)
    if any(p.is_symlink() for p in [folder, *folder.parents]):
        raise ValueError("Attempt path must not contain a symlink")
    checkpoint()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(
        os.open(
            folder / "dispatch.started",
            os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY,
            0o600,
        ),
        "wb",
    ) as stream:
        stream.write(b"single-managed-attempt\n")
        stream.flush()
        os.fsync(stream.fileno())
    record = dict(
        schema_version=1,
        change_id=workspace.change_id,
        action=action,
        status="NOT_STARTED",
    )

    def persist():
        atomic_write_bytes(folder, folder / "attempt.json", encoded(record))

    persist()
    dispatched = False

    def event(host, kind, item):
        nonlocal dispatched
        if kind in {"command_started", "save_started"} and not str(item.get("command", "")).lstrip().lower().startswith("show "):
            if reservation_capability:
                from .runtime_reservations import Reservations
                Reservations(LockRoot(lock_root)).begin_mutation(reservation_capability,
                    operation_ref=str(workspace.operation_root), resources=resources)
            dispatched = True
            record.update(status="UNKNOWN", host=host)
            persist()  # Durable uncertainty precedes journal and transport.
        on_event(host, kind, deepcopy(item))

    def guarded_connect(host):
        checkpoint()
        return CheckedConnection(connect(host), host, checkpoint, on_event)

    def guarded_disconnect(connection):
        disconnect(
            connection.connection
            if isinstance(connection, CheckedConnection)
            else connection
        )

    with OperationLock(workspace, "managed-attempt-" + action) as operation_lock:
        checkpoint()
        lease = LockRoot(lock_root).acquire(
            resources, "device-write", reservation_capability=reservation_capability
        )
        complete = False
        try:
            options = dict(
                plan_path=workspace.operation_root / "plan/execution-plan.json",
                rollback_plan_path=workspace.operation_root / "plan/rollback-plan.json",
                inventory_hosts=inventory_hosts,
                connect=guarded_connect,
                disconnect=guarded_disconnect,
                lock=operation_lock,
                now=now,
                checkpoint=checkpoint,
                on_event=event,
                route_connection=route_connection,
            )
            if action == "apply":
                from .runtime_dispatch import dependency_scope, execution as dispatch_execution
                with dependency_scope(lease, inventory_hosts, workspace.operation_root.resolve()), dispatch_execution(
                    lease.root, reservation_capability, resources, str(workspace.operation_root.resolve())
                ):
                    execution = execute_approved_apply(workspace, approval, endpoint_probe=endpoint_probe, **options)
            elif action == "rollback":
                execution = execute_approved_rollback(
                    workspace,
                    approval,
                    current_snapshot_path=workspace.operation_root
                    / "health/after/snapshot.json",
                    **options,
                )
            else:
                executor = (
                    execute_approved_save
                    if action == "save"
                    else execute_approved_rollback_save
                )
                execution = executor(
                    workspace,
                    approval,
                    after_snapshot_path=workspace.operation_root
                    / "health"
                    / ("after" if action == "save" else "rollback")
                    / "snapshot.json",
                    save_command=save_command,
                    success_marker=success_marker,
                    **options,
                )
            result = execution["status"]["result"]
            record.update(status=result)
            persist()
            complete = True
            if result in SUCCESS or not dispatched:
                lease.release()
            return execution
        finally:
            if not complete:
                record.update(status="UNKNOWN" if dispatched else "NOT_STARTED")
                persist()
                if not dispatched:
                    lease.release()
                spec = load_operation_metadata(workspace.operation_root)["spec"]
                target = {
                    "apply_running": "device_state_unknown"
                    if dispatched
                    else "apply_failed",
                    "rollback_running": "rollback_required",
                    "save_running": "save_failed",
                }.get(spec["workflow_state"])
                if target:
                    transition_workflow(
                        workspace,
                        target,
                        lock=operation_lock,
                        reason="managed_attempt_interrupted",
                        now=now(),
                    )
                if spec["lifecycle"] == "running":
                    transition_operation(
                        workspace,
                        "state_unknown" if dispatched else "failed",
                        lock=operation_lock,
                        reason="managed_attempt_interrupted",
                        now=now(),
                    )
