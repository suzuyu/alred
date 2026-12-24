"""Prepare verified isolated Web management state; never activate or replay jobs."""
import hashlib
import json
from pathlib import Path
import sqlite3
import secrets
import time

from .backup_archive import validate_manifest
from .backup_crypto import source, capacity
from .backup_snapshot import BackupSnapshotError, fail, relative
from .webui.config import atomic_private


class UnsupportedSchema(BackupSnapshotError):
    """The source database needs another product version."""


def prepare(folder, manifest, project_mapping, *, check=lambda:None):
    from .clab_servers import ServerError
    try:
        return _prepare(folder, manifest, project_mapping, check=check)
    except (sqlite3.DatabaseError, json.JSONDecodeError, UnicodeError, ServerError) as exc:
        raise BackupSnapshotError('管理復元の DB／metadata 形式を確認できません。') from exc


def _prepare(folder, manifest, project_mapping, *, check, inspect_only=False):
    validate_manifest(manifest)
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not folder.is_dir():
        fail('検証済みの隔離復元 directory を指定してください。')
    if not isinstance(project_mapping,dict):
        fail('全 Project の復元先対応を明示してください。')
    files = {e['path']:e for e in manifest['files']}
    def verified(name, kind):
        name = relative(name)
        entry = files.get(name)
        if entry is None or entry['kind'] != kind:
            fail('管理復元に必要な file が収録されていません。')
        check()
        path = folder/name
        with source(path) as (stream,info):
            if info.st_size != entry['size'] or hashlib.file_digest(stream,'sha256').hexdigest() != entry['sha256']:
                fail('隔離先の管理 file が変更されています。')
        return path
    database = verified('web/accounts.sqlite3','sqlite')
    capacity(folder, database.stat().st_size + 1024**2)
    marker = json.loads(verified('web/initialized.json','file').read_text())
    report_path = folder/'restore-management.json'
    if report_path.exists() or report_path.is_symlink():
        fail('この隔離先には管理復元の試行記録があります。検証済み archive から再展開してください。')
    uri = database.as_uri() + ('?mode=ro' if inspect_only else '?mode=rw')
    with sqlite3.connect(uri,uri=True,timeout=1) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN' if inspect_only else 'BEGIN IMMEDIATE')
        metadata = dict(db.execute('SELECT key,value FROM metadata'))
        if metadata.get('schema_version') not in {'9','10','11','12','13'}:
            raise UnsupportedSchema('管理 DB の version が非対応です。')
        if metadata["schema_version"] == "13":
            from .webui.exception_store import validate as validate_rules
            try:
                validate_rules(db)
            except ValueError:
                fail("チェック除外ルールの管理形式を確認できません。")
        if marker != dict(schema_version=int(metadata['schema_version']),database_id=metadata.get('database_id')):
            fail('管理 DB と初期化 marker の version／identity が一致しません。')
        if not db.execute('SELECT 1 FROM users WHERE initial_admin=1').fetchone() or db.execute('PRAGMA foreign_key_check').fetchall():
            fail('管理 DB の account／参照整合を確認できません。')
        registrations = {r['scope_id']:dict(r) for r in db.execute('SELECT * FROM project_registry')}
        if set(registrations) != set(project_mapping):
            fail('全登録 Project と復元先対応を一致させてください。')
        identities = dict(db.execute('SELECT scope_id,metadata_id FROM project_identities'))
        remapped = []
        destinations = set()
        for scope, binding in project_mapping.items():
            check()
            if not isinstance(binding,str): fail('Project の archive prefix を指定してください。')
            prefix = relative(binding + '/project.yaml').removesuffix('/project.yaml')
            if len(prefix.split('/')) != 2 or not prefix.startswith('projects/') or prefix in destinations:
                fail('Project 復元先は重複しない projects/<metadata-id> にしてください。')
            destinations.add(prefix)
            path = verified(prefix+'/.alred/project.sqlite3','sqlite')
            document = verified(prefix+'/project.yaml','file')
            with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as project_db:
                row = project_db.execute("SELECT value FROM metadata WHERE key='project'").fetchone()
                if row is None: fail('Project の identity がありません。')
                project = json.loads(row[0])
                if not isinstance(project,dict) or not isinstance(project.get('id'),str):
                    fail('Project metadata の形式が不正です。')
                pending = project_db.execute('SELECT pending FROM state WHERE id=1').fetchone()
                if pending is None or pending[0]: fail('Project が公開途中です。復元状態を確認してください。')
            from .project import load_text
            if (project != load_text(document.read_text()) or project.get('id') != identities.get(scope)
                    or prefix != 'projects/'+project['id'] or project.get('environment') != registrations[scope]['environment']):
                fail('Project の metadata／Web 登録／復元先が一致しません。')
            remapped.append(dict(scope_id=scope,metadata_id=project['id'],original_root=registrations[scope]['root'],root=str(folder/prefix)))
        if inspect_only:
            return dict(schema=int(metadata['schema_version']), project_count=len(remapped))
        sessions = db.execute('SELECT count(*) FROM sessions').fetchone()[0]
        interrupted = [dict(r) for r in db.execute("SELECT id,state FROM jobs WHERE state IN ('queued','running','cancel_requested') ORDER BY id")]
        report = dict(schema_version=1,phase='prepared',sessions_invalidated=sessions,interrupted_jobs=interrupted,
                      projects=remapped,activated=False,ready_for_activation=False,
                      pending_gates=['artifact-root-and-reference-validation','external-settings-and-key-mapping','stopped-server-activation'])
        # Retain intent before transaction mutation. If interrupted, require a
        # fresh isolated extraction rather than claiming an idempotent activation.
        atomic_private(folder/'web/restore-required.json',(json.dumps(dict(schema_version=1,phase='preparing',ready_for_activation=False))+'\n').encode())
        atomic_private(report_path,(json.dumps(dict(report,phase='preparing'),sort_keys=True)+'\n').encode())
        check()
        from .backup_restore_external import suspend
        report['external_connections'] = suspend(db, check=check)
        from .webui.ai_store import scrub
        scrub(db)
        if metadata["schema_version"] == "13":
            from .webui.exception_store import suspend as suspend_rules
            try:
                suspend_rules(db)
            except (KeyError, TypeError, ValueError):
                fail("チェック除外ルールを復元保留にできません。")
        db.execute('DELETE FROM sessions')
        db.execute("UPDATE metadata SET value=? WHERE key='csrf_key'",(secrets.token_hex(32),))
        db.execute('UPDATE users SET version=version+1')
        db.execute('DELETE FROM temporary_inputs')
        now=time.time()
        db.execute("UPDATE jobs SET state='unknown',error='BACKUP_RESTORE_INTERRUPTED',revision=revision+1,updated=? WHERE state IN ('queued','running','cancel_requested')",(now,))
        db.execute('UPDATE jobs SET claim_hash=NULL,manager=NULL,worker=NULL')
        for row in remapped:
            db.execute('UPDATE project_registry SET root=? WHERE scope_id=?',(row['root'],row['scope_id']))
        db.execute("INSERT INTO audit(at,actor,action,outcome,detail) VALUES(?,NULL,'backup.restore.prepare','success',?)",(now,json.dumps(dict(sessions_invalidated=sessions,interrupted_jobs=len(interrupted),activated=False))))
        if db.execute('PRAGMA foreign_key_check').fetchall(): fail('復元準備後の参照整合を確認できません。')
        check()
        db.commit()
    atomic_private(report_path,(json.dumps(report,sort_keys=True)+'\n').encode())
    return report
