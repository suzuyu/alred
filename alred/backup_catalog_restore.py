"""Repair a verified isolated catalog without referencing the original server."""
import hashlib
from pathlib import Path
import re

from .backup_archive import validate_manifest
from .backup_crypto import source
from .backup_snapshot import fail, relative
from .collection_catalog import CollectionCatalog, encoded, sha


def prepare(folder, manifest, selection, *, check):
    """Internal restore step, NOT live activation. Caller owns the isolated root.

    Verify the catalog portion again before changing its SQLite snapshot. Never
    infer omitted artifacts from paths retained in the source database.
    """
    validate_manifest(manifest)
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not folder.is_dir():
        fail('隔離復元先の実 directory を指定してください。')
    if not isinstance(selection, dict):
        fail('catalog の backup 選択情報がありません。')
    keys = {'schema_version', 'project_id', 'collection_scope_id', 'profile',
            'config_history', 'observations', 'record_ids',
            'excluded_artifacts_require_restore_finalization'}
    if not keys <= selection.keys() or selection.get('selection_id') != sha(encoded({k: selection[k] for k in keys})):
        fail('catalog の backup 選択 hash が一致しません。')
    ids = selection['record_ids']
    if (not isinstance(ids, list) or len(ids) > 100000
            or any(not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v) for v in ids)
            or len(set(ids)) != len(ids)):
        fail('catalog の収録 record ID が不正です。')
    prefix = relative(f"projects/{selection['project_id']}/collections/scope.json").removesuffix('/scope.json')
    entries = {e['path']: e for e in manifest['files'] if e['path'].startswith(prefix + '/')}
    required = {prefix + '/scope.json', prefix + '/index.sqlite3'}
    records = {prefix + '/records/' + v + '.json' for v in ids}
    if not required <= entries.keys() or {p for p in entries if '/records/' in p} != records:
        fail('catalog の収録 record と manifest が一致しません。')
    if entries[prefix + '/index.sqlite3']['kind'] != 'sqlite':
        fail('catalog 索引は SQLite snapshot である必要があります。')
    for path, entry in entries.items():
        check()
        with source(folder / path) as (stream, info):
            if info.st_size != entry['size'] or hashlib.file_digest(stream, 'sha256').hexdigest() != entry['sha256']:
                fail('隔離復元先の catalog file が変更されています。')
    root = folder / prefix
    # No source-server path or runtime lock is copied or followed here.
    catalog = CollectionCatalog(root, selection['collection_scope_id'])
    with catalog.lock.guard(), catalog.db() as db:
        check()
        existing_files = {p.name for p in catalog.path('records').iterdir()}
        if existing_files != {v + '.json' for v in ids}:
            fail('隔離復元先に manifest 外の record があります。')
        retained = []
        for ident in ids:
            check()
            retained.append(catalog.load(ident))
        indexed = {row[0]: row for row in db.execute('SELECT id,device,kind,at,status FROM records')}
        for record in retained:
            expected = (record['id'], record['device_id'], record['kind'], record['collected_at'], record['status'])
            if indexed.get(record['id']) != expected:
                fail('収録 record と SQLite snapshot の内容が一致しません。')
        selected = set(ids)
        omitted = [dict(zip(('id', 'device_id', 'kind', 'collected_at', 'status'), indexed[v]))
                   for v in sorted(indexed.keys() - selected)]
        report = dict(schema_version=1, selection_id=selection['selection_id'],
                      retained_records=len(retained), omitted_records=omitted,
                      reason='not_in_backup_selection', activated=False)
        # Write report first: a crash cannot silently remove excluded metadata.
        catalog.atomic(catalog.path('restore-exclusions.json'), encoded(report))
        check()
        db.execute('DELETE FROM records')
        for record in retained:
            catalog.index(db, record)
        check()
    return report
