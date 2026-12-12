"""Resolve legacy job-relative and portable Operation artifact references."""
from contextlib import contextmanager
from pathlib import Path
from ..operation_content import manifest_members, member_path
from ..operation import OperationError
from .config import WebUIError


def path_for(folder, entry, *, resolve=member_path):
    if entry.get('restore_unavailable'):
        raise WebUIError('WEBUI_RESTORE_DATA_UNAVAILABLE', 'この成果物はバックアップに含まれていません。元サーバーからの自動補完は行いません。', 410)
    relative = Path(entry['path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise WebUIError('WEBUI_JOB_RESULT', '成果物 path が不正です。', 409)
    source = entry.get('operation_source')
    if source:
        try:
            return resolve(source, entry['sha256'], entry['size'])
        except OperationError as exc:
            raise WebUIError('WEBUI_JOB_RESULT', 'Operation の保存先・archive・hash を確認してください。', 409) from exc
    return folder / relative

@contextmanager
def manifest_paths(folder, entries):
    """Share the location lookup only if all portable entries belong to one Operation."""
    sources = {(s['root'], s['change_id']) for e in entries if (s := e.get('operation_source'))}
    if len(sources) != 1:
        yield lambda item: path_for(folder, item)
        return
    root, ident = sources.pop()
    try:
        with manifest_members(dict(root=root, change_id=ident)) as resolve:
            yield lambda item: path_for(folder, item, resolve=resolve)
    except OperationError as exc:
        raise WebUIError('WEBUI_JOB_RESULT', 'Operation の保存先・archive・hash を確認してください。', 409) from exc
