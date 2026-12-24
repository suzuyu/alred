"""All registered Project and management targets; no live activation or job runner."""
import hashlib
import json
from pathlib import Path
import sqlite3
import re

from .backup_crypto import source
from .backup_project_targets import plan as project_plan, validate as project_validate
from .backup_snapshot import fail
from .backup_targets import enumerate_roots, revalidate
from .project import Project
from .backup_collections import PROFILES

# Discardable coordination state is never restored as an active operation.
TRANSIENT = {'server.lock', 'preview-writers.lock', 'runtime-locks', 'job-progress', 'saved-report-staging',
             'schema-backups', 'offline-inputs', 'evidence-uploads', 'image-uploads',
             'backups', 'backup-staging', 'backup-plans'}


def registry(database):
    with sqlite3.connect(Path(database).absolute().as_uri() + '?mode=ro', uri=True) as db:
        rows = db.execute('SELECT r.scope_id,r.root,r.environment,i.metadata_id FROM project_registry r LEFT JOIN project_identities i ON i.scope_id=r.scope_id ORDER BY r.scope_id').fetchall()
        if len(rows) > 10000 or any(not row[3] for row in rows):
            fail('全 Project の identity を確定してから backup を作成してください。')
        metadata = dict(db.execute("SELECT key,value FROM metadata WHERE key IN ('database_id','schema_version')"))
    return dict(projects=[dict(scope_id=r[0], root=r[1], environment=r[2], metadata_id=r[3]) for r in rows], database=metadata)


def _external(path, purpose):
    path = Path(path).absolute()
    with source(path) as (stream, info):
        if stream.read(16) == b'SQLite format 3\x00':
            fail('外部設定を SQLite として読み取りました。用途を確認してください。')
    digest = hashlib.sha256(str(path).encode()).hexdigest()
    return dict(source=str(path), path='settings/files/'+digest, category=purpose, kind='file',
                identity=dict(device=info.st_dev,inode=info.st_ino,size=info.st_size,mtime_ns=info.st_mtime_ns,ctime_ns=info.st_ctime_ns))


