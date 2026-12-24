"""Seal an isolated recovery and authorize it while its Web server is stopped.

This never launches workers, reconnects integrations or replaces a live root.
The startup guard remains the authority even if a receipt write was interrupted.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import re
from types import SimpleNamespace

from .backup_archive import validate_manifest
from .backup_crypto import capacity, source
from .backup_snapshot import fail, _integrity
from .webui.config import atomic_private, read_private

LIMIT = 64 * 1024**2
EXCLUDED = {'restore-seal.json', 'restore-activation.json', 'web/server.lock'}


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False)+'\n').encode()


def document(path):
    try:
        value = json.loads(read_private(path, maximum=LIMIT))
    except (json.JSONDecodeError, UnicodeError) as exc:
        from .backup_snapshot import BackupSnapshotError
        raise BackupSnapshotError('復元準備記録の JSON を確認できません。') from exc
    if not isinstance(value, dict) or value.get('schema_version') != 1:
        fail('復元準備記録の schema が不正です。')
    return value


def private(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not directory and info.st_nlink != 1):
        fail('復元先の所有者・私有権限・file 種別を確認してください。')
    return info


def root_path(folder):
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not folder.is_dir():
        fail('移動していない隔離復元先の実 directory を指定してください。')
    private(folder, directory=True)
    return folder


def aliases_for(folder):
    manifest = document(folder/'restore-manifest.json')
    validate_manifest(manifest)
    aliases = {}
    from .backup_operation_aliases import valid_alias_path, valid_target
    for value in manifest['metadata'].get('operation_aliases', []):
        if (not isinstance(value, dict) or set(value) != {'path','target'}
                or not valid_alias_path(value['path'])
                or not valid_target(value['target']) or value['path'] in aliases):
            fail('復元 latest の対応表が不正です。')
        aliases[value['path']] = value['target']
    return aliases


def inventory(folder, aliases, *, check):
    """Stream file hashes. No traversal of symlinks or SQLite sidecars."""
    entries, pending, seen = [], [folder], set()
    while pending:
        current = pending.pop()
        private(current, directory=True)
        with os.scandir(current) as listing:
            for item in listing:
                check()
                path = Path(item.path)
                name = path.relative_to(folder).as_posix()
                if name in EXCLUDED:
                    private(path)
                    continue
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(path)
                    if (aliases.get(name) != target or path.parent.resolve() != path.parent
                            or not path.resolve().is_relative_to(folder) or not path.resolve().is_dir()):
                        fail('復元先の未許可・壊れた symlink を有効化できません。')
                    seen.add(name)
                    entry = dict(path=name, kind='alias', target=target)
                elif stat.S_ISDIR(info.st_mode):
                    private(path, directory=True)
                    pending.append(path)
                    entry = dict(path=name, kind='directory')
                else:
                    private(path)
                    with source(path) as (stream, before):
                        digest = hashlib.sha256()
                        while True:
                            check()
                            block = stream.read(1024**2)
                            if not block:
                                break
                            digest.update(block)
                        after = os.fstat(stream.fileno())
                        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                            fail('復元検証中に file が変更されています。')
                    entry = dict(path=name, kind='file', size=before.st_size, sha256=digest.hexdigest())
                entries.append(entry)
                if len(entries) > 500000:
                    fail('復元固定の対象数が 500,000 entry を超えています。')
    if seen != set(aliases):
        fail('復元した latest 別名が不足しています。')
    return sorted(entries, key=lambda item:item['path'])


def conditions(folder):
    manifest = document(folder/'restore-manifest.json')
    validate_manifest(manifest)
    management = document(folder/'restore-management.json')
    settings = document(folder/'recovery/settings-report.json')
    artifacts = document(folder/'restore-artifacts.json')
    references = document(folder/'restore-job-references.json')
    for report, phase in ((management, 'prepared'), (artifacts, 'checked'), (references, 'prepared')):
        if report.get('phase') != phase or report.get('activated') is not False:
            fail('復元の管理・成果物・参照準備が完了していません。')
    if settings.get('activated') is not False or settings.get('config') != str(folder/'recovery/webui.yaml'):
        fail('復元設定候補がこの隔離先に対応していません。')
    guard = document(folder/'web/restore-required.json')
    if guard.get('phase') != 'preparing':
        fail('管理復元準備の起動禁止 marker がありません。')
    from .project import load_text
    database = folder/'web/accounts.sqlite3'
    _integrity(database)
    with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as db:
        metadata = dict(db.execute('SELECT key,value FROM metadata'))
        marker = json.loads(read_private(folder/'web/initialized.json'))
        if metadata.get('schema_version') not in {'9','10','11','12','13'} or marker != dict(schema_version=int(metadata['schema_version']), database_id=metadata.get('database_id')):
            fail('復元 DB と初期化 identity が一致しません。')
        if (db.execute('PRAGMA foreign_key_check').fetchall()
                or not db.execute('SELECT 1 FROM users WHERE initial_admin=1 AND enabled=1').fetchone()
                or db.execute('SELECT 1 FROM sessions').fetchone()
                or db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested') OR claim_hash IS NOT NULL OR manager IS NOT NULL OR worker IS NOT NULL").fetchone()
                or db.execute('SELECT 1 FROM syslog_destinations WHERE enabled=1').fetchone()
                or db.execute('SELECT 1 FROM syslog_outbox').fetchone()
                or db.execute("SELECT 1 FROM metadata WHERE key='backup_policy'").fetchone()):
            fail('復元 DB の参照・認証・実行待ち・外部接続停止を確認できません。')
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'clab_servers' in tables:
            for raw, in db.execute('SELECT config FROM clab_servers'):
                from .clab_servers import validate
                if validate(json.loads(raw))['enabled']:
                    fail('復元した実行サーバーが有効です。')
        bindings = {row[0]:row[1] for row in db.execute('SELECT scope_id,root FROM project_registry')}
        identities = dict(db.execute('SELECT scope_id,metadata_id FROM project_identities'))
        if set(bindings) != {p['scope_id'] for p in management['projects']}:
            fail('復元 Project 登録が準備結果と一致しません。')
        for row in management['projects']:
            if not isinstance(row.get('metadata_id'), str) or not re.fullmatch('[a-f0-9]{32}', row['metadata_id']):
                fail('復元 Project の metadata ID が不正です。')
            path = folder/'projects'/row['metadata_id']
            if row['root'] != str(path) or bindings[row['scope_id']] != str(path) or identities.get(row['scope_id']) != row['metadata_id']:
                fail('復元 Project の identity・directory が一致しません。')
            _integrity(path/'.alred/project.sqlite3')
            with sqlite3.connect((path/'.alred/project.sqlite3').as_uri()+'?mode=ro', uri=True) as project_db:
                value = json.loads(project_db.execute("SELECT value FROM metadata WHERE key='project'").fetchone()[0])
                pending = project_db.execute('SELECT pending FROM state WHERE id=1').fetchone()
                if value != load_text((path/'project.yaml').read_text()) or value['id'] != row['metadata_id'] or not pending or pending[0]:
                    fail('復元 Project の公開状態が不整合です。')
        for raw, in db.execute('SELECT payload FROM jobs'):
            value = json.loads(raw).get('restoration')
            if not isinstance(value, dict) or value.get('execution_allowed') is not False:
                fail('復元 job の再実行禁止を確認できません。')
    # Check known paths before settings loading can create a lock directory.
    from .project import load_text as yaml_text
    config = yaml_text((folder/'recovery/webui.yaml').read_text())
    for key in ('state_dir','workspace','tls_cert','tls_key','runtime_config',
                'roles','sites','fabrics','mappings','description_rules','location_rules','transceiver_catalog','cable_colors'):
        if key in config:
            path = Path(config[key])
            if not path.is_absolute() or path.resolve() != path or not path.is_relative_to(folder):
                fail('起動設定に隔離先外の参照があります。')
    if config.get('state_dir') != str(folder/'web') or config.get('workspace') != str(folder/'projects'):
        fail('起動設定の管理 root／workspace が一致しません。')
    from .webui.config import load_settings
    # Avoid using a caller's cwd .lock as an implicit runtime reference.
    from .runtime_config import load_runtime_config
    runtime = load_runtime_config(config.get('runtime_config'), cwd=folder/'recovery')
    if runtime and (runtime.root.resolve() != runtime.root or not runtime.root.is_relative_to(folder)):
        fail('復元 runtime の lock root が隔離先外です。')
    settings_obj = load_settings(SimpleNamespace(config=str(folder/'recovery/webui.yaml')), cwd=folder/'recovery')
    if settings_obj.runtime != runtime:
        fail('起動時の暗黙 runtime が復元設定と一致しません。')
    if settings_obj.host != '127.0.0.1' or settings_obj.mode != 'local' or settings_obj.open_browser:
        fail('有効化時の設定は loopback・local・browser 自動起動なしにしてください。')
    if settings_obj.https:
        from .webui.tls import prepare_tls
        prepare_tls(settings_obj)
    ssh = folder/'web/ssh-bastion-profiles.yaml'
    if ssh.exists():
        from .ssh_bastion import load
        value, _ = load(ssh)
        if any(v['enabled'] for group in ('ssh_profiles','ssh_routes') for v in value[group].values()):
            fail('復元した SSH 定義が有効です。')
    aliases = {v['path']:v['target'] for v in manifest['metadata'].get('operation_aliases', [])}
    return aliases, artifacts['summary']


def original_files(folder, manifest, entries):
    """Only explicit preparation outputs may differ from verified archive files."""
    current = {v['path']:v for v in entries if v['kind'] == 'file'}
    altered = {'web/accounts.sqlite3', 'web/ssh-bastion-profiles.yaml'}
    for selected in manifest['metadata']['collections']:
        altered.add('projects/'+selected['project_id']+'/collections/index.sqlite3')
    artifacts = document(folder/'restore-artifacts.json')
    for row in artifacts['jobs']:
        if row['folder'] and row['data_state'] in {'available','partial'}:
            name = row['folder']+'/artifacts.json'
            if name in current:
                altered.add(name)
    for original in manifest['files']:
        name = original['path']
        actual = current.get(name)
        if actual is None:
            fail('収録した file が復元準備中に欠損しています。')
        if name not in altered and not (name.startswith('projects/') and Path(name).name == '.lock'):
            if actual['size'] != original['size'] or actual['sha256'] != original['sha256']:
                fail('復元準備で変更しない収録 file の hash が不一致です。')


def seal(folder, manifest, *, check=lambda:None):
    folder = root_path(folder)
    if any((folder/name).exists() or (folder/name).is_symlink() for name in ('restore-seal.json','restore-activation.json','restore-manifest.json')):
        fail('この隔離先には最終復元準備の試行があります。再展開してください。')
    validate_manifest(manifest)
    raw = encoded(manifest)
    if len(raw) > LIMIT:
        fail('復元 manifest の上限を超えています。')
    capacity(folder, 2*len(raw)+1024**2)
    atomic_private(folder/'restore-manifest.json', raw)
    from .webui.cli import StateLock
    with StateLock(folder/'web/server.lock'):
        inventory(folder, aliases_for(folder), check=check)
        aliases, summary = conditions(folder)
        entries = inventory(folder, aliases, check=check)
        original_files(folder, manifest, entries)
        result = dict(schema_version=1, phase='sealed', folder=str(folder),
                      ready_for_activation=True, activated=False, automatic_replay=False,
                      artifacts=summary, entries=entries)
        raw = encoded(result)
        if len(raw) > LIMIT:
            fail('復元固定記録が 64 MiB を超えています。')
        capacity(folder, 2*len(raw)+1024**2)
        check()
        atomic_private(folder/'restore-seal.json', raw)
    return dict(result, entries=len(result['entries']), config=str(folder/'recovery/webui.yaml'))


def activate(folder, *, check=lambda:None):
    folder = root_path(folder)
    if not (folder/'web/restore-required.json').exists():
        fail('起動禁止状態の復元先だけを有効化できます。')
    from .webui.cli import StateLock
    with StateLock(folder/'web/server.lock'):
        sealed = document(folder/'restore-seal.json')
        if sealed.get('phase') != 'sealed' or sealed.get('folder') != str(folder) or sealed.get('ready_for_activation') is not True:
            fail('この隔離先の固定済み復元記録がありません。')
        if inventory(folder, aliases_for(folder), check=check) != sealed.get('entries'):
            fail('固定後に復元先の file／DB／directory が変更されています。再展開してください。')
        conditions(folder)
        receipt = dict(schema_version=1, phase='authorized', folder=str(folder),
                       seal_sha256=hashlib.sha256(encoded(sealed)).hexdigest(), automatic_replay=False,
                       config=str(folder/'recovery/webui.yaml'))
        path = folder/'restore-activation.json'
        if path.exists() and document(path) != receipt:
            fail('既存の有効化許可記録が一致しません。')
        capacity(folder, 1024**2)
        check()
        atomic_private(path, encoded(receipt))
        check()
        (folder/'web/restore-required.json').unlink()
        if os.name == 'posix':
            fd = os.open(folder/'web', os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    return dict(receipt, activated=True, started=False)
