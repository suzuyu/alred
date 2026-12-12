"""Trusted reservation boundary for fresh route-leak execution planning."""

from datetime import datetime, timezone
from pathlib import Path

from .desired_state import fail
from .runtime_locks import LockRoot
from .runtime_reservations import Reservations


class PlanningFence:
    """Private adapter value: never accept root/capability/resources from HTTP."""

    def __init__(
        self, root, ident, capability, resources, operation_root, *, reservations=None
    ):
        self.reservations = reservations or Reservations(LockRoot(root))
        self.ident, self.capability = ident, capability
        self.resources = sorted(resources)
        self.operation_root = str(Path(operation_root).resolve())
        self.initial = self._current()
        self.not_before = datetime.fromtimestamp(
            self.initial["created_at"], timezone.utc
        ).isoformat()

    @classmethod
    def authorized_context(cls, context, operation_root):
        """Revalidate a private server-created job context without copying a token."""
        value = cls.__new__(cls)
        value.reservations = Reservations(LockRoot(context["root"]))
        value.ident, value.capability = context["id"], None
        value.resources = sorted(context["resources"])
        value.owner = context["owner"]
        value.operation_root = str(Path(operation_root).resolve())
        value.initial = value._current()
        value.not_before = datetime.fromtimestamp(
            value.initial["created_at"], timezone.utc
        ).isoformat()
        if value.not_before != context["started_at"]:
            fail("計画の変更予約開始日時が変わりました。", "DESIRED_STALE")
        return value

    def _current(self):
        if self.capability is None:
            item = next(
                (i for i in self.reservations.listing() if i["id"] == self.ident), None
            )
            if (
                not item
                or not item["active"]
                or item["owner"] != self.owner
                or item["work_active"]
            ):
                fail(
                    "計画時の変更予約が失効・使用中です。Before と予約を確認してください。",
                    "DESIRED_STALE",
                )
        else:
            item = self.reservations.check(self.capability)
        if (
            item["id"] != self.ident
            or item["resources"] != self.resources
            or item["protection"] != "preflight"
            or item.get("mutation_at") is not None
        ):
            fail(
                "変更未開始の同じ Fabric 全機器の変更予約が必要です。",
                "DESIRED_CONFLICT",
            )
        reference = (
            self.reservations.work_reference(self.ident, self.capability)
            if self.capability is not None
            else None
        )
        if reference not in {None, self.operation_root}:
            fail("変更予約が別の作業で使用されています。", "DESIRED_CONFLICT")
        return item

    def check(self):
        current = self._current()
        if any(
            current[k] != self.initial[k] for k in ("id", "created_at", "resources")
        ):
            fail("計画中に変更予約の世代・対象が変わりました。", "DESIRED_STALE")
        return self.not_before

    def evidence(self):
        self.check()
        return dict(
            reservation_id=self.ident,
            started_at=self.not_before,
            resources=self.resources,
        )


def cli_fence(store, candidate, workspace, *, inventory_path, runtime_path, work_lease):
    import yaml
    from .inventory import load_inventory_data
    from .runtime_config import load_runtime_config
    from .overlay_work_lease import read

    if not work_lease or not runtime_path:
        fail(
            "ルートリーク計画には --work-lease と --runtime-config が必要です。",
            "DESIRED_INCOMPLETE",
        )
    reservations, work = read(work_lease)
    runtime = load_runtime_config(str(runtime_path))
    hosts = load_inventory_data(yaml.safe_load(Path(inventory_path).read_text()))
    selected = [h for h in hosts if h["hostname"] in candidate["devices"]]
    if (
        runtime is None
        or str(runtime.root) != work["root"]
        or set(candidate["devices"]) != {h["hostname"] for h in selected}
        or work["operation_ref"] != str(workspace.operation_root.resolve())
    ):
        fail(
            "同じ Operation・Fabric 全体の固定台帳と作業排他が必要です。",
            "DESIRED_CONFLICT",
        )
    return PlanningFence(
        runtime.root,
        work["id"],
        work["capability"],
        runtime.resources(selected),
        workspace.operation_root,
        reservations=reservations,
    )
