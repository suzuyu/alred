"""Bounded explicit backup root enumeration; does not infer deployment roots."""
import hashlib
import json
import os
from pathlib import Path
import stat

from .backup_snapshot import fail, relative

MAX_ENTRIES = 200000
MAX_FILES = 100000


def _inside(value):
    if not isinstance(value, str) or not value or value.startswith('/') or any(p in {'', '.', '..'} for p in value.split('/')):
        fail('対象内の path は安全な相対 path で指定してください。')
    return value


def enumerate_roots(specifications, *, check=lambda: None):
    """Caller supplies trusted roots and their explicit SQLite/exclusion policy.

    No symlink following, source mutation, lock acquisition or database opening.
    SQLite inode identity is fixed; content is allowed to change before the freeze
    and is captured with its WAL through the SQLite backup API by the pipeline.
    """
    if not isinstance(specifications, list) or not 1 <= len(specifications) <= 10000:
        fail('backup root は 1〜10,000 件で明示してください。')
    members, exclusions, roots, seen_sources = {}, [], [], set()
    count = 0
    for spec in specifications:
        check()
        if not isinstance(spec, dict) or set(spec) != {'source', 'prefix', 'category', 'sqlite', 'exclude'}:
            fail('backup root の列挙規則が不正です。')
        root = Path(spec['source']).absolute()
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or root.resolve() != root:
            fail('backup root は symlink を含まない実 directory を指定してください。')
        prefix = relative(spec['prefix'] + '/probe').removesuffix('/probe')
        category = spec['category']
        if not isinstance(category, str) or not 1 <= len(category) <= 64:
            fail('backup root の分類が不正です。')
        if not isinstance(spec['sqlite'], list) or not isinstance(spec['exclude'], dict):
            fail('SQLite と除外 path を明示してください。')
        databases = {_inside(p) for p in spec['sqlite']}
        excluded = {_inside(p): reason for p, reason in spec['exclude'].items()}
        if len(databases) != len(spec['sqlite']) or any(not isinstance(r, str) or not r or len(r) > 128 or r == 'sqlite-sidecar' for r in excluded.values()):
            fail('SQLite の重複または除外理由が不正です。')
        if any(p == e or p.startswith(e + '/') for p in databases for e in excluded):
            fail('SQLite 対象が除外規則と競合しています。')
        # Only explicit databases can have disposable journal sidecars.
        sidecars = {p + suffix for p in databases for suffix in ('-wal', '-shm', '-journal')}
        found_databases = set()
        roots.append(dict(source=str(root), prefix=prefix, device=info.st_dev, inode=info.st_ino))
        pending = [(root, '', 0)]
        while pending:
            folder, parent, depth = pending.pop()
            if depth > 64:
                fail('backup directory の深さが上限を超えています。')
            children = []
            with os.scandir(folder) as entries:
                for item in entries:
                    check()
                    count += 1
                    if count > MAX_ENTRIES:
                        fail('backup の directory／file 件数が上限を超えています。')
                    children.append(item)
            for item in sorted(children, key=lambda i: i.name):
                check()
                local = parent + '/' + item.name if parent else item.name
                if local in excluded or local in sidecars:
                    exclusions.append(dict(path=prefix + '/' + local, reason=excluded.get(local, 'sqlite-sidecar')))
                    continue
                path = Path(item.path)
                info = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    if path.resolve() != path:
                        fail('backup 列挙中に directory が変更されました。')
                    pending.append((path, local, depth + 1))
                    continue
                if path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    fail('backup 対象に symlink・hardlink・特殊 file は使用できません。')
                name = relative(prefix + '/' + local)
                if name in members or str(path) in seen_sources:
                    fail('backup root の重複があります。')
                if len(members) >= MAX_FILES:
                    fail('backup file が 100,000 件を超えています。')
                kind = 'sqlite' if local in databases else 'file'
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
                with os.fdopen(fd, 'rb') as incoming:
                    opened = os.fstat(incoming.fileno())
                    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino, opened.st_nlink) != (info.st_dev, info.st_ino, 1):
                        fail('backup 列挙中に file が差し替えられました。')
                    magic = incoming.read(16)
                if magic == b'SQLite format 3\x00' and kind != 'sqlite':
                    fail('SQLite file が通常 file として選択されています。対象定義を確認してください。')
                if kind == 'sqlite':
                    if magic != b'SQLite format 3\x00':
                        fail('明示した SQLite 本体の形式が不正です。')
                    found_databases.add(local)
                identity = dict(device=info.st_dev, inode=info.st_ino)
                if kind == 'file':
                    identity.update(size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)
                members[name] = dict(source=str(path), path=name, kind=kind, category=category, identity=identity)
                seen_sources.add(str(path))
        if databases != found_databases:
            fail('明示した SQLite 本体が見つかりません。')
    files = [members[k] for k in sorted(members)]
    if not files:
        fail('backup に収録する file がありません。')
    # Creation/removal inside an excluded root is irrelevant to the snapshot.
    # Pin the exclusion *policy*, never its observed existence (lock directories
    # can be created by the barrier itself after the estimate).
    excluded = sorted((e for e in exclusions if e['reason'] != 'sqlite-sidecar'), key=lambda e: e['path'])
    content = dict(roots=roots, members=files, exclusions=excluded)
    policies = [dict(source=str(Path(s['source']).absolute()), prefix=s['prefix'], category=s['category'],
                     sqlite=sorted(s['sqlite']), exclude=s['exclude']) for s in specifications]
    identity = hashlib.sha256(json.dumps(dict(roots=roots,members=files,policies=policies), sort_keys=True).encode()).hexdigest()
    return dict(content, plan_id=identity, estimate_only=True, pinned=False)


def revalidate(specifications, accepted, *, check=lambda: None):
    current = enumerate_roots(specifications, check=check)
    if current['plan_id'] != accepted['plan_id']:
        fail('backup 対象が見積り後に変更されています。対象と容量を再確認してください。')
    return current
