"""Open the dedicated, pinned lab endpoint server independently of the device route."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import yaml

from .desired_state import fail
from .route_probe_linux import LinuxNamespaceProbe
from .ssh_bastion_cli import configured


@contextmanager
def open_probe(args, project, communication, *, context_bytes=None):
    context_file = getattr(args, "lab_endpoint_context", None)
    if not context_file:
        yield getattr(args, "_route_communication_runner", None)
        return
    from .desired_cli import read

    if not communication:
        fail("端点確認には固定した通信 plan が必要です。")
    with project.locked(readonly=True) as db:
        meta = project.meta(db)
    if meta["environment"].lower() != "lab":
        fail("端点照合の対象には lab Project を指定してください。")
    path = Path(context_file)
    try:
        document = yaml.safe_load(context_bytes if context_bytes is not None else read(path))
    except yaml.YAMLError:
        fail("端点照合 YAML の構文を確認してください。")
    if (
        not isinstance(document, dict)
        or set(document) != {"ssh_profiles", "ssh_route", "bindings"}
        or not all(
            isinstance(document[k], str) and document[k]
            for k in ("ssh_profiles", "ssh_route")
        )
    ):
        fail("端点照合 YAML に ssh_profiles、ssh_route、bindings を指定してください。")
    options = SimpleNamespace(
        ssh_bastion_profiles=path.parent / document["ssh_profiles"],
        ssh_bastion_route=document["ssh_route"],
        bastion_auth="stored-key",
    )
    with configured(options, purpose="server", project_identity=meta["id"]) as session:
        yield LinuxNamespaceProbe(session, communication, document["bindings"])


@contextmanager
def apply_probe(args, workspace, plan):
    if not getattr(args, "lab_endpoint_context", None):
        yield getattr(args, "_route_communication_runner", None)
        return
    from .desired_result import _document
    from .desired_route_preflight import inputs
    from .project import Project

    root = workspace.operation_root.resolve()
    review = inputs(workspace, plan)
    if not review or "lab_measured_endpoints" not in review:
        fail("この計画にはラボ端点の作業前照合が含まれていません。")
    context = _document(root, plan["artifacts"]["desired_context"])
    project_root = Path(context["project_root"]).resolve()
    if not root.is_relative_to(project_root):
        fail("通信端点の Project と Operation が一致しません。", "DESIRED_CONFLICT")
    with open_probe(
        args,
        Project(project_root),
        review["forwarding_verification"]["communication_plan"],
    ) as probe:
        yield probe


def collect_health(args, collect):
    """Attach the approved endpoint probe to each observation of a direct lab collection."""
    from copy import copy
    from .desired_result import _document
    from .operation import open_operation_workspace
    from .overlay_work_lease import bound_lease

    if (args.health_check_command not in {"after", "rollback"} or not args.change_id
            or not args.collect or args.input or not args.work_lease):
        fail("ラボの通信確認には After／切り戻しの --collect、作業 ID、作業予約が必要です。")
    work = open_operation_workspace(args.operations_root, args.change_id)
    reservations, lease = bound_lease(args.work_lease, work)
    plan = _document(work.operation_root.resolve(), "plan/execution-plan.json")

    def fence():
        item = reservations.check(lease["capability"])
        if (item.get("mutation_at") is None
                or reservations.work_reference(item["id"], lease["capability"]) != str(work.operation_root.resolve())):
            fail("投入した作業と通信確認の予約を照合できません。", "DESIRED_STALE")

    fence()
    with apply_probe(args, work, plan) as probe:
        probe.check = fence
        run = copy(args)
        run.lab_endpoint_context = None
        run._route_communication_runner = probe
        from .cli import apply_password_prompt_options
        apply_password_prompt_options(run)
        return collect(run)
