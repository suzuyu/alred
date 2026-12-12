"""Explicit operations/live/latest mapping, never generic archive symlinks."""
import hashlib
import os
from pathlib import Path
import re
from datetime import date

from .backup_snapshot import fail, relative
from .backup_crypto import source
from .operation import validate_change_id


def valid_id(value):
    try:
        validate_change_id(value)
        return value != "latest"
    except ValueError:
        return False


def valid_target(value):
    if not isinstance(value, str):
        return False
    parts = value.split('/')
    if len(parts) == 1:
        return valid_id(value)
    if len(parts) != 4 or not re.fullmatch(r'\d{4}/\d{2}/\d{2}', '/'.join(parts[:3])):
        return False
    try:
        date(*(int(part) for part in parts[:3]))
    except ValueError:
        return False
    return valid_id(parts[3])


def valid_alias_path(value):
    return isinstance(value, str) and re.fullmatch(
        r'(?:projects/[a-f0-9]{32}/(?:(?:fabrics|dci)/[A-Za-z0-9_-]+/)?|web/jobs/[a-f0-9]{32}/)operations/live/latest', value) is not None


def capture(operations, prefix):
    operations = Path(operations).absolute()
    link = operations/'live/latest'
    if not link.is_symlink():
        return None
    if operations.resolve() != operations or link.parent.resolve() != link.parent:
        fail('operations の latest 親 directory が実 path ではありません。')
    target = os.readlink(link)
    if not valid_target(target):
        fail('operations の latest は同じ live 内の相対 operation ID にしてください。')
    destination = link.parent/target
    if destination.resolve() != destination or not destination.is_dir():
        fail('operations の latest 参照先が不明または symlink です。')
    return dict(path=relative(prefix+'/live/latest'), target=target)


def validate(operations, prefix, accepted):
    if capture(operations, prefix) != accepted:
        fail('operations の latest が見積り後に変更されています。')


def restore(folder, manifest, *, check=lambda:None):
    """Only rebuild verified, structurally constrained aliases in isolation."""
    aliases = manifest.get('metadata', {}).get('operation_aliases', [])
    if not isinstance(aliases, list) or len(aliases) > 10000:
        fail('operations の latest 対応表が不正です。')
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not folder.is_dir():
        fail('latest の復元は隔離先の実 directory に限定します。')
    files = {entry['path']:entry for entry in manifest['files']}
    planned, seen = [], set()
    for alias in aliases:
        check()
        if not isinstance(alias, dict) or set(alias) != {'path', 'target'}:
            fail('latest の復元対応形式が不正です。')
        name = relative(alias['path'])
        if (not valid_alias_path(name) or name in seen or not valid_target(alias['target'])):
            fail('latest の復元範囲・相対参照先が不正です。')
        seen.add(name)
        link = folder/name
        destination = link.parent/alias['target']
        target_prefix = destination.relative_to(folder).as_posix()+'/'
        members = [entry for path,entry in files.items() if path.startswith(target_prefix)]
        if (link.exists() or link.is_symlink() or link.parent.resolve() != link.parent
                or destination.resolve() != destination or not destination.is_dir() or not members):
            fail('latest の復元先は新しい別名と収録済みの実 operation にしてください。')
        for entry in members:
            check()
            with source(folder/entry['path']) as (incoming, info):
                if info.st_size != entry['size'] or hashlib.file_digest(incoming, 'sha256').hexdigest() != entry['sha256']:
                    fail('latest の収録済み参照先が変更されています。')
        planned.append((link, alias['target']))
    for link,target in planned:
        check()
        os.symlink(target, link, target_is_directory=True)
    return dict(restored_aliases=len(planned), activated=False)
