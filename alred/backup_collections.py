"""Explicit per-device backup selection from the common collection catalog."""
from .backup_snapshot import fail, relative
from .collection_catalog import name, encoded, sha

PROFILES = {'management', 'management-config', 'management-latest', 'full'}


def select(catalog, project_id, device_ids, *, profile='management-config', config_history='latest', check=lambda: None):
    if profile not in PROFILES or config_history not in {'latest', 'all'}:
        fail('backup profile／Config 世代の指定が不正です。')
    if profile == 'management' and config_history != 'latest':
        fail('管理データのみの選択に Config 全世代は指定できません。')
    if not isinstance(device_ids, (list, tuple, set)):
        fail('backup の device ID は明示した一覧で指定してください。')
    devices = sorted(set(name(v) for v in device_ids))
    device_set = set(devices)
    prefix = relative(f'projects/{project_id}/collections/scope.json').removesuffix('/scope.json')
    entries, selected, observations = {}, {}, []
    def add(path, category, kind='file'):
        archive_path = prefix + '/' + path
        target = catalog.path(path)
        catalog.safe(target)
        entries[archive_path] = dict(source=target, path=archive_path, category=category,
                                    kind=kind, estimated_bytes=target.stat().st_size)
    with catalog.lock.guard(), catalog.db() as db:
        check()
        add('scope.json', 'management')
        add('index.sqlite3', 'management', 'sqlite')
        for device in devices:
            check()
            for kind in ('config', 'log'):
                latest = catalog._latest(db, device, kind, True, None, verify_content=False)
                attempt = catalog._latest(db, device, kind, False, None, verify_content=False)
                included = profile == 'full' or kind == 'config' and profile in {'management-config', 'management-latest'} or kind == 'log' and profile == 'management-latest'
                observations.append(dict(device_id=device, kind=kind, included=included,
                    latest_success_id=latest['id'] if latest else None,
                    collected_at=latest['collected_at'] if latest else None,
                    latest_attempt={k: attempt[k] for k in ('id', 'collected_at', 'status')} if attempt else None,
                    missing=latest is None))
                if included and latest:
                    selected[latest['id']] = kind
                if included and (profile == 'full' or kind == 'config' and config_history == 'all'):
                    for row in db.execute('SELECT id FROM records WHERE device=? AND kind=? ORDER BY id', (device, kind)):
                        selected[row[0]] = kind
                        if len(selected) > 100000:
                            fail('backup の選択 record が 100,000 件を超えています。対象を確認してください。')
        for ident, kind in sorted(selected.items()):
            check()
            record = catalog.load(ident)
            if record['device_id'] not in device_set or record['kind'] != kind:
                fail('backup の固定 record と device ID が一致しません。')
            category = 'config' if kind == 'config' else 'latest-log' if profile != 'full' else 'log-history'
            add('records/' + ident + '.json', category)
            if record['object']:
                obj = record['object']['sha256']
                path = f'objects/sha256/{obj[:2]}/{obj}'
                archive = prefix + '/' + path
                if archive not in entries:
                    add(path, category)
        check()
    members = sorted(entries.values(), key=lambda e: e['path'])
    selection = dict(schema_version=1, project_id=project_id, collection_scope_id=catalog.scope_id,
                     profile=profile, config_history=config_history, observations=observations,
                     record_ids=sorted(selected), excluded_artifacts_require_restore_finalization=True)
    return dict(selection, selection_id=sha(encoded(selection)), members=members,
                logical_bytes=sum(v['estimated_bytes'] for v in members),
                estimate_only=True, pinned=False)
