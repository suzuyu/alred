"""Project data selection for the shared backup pipeline, independent of Web DB."""
from pathlib import Path
import hashlib
import json
import sqlite3

from .backup_collections import PROFILES, select
from .backup_snapshot import fail
from .backup_targets import enumerate_roots, revalidate
from .collection_catalog import CollectionCatalog
from .project import Project
from .runtime_config import load_runtime_config


def _database_fingerprint(path, statements, check):
    digest = hashlib.sha256()
    with sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True) as db:
        db.execute('BEGIN')
        for statement in statements:
            count = 0
            for row in db.execute(statement):
                check(); count += 1
                if count > 100000:
                    fail('backup の metadata 件数が上限を超えています。')
                digest.update(json.dumps(list(row), sort_keys=True).encode() + b'\n')
    return digest.hexdigest()


PROJECT_STATE = ('SELECT key,value FROM metadata ORDER BY key', 'SELECT id,current,pending FROM state ORDER BY id', 'SELECT id,hash FROM plans ORDER BY id')
CATALOG_STATE = ('SELECT id,device,kind,at,status FROM records ORDER BY id',)
ALLOCATION_STATE = ('SELECT id,payload FROM allocation_state ORDER BY id',
                    'SELECT * FROM allocation_audit ORDER BY revision')


def _desired_fingerprint(path, check):
    """All desired tables share the allocation DB but a separate revision."""
    if not Path(path).exists():
        return None
    digest = hashlib.sha256()
    with sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True) as db:
        db.execute('BEGIN')
        tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND substr(name,1,8)='desired_' ORDER BY name").fetchall()
        if not tables:
            return None
        for name, schema in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            columns = db.execute(f'PRAGMA table_info({quoted})').fetchall()
            primary = sorted((row[5], row[1]) for row in columns if row[5])
            order = ','.join('"' + col.replace('"', '""') + '"' for _, col in primary) or 'rowid'
            digest.update(json.dumps([name, schema]).encode() + b'\n')
            for count, row in enumerate(db.execute(f'SELECT * FROM {quoted} ORDER BY {order}'), 1):
                check()
                if count > 100000:
                    fail('希望状態 backup の metadata 件数が上限を超えています。')
                digest.update(json.dumps(list(row), sort_keys=True).encode() + b'\n')
    return digest.hexdigest()


