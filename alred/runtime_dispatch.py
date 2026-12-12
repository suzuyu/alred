"""Dispatch fencing shared by CLI and Web, independent of login state."""

from contextlib import contextmanager
from contextvars import ContextVar

_active = ContextVar("alred_runtime_dispatch", default=None)
_dependencies = ContextVar("alred_dependency_scope", default=None)


@contextmanager
def dependency_scope(lease, hosts, operation_ref):
    """Bind the actual acquired device lease, never a caller-supplied boolean."""
    token = _dependencies.set(
        (lease, frozenset(hosts), str(operation_ref), dict(lease.held) if lease else {})
    )
    try:
        yield
    finally:
        _dependencies.reset(token)


def require_dependencies(hosts, operation_ref):
    from .runtime_locks import LockError

    binding = _dependencies.get()
    if not binding or binding[0] is None:
        raise LockError(
            "RUNTIME_LOCK_INPUT", "全 Fabric の依存確認には機器排他が必要です。"
        )
    lease, covered, reference, fixed = binding
    if (
        not set(hosts) <= covered
        or reference != str(operation_ref)
        or len(fixed) != len(covered)
        or lease.held != fixed
        or not fixed
    ):
        raise LockError(
            "RUNTIME_LOCK_INPUT", "依存確認の機器範囲・Operation と排他が一致しません。"
        )
    with lease.root.guard():
        if any(
            item.get("document", {}).get("operation") != "device-write"
            or lease.root.read(lease.root.path(resource)) != item
            for resource, item in lease.held.items()
        ):
            raise LockError(
                "RUNTIME_LOCK_INPUT", "依存確認中に機器排他が変更されています。"
            )


@contextmanager
def execution(root, capability, resources, operation_ref):
    token = _active.set((root, capability, resources, operation_ref))
    try:
        yield
    finally:
        _active.reset(token)


def mutation():
    binding = _active.get()
    if binding and binding[1]:
        from .runtime_reservations import Reservations

        root, capability, resources, reference = binding
        Reservations(root).begin_mutation(
            capability, resources=resources, operation_ref=reference
        )


def require_planning_reservation(evidence, operation_ref):
    """A public route plan cannot migrate to another reservation generation."""
    if evidence is None:
        return
    from .runtime_locks import LockError
    from .runtime_reservations import Reservations

    binding = _active.get()
    if not binding or not binding[1]:
        raise LockError("RUNTIME_RESERVATION_REQUIRED", "計画時と同じ変更予約が必要です。")
    root, capability, resources, reference = binding
    item = Reservations(root).check(capability)
    if (item["id"] != evidence.get("reservation_id")
            or sorted(resources) != evidence.get("resources")
            or item["resources"] != evidence.get("resources")
            or reference != str(operation_ref)):
        raise LockError("RUNTIME_RESERVATION_CONFLICT", "変更予約が変わりました。新しい Before から再計画してください。")
