"""Portable retention policy/planning. Never retire published evidence references."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tarfile
import time

import yaml

from . import operation as op
from .operation_content import guard, safe, protected
from .runtime_capacity import inspect_capacity

READ_ERRORS = (op.OperationError, OSError, ValueError, tarfile.TarError, EOFError, yaml.YAMLError)

DEFAULT = dict(schema_version=1, auto_archive=False, auto_delete=False,
               archive_after_days=14, delete_after_days=90, keep_latest=10)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def write(path, value):
    """Private atomic JSON (also valid YAML), durable before touching evidence."""
    path = safe(path)
    temporary = path.with_name('.retention-' + secrets.token_hex(12))
    try:
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def validate(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT) or type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise op.OperationStateError('保持設定の schema_version・項目を確認してください。')
    for key in ('auto_archive', 'auto_delete'):
        if type(value[key]) is not bool:
            raise op.OperationStateError('自動整理は true / false で指定してください。')
    for key in ('archive_after_days', 'delete_after_days', 'keep_latest'):
        if type(value[key]) is not int or not 0 <= value[key] <= 3650:
            raise op.OperationStateError('保持日数・世代数は 0～3650 の整数で指定してください。')
    return dict(value)


def read(root):
    path = safe(Path(root) / 'retention-policy.yaml')
    if not path.exists():
        return dict(DEFAULT), 'default'
    raw = limited_read(path)
    from .runtime_config import UniqueLoader
    from .runtime_locks import LockError
    try:
        if any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(raw)):
            raise ValueError('alias')
        value = validate(yaml.load(raw, Loader=UniqueLoader))
    except (ValueError, yaml.YAMLError, LockError) as exc:
        raise op.OperationStateError('保持設定を読み取れません。') from exc
    return value, hashlib.sha256(raw).hexdigest()


def limited_read(path):
    fd = os.open(safe(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536 or info.st_nlink != 1 or info.st_uid not in {0, os.getuid()} or info.st_mode & 0o022:
            raise op.OperationPathError('保持管理ファイルの形式・容量が不正です。')
        return os.read(fd, 65537)
    finally:
        os.close(fd)


def state(root):
    path = safe(Path(root) / '.retention-state.json')
    if not path.exists():
        return {}
    try:
        value = json.loads(limited_read(path))
        if not isinstance(value, dict):
            raise ValueError('state')
        return value
    except (ValueError, TypeError) as exc:
        raise op.OperationStateError('整理状態を読み取れません。自動整理は停止します。') from exc


def save(root, value, revision):
    with guard(root):
        _, current = read(root)
        if current != revision:
            raise op.OperationStateError('保持設定が変更されています。再読込してください。')
        write(Path(root) / 'retention-policy.yaml', validate(value))
        return read(root)


def inventory_signature(path):
    """Bounded metadata snapshot; no links, devices or external traversals."""
    rows, size = [], 0
    files = [path] if path.is_file() else path.rglob('*')
    for item in files:
        info = safe(item).lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise op.OperationPathError('特殊ファイル・リンクを含む原本は整理できません。')
        if len(rows) >= 100000:
            raise op.OperationPathError('原本のファイル件数が計測上限を超えています。')
        rows.append((str(item.relative_to(path.parent)), info.st_dev, info.st_ino,
                     info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        size += info.st_size
    return size, fingerprint(sorted(rows)), len(rows)


def _plan(root, now=None):
    root = safe(Path(root))
    policy, revision = read(root)
    now = now or datetime.now(timezone.utc)
    pending = state(root)
    items, archives = [], []
    # Index-only enumeration excludes Web job and comparison folders as live IDs.
    indexes = safe(root / '.index')
    ids = sorted(p.stem for p in indexes.glob('*.yaml')) if indexes.exists() else []
    if len(ids) > 10000:
        raise op.OperationStateError('Operation が 10000 件を超えています。CLI で範囲を分割してください。')
    for ident in ids:
        item = dict(change_id=ident, status='protected', bytes=0, action=None)
        try:
            location = op.load_operation_location(root, ident)
            relative = Path(location['spec']['relative_path'])
            if relative.is_absolute() or '..' in relative.parts:
                raise op.OperationPathError('Operation 保存先が不正です。')
            path = safe(root / relative)
            size, signature, count = inventory_signature(path)
            item.update(bytes=size, signature=signature, location=location['spec']['state'])
            if item['location'] == 'live':
                details = op.archive_operation_workspace.__wrapped__(root, ident, older_than_days=policy['archive_after_days'], now=now, dry_run=True)
                required = size + size // 100 + count * 16384 + 1024**2
                capacity = inspect_capacity(root, additional_bytes=required)
                item.update(action='archive', status='eligible', additional_bytes=required,
                            capacity=capacity, date=details['age_reference_at'], reason='圧縮可能（圧縮率・削減量は実行後に確定）')
                if capacity['status'] not in {'ok', 'warning'}:
                    item.update(status='protected', reason='圧縮用の空き容量が不足しています。先に不要な ZIP を整理してください。')
            elif item['location'] == 'archived':
                # Verify checksum/manifest before displaying a deletion candidate.
                manifest, _ = op.read_operation_archive(path, expected_sha256=location['spec'].get('archive_sha256'), verify_files=False)
                date = datetime.fromisoformat(manifest['metadata']['archived_at'])
                if date.tzinfo is None:
                    raise op.OperationPathError('archive の日時が不正です。')
                item.update(date=date.isoformat(), action='delete', reason='保持日数または保持世代数の対象です。')
                archives.append((date, ident, item))
                if protected(root, ident):
                    item['reason'] = '公開済みの収集結果・比較元から参照中です。原本は削除できません。'
                    item['referenced'] = True
            else:
                item['reason'] = '現在の状態は整理対象外です。'
        except READ_ERRORS as exc:
            message = str(exc)
            if message.startswith('operation lifecycle is not archivable:'):
                message = '未完了・比較待ち・失敗などの Operation を保護します（' + message.rsplit(':', 1)[-1].strip() + '）。'
            elif message.startswith('operation is newer than'):
                message = f"終端から {policy['archive_after_days']} 日が経過していません。"
            elif isinstance(exc, op.OperationLockedError):
                message = 'Operation のロックがあります。実行・復旧状態を確認してください。'
            item.update(status='protected', action=None, reason=message)
        items.append(item)
    for rank, (date, _, item) in enumerate(sorted(archives, key=lambda v: (v[0], v[1]), reverse=True)):
        if not item.get('referenced') and rank >= policy['keep_latest'] and (now - date).total_seconds() >= policy['delete_after_days'] * 86400:
            # Common deletion validation includes persistent reference protection.
            try:
                op.delete_archived_operation.__wrapped__(root, item['change_id'], dry_run=True)
                item.update(status='eligible', reason='保持日数と保持世代数の両方を超えています。')
            except READ_ERRORS as exc:
                item['reason'] = str(exc)
    for item in items:
        if pending.get('status') == 'pending':
            item.update(status='protected', reason='前回の整理が中断されています。状態を確認して保留を解除してください。')
        if item['status'] == 'eligible':
            item['confirmation'] = fingerprint(dict(root=str(root), revision=revision, item={k: v for k, v in item.items() if k != 'capacity'}))
    return dict(policy=policy, revision=revision, policy_path=str(root / 'retention-policy.yaml'),
                items=items, last_run=pending, recovery_confirmation=fingerprint(pending), deletable_bytes=sum(i['bytes'] for i in items if i['status'] == 'eligible' and i['action'] == 'delete'))


def plan(root, now=None):
    with guard(root):
        return _plan(root, now)


def execute(root, ident, action, confirmation, actor, reason):
    with guard(root):
        value = _plan(root)
        item = next((i for i in value['items'] if i['change_id'] == ident), None)
        if not item or item['status'] != 'eligible' or item['action'] != action or item.get('confirmation') != confirmation:
            raise op.OperationStateError('整理候補が変化したか、保護されています。再確認してください。')
        intent = dict(status='pending', change_id=ident, action=action, actor=actor, reason=reason, at=time.time())
        write(Path(root) / '.retention-state.json', intent)
        try:
            if action == 'archive':
                result = op.archive_operation_workspace.__wrapped__(root, ident, older_than_days=value['policy']['archive_after_days'])
            else:
                result = op.delete_archived_operation.__wrapped__(root, ident)
            write(Path(root) / '.retention-state.json', dict(intent, status='completed', completed_at=time.time()))
            return {k: str(v) if isinstance(v, Path) else v for k, v in result.items()}
        except BaseException:
            # Leave durable intent. Never retry an uncertain mutation automatically.
            raise


def acknowledge(root, confirmation, actor, reason):
    if not reason.strip() or len(reason) > 500:
        raise op.OperationStateError("保留を解除する理由を入力してください（500 文字以内）。")
    with guard(root):
        previous = state(root)
        if previous.get('status') != 'pending' or fingerprint(previous) != confirmation:
            raise op.OperationStateError('保留状態が変化しました。再確認してください。')
        write(Path(root) / '.retention-state.json', dict(previous, status='acknowledged', reviewed_by=actor, review_reason=reason, reviewed_at=time.time()))


def apply_policy(root, before=None, stopping=lambda: False):
    value = plan(root)
    if value['last_run'].get('status') == 'pending':
        raise op.OperationStateError('前回の整理が中断されています。状態を確認してください。')
    results = []
    for item in value['items']:
        if stopping():
            break
        if item['status'] != 'eligible' or not value['policy']['auto_' + ('archive' if item['action'] == 'archive' else 'delete')]:
            continue
        # Re-plan each operation: retention ranks may change after compression/deletion.
        current = next(i for i in plan(root)['items'] if i['change_id'] == item['change_id'])
        if current['status'] != 'eligible':
            continue
        if before:
            before(current)
        results.append(execute(root, current['change_id'], current['action'], current['confirmation'], 'retention-scheduler', '保持ポリシーによる整理'))
    return results


def run_cli(args):
    import sys
    try:
        root = Path(args.operations_root).absolute()
        if args.acknowledge_pending:
            acknowledge(root, args.acknowledge_pending, f'cli:uid:{os.getuid()}', args.reason)
            value = dict(status='acknowledged', message='保留を解除しました。原本は変更していません。')
        else:
            value = apply_policy(root) if args.apply else plan(root)
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))
        return 0
    except READ_ERRORS as exc:
        print(f'OPERATION_RETENTION: {exc}', file=sys.stderr)
        return 2