def plan(project, *, profile='management-config', config_history='latest', include_config_git=False, include_operations=False, allow_external_runtime=False, check=lambda: None):
    if profile not in PROFILES or config_history not in {'latest','all'}:
        fail('backup profile／Config 履歴指定が不正です。')
    if profile == 'management' and config_history != 'latest':
        fail('管理データのみの選択に Config 全世代は指定できません。')
    if type(include_config_git) is not bool or type(include_operations) is not bool:
        fail('Git／operations の追加選択は boolean で指定してください。')
    include_config_git = include_config_git or profile == 'full'
    include_operations = include_operations or profile == 'full'
    project_fingerprint = _database_fingerprint(project.root/'.alred/project.sqlite3', PROJECT_STATE, check)
    state = project.inspect()
    if state['pending']:
        fail('Project の公開途中です。完了後に backup を再確認してください。')
    root = project.root
    allocation_db = project.path('.alred/resource-allocation.sqlite3')
    allocation_fingerprint = _database_fingerprint(allocation_db, ALLOCATION_STATE, check) if allocation_db.exists() else None
    desired_fingerprint = _desired_fingerprint(allocation_db, check)
    ident = state['project']['id']
    prefix = 'projects/' + ident
    exclude = {'collections':'catalog-selection', '.alred/project.lock':'live-lock', '.git':'workspace-git-not-config-history', 'labs':'lab-generation-selection',
               '.alred/lab-runtime/current.json':'runtime-binding-reconfirmation-required'}
    specifications = []
    operation_aliases = []
    runtime_roots, runtime_sources = set(), set()
    directories = [root]
    for axis in ('fabrics','dci'):
        parent = root / axis
        if parent.is_dir():
            directories.extend(p for p in parent.iterdir() if p.is_dir() and not p.is_symlink())
    for directory in directories:
        check()
        operations = directory / 'operations'
        path = operations.relative_to(root).as_posix()
        exclude[path] = 'operations-selected-separately' if include_operations else 'operations-not-selected'
        if include_operations and operations.exists():
            from .backup_operation_aliases import capture
            alias = capture(operations, prefix+'/'+path)
            operation_aliases.append(dict(source=str(operations), prefix=prefix+'/'+path, alias=alias))
            specifications.append(dict(source=operations,prefix=prefix+'/'+path,category='operation-history',sqlite=[],
                                       exclude={'live/latest':'operation-alias-mapping'} if alias else {}))
        runtime = load_runtime_config(cwd=directory)
        if runtime is not None:
            if not runtime.source.is_relative_to(root) and not allow_external_runtime:
                fail('Project 外の runtime 定義があります。共通設定を含む backup adapter で対象を確定してください。')
            runtime_sources.add(str(runtime.source))
            runtime_roots.add(str(runtime.root))
            if runtime.root.is_relative_to(root):
                exclude[runtime.root.relative_to(root).as_posix()] = 'live-runtime-locks'
    databases = ['.alred/project.sqlite3']
    if allocation_fingerprint is not None:
        databases.append('.alred/resource-allocation.sqlite3')
    specifications.insert(0, dict(source=root, prefix=prefix, category='management', sqlite=databases, exclude=exclude))
    if profile == 'full' and (root/'labs').exists():
        specifications.append(dict(source=root/'labs',prefix=prefix+'/labs',category='lab-generations',sqlite=[],exclude={}))
    collection = None
    catalog = None
    collection_root = root / 'collections'
    if (collection_root / 'scope.json').exists() or (collection_root / 'index.sqlite3').exists():
        if not (collection_root / 'scope.json').is_file() or not (collection_root / 'index.sqlite3').is_file():
            fail('collections の identity／SQLite が不足しています。')
        catalog = CollectionCatalog(collection_root, state['project']['collections_id'])
        with catalog.lock.guard(), catalog.db() as db:
            devices = {row[0] for row in db.execute('SELECT DISTINCT device FROM records')}
            if len(devices) > 10000:
                fail('backup の機器 ID が 10,000 件を超えています。')
            catalog_fingerprint = _database_fingerprint(catalog.root/'index.sqlite3', CATALOG_STATE, check)
        if state.get('plan') and 'device_registry' in state['plan']:
            devices.update(state['plan']['device_registry']['devices'])
        collection = select(catalog, ident, sorted(devices), profile=profile, config_history=config_history, check=check)
        git = collection_root / 'config-git'
        if include_config_git and git.exists():
            specifications.append(dict(source=git, prefix=prefix+'/collections/config-git',category='config-git',sqlite=[],exclude={'.locks':'live-lock'}))
    elif collection_root.exists() and any(collection_root.iterdir()):
        fail('管理対象外の collections file があります。catalog の初期化状態を確認してください。')
    trees = enumerate_roots(specifications, check=check)
    members = list(trees['members'])
    if any(Path(m['source']).name == '.operation.lock' for m in members):
        fail('operation lock が残っています。実行状態を確認してから backup を再確認してください。')
    if collection:
        for member in collection['members']:
            path = member['source']; info = path.stat()
            identity = dict(device=info.st_dev, inode=info.st_ino)
            if member['kind'] == 'file':
                identity.update(size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)
            members.append(dict(member, source=str(path), identity=identity))
    if len(members) > 100000:
        fail('backup file が 100,000 件を超えています。')
    if _database_fingerprint(root/'.alred/project.sqlite3',PROJECT_STATE,check) != project_fingerprint:
        fail('対象列挙中に Project が変更されています。backup を再確認してください。')
    if catalog and _database_fingerprint(catalog.root/'index.sqlite3',CATALOG_STATE,check) != catalog_fingerprint:
        fail('対象列挙中に collection catalog が変更されています。backup を再確認してください。')
    if allocation_fingerprint is not None and _database_fingerprint(allocation_db, ALLOCATION_STATE, check) != allocation_fingerprint:
        fail('対象列挙中に割当台帳が変更されています。backup を再確認してください。')
    if _desired_fingerprint(allocation_db, check) != desired_fingerprint:
        fail('対象列挙中に希望状態・候補が変更されています。backup を再確認してください。')
    return dict(schema_version=1, root=str(root), project_id=ident, profile=profile, config_history=config_history,
        include_config_git=include_config_git, include_operations=include_operations,
        specifications=specifications, trees=trees, members=members,operation_aliases=operation_aliases,
        collection=collection, catalog_scope_id=catalog.scope_id if catalog else None,
        catalog_fingerprint=catalog_fingerprint if catalog else None,
        project_fingerprint=project_fingerprint,
        allocation_fingerprint=allocation_fingerprint,
        desired_fingerprint=desired_fingerprint,
        runtime_roots=sorted(runtime_roots),runtime_sources=sorted(runtime_sources),
        estimate_only=True,pinned=False)


def validate(accepted, *, check=lambda: None):
    """Called under the outer barrier; deliberately never recursively lock."""
    root = Path(accepted['root'])
    from .backup_operation_aliases import validate as validate_alias
    for item in accepted['operation_aliases']:
        validate_alias(item['source'], item['prefix'], item['alias'])
    revalidate(accepted['specifications'],accepted['trees'],check=check)
    if _database_fingerprint(root/'.alred/project.sqlite3',PROJECT_STATE,check) != accepted['project_fingerprint']:
        fail('Project の公開版・計画が変更されています。backup を再確認してください。')
    if accepted.get('allocation_fingerprint') is not None and _database_fingerprint(root/'.alred/resource-allocation.sqlite3',ALLOCATION_STATE,check) != accepted['allocation_fingerprint']:
        fail('割当台帳が変更されています。backup を再確認してください。')
    if _desired_fingerprint(root/'.alred/resource-allocation.sqlite3', check) != accepted.get('desired_fingerprint'):
        fail('希望状態・候補が変更されています。backup を再確認してください。')
    if accepted['collection']:
        if _database_fingerprint(root/'collections/index.sqlite3',CATALOG_STATE,check) != accepted['catalog_fingerprint']:
            fail('collection catalog が変更されています。backup を再確認してください。')
    for member in accepted['members']:
        check()
        path = Path(member['source']); info = path.lstat()
        import stat
        if path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            fail('backup 対象の file 種別が変更されています。')
        current = dict(device=info.st_dev,inode=info.st_ino)
        if member['kind'] == 'file':
            current.update(size=info.st_size,mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns)
        if current != member['identity']:
            fail('backup 対象が変更されています。対象と容量を再確認してください。')
    return accepted
