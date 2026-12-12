"""New device jobs keep Operation evidence under its owning Fabric."""
from pathlib import Path
from ..operation import open_operation_workspace
from .config import WebUIError


def enabled(payload):
    return payload.get('operation_layout') == 1 and payload.get('input_source') == 'device'


def configure(folder, payload, argv):
    if not enabled(payload):
        return
    fid = payload['shared_fabric_id']
    root = Path(payload['project_root']) / 'fabrics' / fid / 'operations'
    if root.is_symlink() or any(p.is_symlink() for p in root.parents):
        raise WebUIError('WEBUI_JOB_RESULT', 'Fabric 保存先を確認してください。', 409)
    job = folder.parent.parent.name if folder.parent.name == 'fabrics' else folder.name
    if payload.get('purpose') == 'after':
        root = root / 'comparisons' / job
        root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        from .health_followup import clone_before
        clone_before(folder, payload, str(root))
    else:
        argv[argv.index('--change-id') + 1] = 'WEB-' + job
    argv[argv.index('--operations-root') + 1] = str(root)
    payload['shared_operation'] = dict(root=str(root), change_id=argv[argv.index('--change-id') + 1])


def workspace(payload):
    source = payload['shared_operation']
    return open_operation_workspace(source['root'], source['change_id'])


def members(payload):
    if not payload.get('shared_operation'):
        return []
    operation = workspace(payload)
    prefix = 'operations/' + operation.operation_root.relative_to(operation.operations_root).as_posix()
    return [(p, prefix + '/' + p.relative_to(operation.operation_root).as_posix(),
             dict(payload['shared_operation'], member=p.relative_to(operation.operation_root).as_posix()))
            for p in sorted(operation.operation_root.rglob('*')) if p.is_file() and not p.is_symlink()]
