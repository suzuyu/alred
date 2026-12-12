"""Prepare isolated job read references, preserving the original evidence.

This step does not activate WebUI or make restored jobs eligible for execution.
"""
import hashlib
import json
from pathlib import Path
import sqlite3

from .backup_crypto import capacity, source
from .backup_restore_artifacts import relative
from .backup_snapshot import fail, private_parents
from .webui.config import atomic_private, WebUIError


def encoded(value):
    return (json.dumps(value, sort_keys=True)+'\n').encode()


def prepare(folder, manifest, management, artifacts, *, check=lambda:None):
    from .backup_archive import validate_manifest
    validate_manifest(manifest)
    backup_files={v['path']:v for v in manifest['files']}
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not (folder/'web/restore-required.json').is_file():
        fail('起動禁止状態の隔離復元先が必要です。')
    report_path = folder/'restore-job-references.json'
    evidence = folder/'recovery/job-reference-originals'
    if report_path.exists() or report_path.is_symlink() or evidence.exists() or evidence.is_symlink():
        fail('参照再配置の試行があります。新しい隔離先へ復元してください。')
    if artifacts.get('phase') != 'checked' or artifacts.get('ready_for_activation') is not False:
        fail('成果物照合が完了していません。')
    # Only the generated report from this restore may drive path changes.
    with source(folder/'restore-artifacts.json') as (stream, info):
        if info.st_size > 64*1024**2 or json.load(stream) != artifacts:
            fail('成果物照合の report が一致しません。')
    mappings = [(Path(row['original_root']), Path(row['root'])) for row in management['projects']]
    for row, (_, new) in zip(management['projects'], mappings):
        if new != folder/'projects'/row['metadata_id']:
            fail('Project の隔離対応が不正です。')
    # The source state root is recorded by the verified backup, not guessed from
    # an arbitrary old job path. Operation references under it can be recovered.
    old_state = manifest['metadata']['source_state']
    mappings.append((Path(old_state), folder/'web'))

    def relocate(value):
        path = Path(value)
        if not path.is_absolute() or '..' in path.parts:
            fail('元 Operation root が不正です。')
        for old, new in mappings:
            if path.is_relative_to(old):
                return str(new/path.relative_to(old))
        fail('元 Operation root の隔離先がありません。')

    check()
    capacity(folder, 1024**2)
    private_parents(folder, evidence)
    atomic_private(report_path, encoded(dict(schema_version=1, phase='preparing', ready_for_activation=False)))
    rewritten = []
    with sqlite3.connect(folder/'web/accounts.sqlite3') as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        for item in artifacts['jobs']:
            check()
            row = db.execute('SELECT payload,result,state,project FROM jobs WHERE id=?', (item['id'],)).fetchone()
            if (row is None or row['state'] != item['state']
                    or hashlib.sha256(row['payload'].encode()).hexdigest() != item['payload_sha256']
                    or hashlib.sha256((row['result'] or '').encode()).hexdigest() != item['result_sha256']):
                fail('照合後に job metadata が変更されています。')
            payload = json.loads(row['payload'])
            result = json.loads(row['result']) if row['result'] else None
            original = encoded(dict(payload=row['payload'], result=row['result'], state=row['state']))
            capacity(folder, 2*len(original)+1024**2)
            root = evidence/item['id']
            private_parents(folder, root)
            atomic_private(root/'job.json', original)
            if item['folder']:
                job_folder = folder/relative(item['folder'])
                if job_folder.name != item['id']:
                    fail('job の復元 directory が一致しません。')
                if payload.get('input_source') == 'device':
                    payload['storage_root'] = str(job_folder.parent)
            if result and 'artifacts_sha256' in result and item['data_state'] in {'available', 'partial'}:
                path = job_folder/'artifacts.json'
                with source(path) as (stream, info):
                    if info.st_size > 64*1024**2:
                        fail('成果物一覧が上限を超えています。')
                    raw = stream.read()
                if hashlib.sha256(raw).hexdigest() != result['artifacts_sha256']:
                    fail('照合後に成果物一覧が変更されています。')
                document = json.loads(raw)
                available = {v['id']:v for v in item['files']}
                missing = {v['id'] for v in item['missing']}
                for entry in document['files']:
                    if entry['id'] in missing:
                        entry.pop('operation_source', None)
                        entry['restore_unavailable'] = True
                    elif entry['id'] in available:
                        selected = available[entry['id']]
                        if any(entry[k] != selected[k] for k in ('path', 'sha256', 'size')):
                            fail('成果物照合の参照が変更されています。')
                        if entry.get('operation_source'):
                            entry['operation_source']['root'] = relocate(entry['operation_source']['root'])
                    else:
                        fail('成果物照合の対象にない file があります。')
                # Historical shell commands can contain old absolute paths.
                document['cli'] = ''
                document['cli_unavailable_reason'] = '復元した履歴の CLI は旧保存先を含むため表示しません。'
                updated = encoded(document)
                capacity(folder, len(raw)+2*len(updated)+1024**2)
                atomic_private(root/'artifacts.json', raw)
                atomic_private(path, updated)
                result['artifacts_sha256'] = hashlib.sha256(updated).hexdigest()
            payload['restoration'] = dict(data_state=item['data_state'], execution_allowed=False,
                                         isolated_root=str(folder), root_mappings=[
                                             dict(original=str(old_state),restored=str(folder/'web')),
                                             *[dict(original=p['original_root'],restored=p['root'])
                                               for p in management['projects'] if p['scope_id']==row['project']]])
            archive=backup_files.get(item['folder']+'/'+('result.zip' if payload.get('kind') else 'hosts.zip')) if item['folder'] else None
            payload['restoration']['archive_available']=bool(item['data_state']=='available' and result and archive
                and archive['size']==result.get('size') and archive['sha256']==result.get('sha256'))
            from .webui.restored_paths import resolve as restored_path
            unresolved=[]
            for key in ('project_root','import_root','managed_operation','storage_root'):
                if payload.get(key):
                    try:
                        payload[key]=str(restored_path(payload,payload[key]))
                    except WebUIError:
                        unresolved.append(key)
            if isinstance(payload.get('shared_operation'),dict) and payload['shared_operation'].get('root'):
                try:
                    payload['shared_operation']['root']=str(restored_path(payload,payload['shared_operation']['root']))
                except WebUIError:
                    unresolved.append('shared_operation.root')
            payload['restoration']['unresolved_paths']=unresolved
            payload_text=json.dumps(payload)
            result_text=json.dumps(result) if result is not None else None
            capacity(folder, 3*(len(payload_text.encode())+len((result_text or '').encode()))+1024**2)
            db.execute('UPDATE jobs SET payload=?,result=? WHERE id=?',
                       (payload_text, result_text, item['id']))
            rewritten.append(dict(id=item['id'], data_state=item['data_state']))
        check()
        db.commit()
    report = dict(schema_version=1, phase='prepared', jobs=rewritten,
                  ready_for_activation=False, activated=False)
    atomic_private(report_path, encoded(report))
    return report
