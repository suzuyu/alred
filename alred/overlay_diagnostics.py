"""Standalone offline Overlay evaluation in a new, isolated operation root."""

import argparse
import os
from pathlib import Path

from .operation import create_operation_workspace
from .health.overlay_evaluator import OverlayEvaluationError


def standalone(args, *, check=lambda: None):
    from .cli import (
        _load_snapshot_file,
        cmd_overlay_check_discover,
        cmd_overlay_check_evaluate,
    )

    if not args.before or not args.after or args.change_id or args.recheck:
        raise OverlayEvaluationError(
            "standalone requires --before/--after and excludes --change-id/--recheck"
        )
    check()
    before, after = _load_snapshot_file(args.before), _load_snapshot_file(args.after)
    if (
        before["phase"] != "before"
        or after["phase"] != "after"
        or before["change_id"] != after["change_id"]
        or before["profile_sha256"] != after["profile_sha256"]
        or set(before["hosts"]) != set(after["hosts"])
    ):
        raise OverlayEvaluationError(
            "before/after phase, change ID, profile or hosts do not match"
        )
    root = Path(args.operations_root)
    if root.exists() and any(root.iterdir()):
        raise OverlayEvaluationError(
            "standalone requires a new or empty --operations-root; existing operations are not modified"
        )
    if any(p.is_symlink() for p in [root, *root.parents]):
        raise OverlayEvaluationError(
            "standalone operations root must not contain symlinks"
        )
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(
            root / ".standalone",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except FileExistsError as exc:
        raise OverlayEvaluationError(
            "standalone operations root is already reserved"
        ) from exc
    try:
        os.write(fd, b"Standalone diagnostic; retained after success or failure.\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    workspace = create_operation_workspace(root, change_id=before["change_id"])
    check()
    expected = args.change_set
    if not expected:
        cmd_overlay_check_discover(
            argparse.Namespace(
                before=args.before,
                after=args.after,
                operations_root=str(root),
                device_groups=None,
            )
        )
        expected = str(workspace.operation_root / "overlay/discovered-changes.yaml")
    check()
    evaluate = argparse.Namespace(**vars(args))
    evaluate.standalone = False
    evaluate.change_set = expected
    status = cmd_overlay_check_evaluate(evaluate)
    check()
    return workspace, status
