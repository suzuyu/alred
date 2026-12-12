"""Restore compatibility outputs if rollback verification publication fails."""

from contextlib import contextmanager
import json
import secrets
import shutil

from .operation import atomic_write_bytes, OperationStateError
from .overlay_health_retry import _publication_backup, _restore_publication, _publication_path


@contextmanager
def publishing(workspace, attempt_dir, report_dir, verification_dir):
    root = workspace.operation_root.resolve()
    phase_root = root / "health/rollback"
    report_root = root / "health/rollback-report"
    verification_root = verification_dir.absolute().parent.parent
    names = {"health/rollback/current.json", str((verification_root / "verification-current.json").relative_to(root))}
    for source, destination, excluded in (
        (attempt_dir, phase_root, {"result.json", "resolved-profiles.yaml"}),
        (report_dir, report_root, set()),
        (verification_dir, verification_root, set()),
    ):
        for child in source.iterdir():
            if child.name not in excluded | {"attempts", "route-diff-attempts"}:
                names.add(str((destination / child.name).relative_to(root)))
    backup = root / "health/rollback-publications" / ("publication-" + secrets.token_hex(12))
    links = {}
    for name in list(names):
        path = root / name
        _publication_path(root, path)
        if path.is_symlink():
            # The report publisher owns only this bounded directory link.
            if path.name != "route_diff" or not path.resolve().is_relative_to(root):
                raise OperationStateError("切り戻し成果物の公開先リンクが作業範囲外です。")
            links[name] = str(path.readlink())
            names.remove(name)
    previous = _publication_backup(root, backup, sorted(names))
    atomic_write_bytes(root, backup / "manifest.json", json.dumps(dict(files=previous, links=links), sort_keys=True).encode())
    try:
        yield
    except BaseException:
        _restore_publication(root, backup, previous)
        for name, target in links.items():
            path = root / name
            _publication_path(root, path)
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            path.symlink_to(target, target_is_directory=True)
        raise