def plan(state, *, definitions=None, tls_cert=None, tls_key=None, runtime=None, extra_files=None,
         profile='management-config', config_history='latest', include_config_git=False,
         include_operations=False, include_images=False, check=lambda:None):
    state = Path(state).absolute()
    if profile not in PROFILES or config_history not in {'latest','all'} or (profile == 'management' and config_history != 'latest'):
        fail('backup profile／Config 世代を確認してください。')
    if type(include_config_git) is not bool or type(include_operations) is not bool:
        fail('Git／operations の追加選択は boolean で指定してください。')
    if state.resolve() != state or not state.is_dir():
        fail('Web 管理 root は実 directory を指定してください。')
    if (state/'restore-required.json').exists() or (state/'restore-required.json').is_symlink():
        fail('復元準備中の管理 root は backup 元として使用できません。最終有効化を確認してください。')
    if type(include_images) is not bool:
        fail('Image archive の選択は boolean で指定してください。')
    if bool(tls_cert) != bool(tls_key):
        fail('TLS 証明書と鍵は pair で対象を指定してください。')
    snapshot = registry(state/'accounts.sqlite3')
    from .webui.config import read_private
    marker = json.loads(read_private(state/'initialized.json',maximum=65536))
    if marker.get('database_id') != snapshot['database'].get('database_id'):
        fail('Web 管理 DB と初期化 marker の identity が一致しません。')
    plans, roots = [], [state]
    for row in snapshot['projects']:
        check()
        project = Project(row['root'])
        if any(project.root == p or project.root in p.parents or p in project.root.parents for p in roots):
            fail('Project と Web 管理 root の重複があります。重複 root の対応付けを確認してください。')
        roots.append(project.root)
        meta = project.inspect()['project']
        if meta['id'] != row['metadata_id'] or meta['environment'] != row['environment']:
            fail('登録 Project identity／環境と metadata が一致しません。')
        plans.append(project_plan(project, profile=profile, config_history=config_history,
                                  include_config_git=include_config_git, include_operations=include_operations, allow_external_runtime=True, check=check))
    exclude = {name:'transient-or-separate-backup' for name in TRANSIENT}
    exclude['ai-secret'] = 'ai-key-and-provider-credentials'
    for entry in state.iterdir():
        if entry.name.endswith('-previews'):
            exclude[entry.name] = 'unaccepted-preview'
    if profile != 'full' and not include_operations:
        exclude['jobs'] = 'operation-history-not-selected'
    operation_aliases = []
    if 'jobs' not in exclude and (state/'jobs').exists():
        from .backup_operation_aliases import capture
        for job in sorted((state/'jobs').iterdir()):
            check()
            if job.is_symlink() or not job.is_dir():
                fail('Web job の保存先が実 directory ではありません。')
            operations = job/'operations'
            if not operations.exists():
                continue
            if len(operation_aliases) >= 10000 or not re.fullmatch('[a-f0-9]{32}', job.name):
                fail('Web job の operations ID または件数が不正です。')
            prefix = 'web/jobs/'+job.name+'/operations'
            alias = capture(operations, prefix)
            operation_aliases.append(dict(source=str(operations),prefix=prefix,alias=alias))
            if alias:
                exclude['jobs/'+job.name+'/operations/live/latest'] = 'operation-alias-mapping'
    if not include_images:
        exclude['image-artifacts'] = 'image-archive-not-selected'
    specifications = [dict(source=state,prefix='web',category='web-management',sqlite=['accounts.sqlite3'],exclude=exclude)]
    trees = enumerate_roots(specifications, check=check)
    members = list(trees['members'])
    for selected in plans:
        members.extend(selected['members'])
    by_source = {m['source']:m['path'] for m in members}
    references = []
    external = []
    def reference(path, purpose, required=True):
        check()
        path = Path(path).absolute()
        if not path.exists() and not path.is_symlink() and not required:
            references.append(dict(source=str(path),purpose=purpose,included=False,reason='not-configured'))
            return
        if str(path) not in by_source:
            # References cannot resurrect explicitly excluded operation/history.
            if any(path == p or p in path.parents for p in roots):
                fail('除外領域を参照する設定があります。設定の保存先を確認してください。')
            member = _external(path, purpose)
            external.append(member);members.append(member);by_source[str(path)] = member['path']
        references.append(dict(source=str(path),purpose=purpose,included=True,path=by_source[str(path)]))
    for name,path in sorted((definitions or {}).items()):
        if not isinstance(name,str) or not name or len(name)>64:
            fail('定義 file の用途が不正です。')
        reference(path,'definition',False)
        references[-1]['definition'] = name
    for path,purpose in ((tls_cert,'tls-certificate'),(tls_key,'tls-private-key')):
        if path is not None: reference(path,purpose)
    for name,path in sorted((extra_files or {}).items()):
        if not isinstance(name,str) or not name or len(name)>64:
            fail('外部 file の用途が不正です。')
        reference(path,name)
    runtime_roots = [str(state/'runtime-locks')]
    for selected in plans:
        runtime_roots.extend(selected['runtime_roots'])
        for path in selected['runtime_sources']:
            reference(path,'runtime-definition')
    if runtime is not None:
        reference(runtime.source,'runtime-definition')
        runtime_roots.append(str(runtime.root))
    # SSH references are relative to the explicitly configured management file.
    profile_path = state/'ssh-bastion-profiles.yaml'
    if profile_path.exists():
        from .ssh_bastion import load
        document, _ = load(profile_path)
        for item in document['ssh_profiles'].values():
            for name in ('host_key_ref','credential_ref'):
                if item.get(name): reference(profile_path.parent/item[name], 'ssh-key' if name=='credential_ref' else 'ssh-known-hosts')
    if len(members)>100000 or len({m['path'] for m in members})!=len(members) or len({m['source'] for m in members})!=len(members):
        fail('backup 対象の上限または重複を確認してください。')
    if registry(state/'accounts.sqlite3') != snapshot:
        fail('列挙中に Project 登録が変更されています。')
    selections=[{k:v for k,v in p['collection'].items() if k not in {'members'}} for p in plans if p['collection']]
    from . import __version__
    metadata=dict(product_version=__version__,profile=profile,config_history=config_history,include_config_git=include_config_git,
                  include_operations=include_operations,include_images=include_images,
                  source_state=str(state),web_runtime_source=str(runtime.source) if runtime else None,project_mapping={r['scope_id']:'projects/'+r['metadata_id'] for r in snapshot['projects']},
                  references=references,collections=selections,excluded=trees['exclusions'] + [e for p in plans for e in p['trees']['exclusions']],
                  operation_aliases=[a['alias'] for a in operation_aliases if a['alias']] + [a['alias'] for p in plans for a in p['operation_aliases'] if a['alias']],
                  ready_for_activation=False)
    return dict(state=str(state),registry=snapshot,projects=plans,members=members,specifications=specifications,
                trees=trees,external=external,metadata=metadata,runtime_roots=runtime_roots,operation_aliases=operation_aliases,estimate_only=True,pinned=False)


def validate(accepted, *, check=lambda:None):
    from .backup_operation_aliases import validate as validate_alias
    for item in accepted['operation_aliases']:
        check()
        validate_alias(item['source'],item['prefix'],item['alias'])
    if registry(Path(accepted['state'])/'accounts.sqlite3') != accepted['registry']:
        fail('Project 登録が変更されています。対象を再確認してください。')
    revalidate(accepted['specifications'],accepted['trees'],check=check)
    for selected in accepted['projects']:
        project_validate(selected,check=check)
    for member in accepted['external']:
        check()
        current = _external(member['source'],member['category'])
        if current != member:
            fail('外部設定または鍵が変更されています。対象を再確認してください。')


def create(accepted, output, passphrase, *, check=lambda:None, phase=lambda value:None, backup_job_id=None):
    """Caller authorizes the request; check must not acquire a Web writer lock."""
    from .backup_barrier import freeze
    from .backup_engine import run
    from .collection_catalog import CollectionCatalog
    from .runtime_locks import LockRoot
    projects = [Project(p['root']) for p in accepted['projects']]
    catalogs, git = [], []
    for selected in accepted['projects']:
        if selected['catalog_scope_id']:
            catalog = CollectionCatalog(Path(selected['root'])/'collections', selected['catalog_scope_id'])
            catalogs.append(catalog.lock)
            git_root = catalog.root/'config-git'
            if git_root.exists():
                git.append(LockRoot(git_root/'.locks'))
    runtime = [LockRoot(Path(p)) for p in sorted(set(accepted['runtime_roots']))]
    barrier = lambda: freeze(projects=projects,catalog_locks=catalogs,git_locks=git,runtime_roots=runtime,
                             web_database=Path(accepted['state'])/'accounts.sqlite3',backup_job_id=backup_job_id,check=check)
    return run(accepted['members'],accepted['metadata'],output,passphrase,barrier=barrier,
               validate=lambda:validate(accepted,check=check),check=check,phase=phase)
