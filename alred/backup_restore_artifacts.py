"""Inventory verified restored job artifacts without following the old server roots."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .backup_archive import validate_manifest
from .backup_crypto import source, capacity
from .backup_snapshot import fail
from .runtime_capacity import DEFAULT
from .webui.config import atomic_private


def relative(value):
    if (not isinstance(value,str) or not value or len(value)>1024 or value.startswith('/')
            or any(ord(c)<32 or c=='\\' for c in value)
            or any(part in {'','.','..'} for part in value.split('/'))):
        fail('成果物の安全な相対 path を指定してください。')
    return value


def prepare(folder, manifest, management, *, check=lambda:None):
    from .operation import OperationError
    from .backup_snapshot import BackupSnapshotError
    try:
        return _prepare(folder, manifest, management, check=check)
    except (sqlite3.DatabaseError, json.JSONDecodeError, UnicodeError, OperationError) as exc:
        raise BackupSnapshotError('復元した job／成果物／Operation の保存形式を確認できません。') from exc


def _prepare(folder, manifest, management, *, check):
    validate_manifest(manifest)
    folder=Path(folder).absolute()
    if folder.resolve()!=folder or not folder.is_dir(): fail('隔離復元 directory を指定してください。')
    report_path=folder/'restore-artifacts.json'
    if report_path.exists() or report_path.is_symlink(): fail('成果物照合の試行があります。新しい隔離先へ復元してください。')
    metadata=manifest.get('metadata',{})
    old_state=metadata.get('source_state')
    if not isinstance(old_state,str) or not Path(old_state).is_absolute(): fail('元 Web 管理 root の記録がありません。')
    mappings=[(Path(old_state),folder/'web')]
    for item in management['projects']:
        expected=folder/'projects'/item['metadata_id']
        if item['root']!=str(expected) or not Path(item['original_root']).is_absolute(): fail('Project の復元対応が不正です。')
        mappings.append((Path(item['original_root']),expected))
    if len({str(v[0]) for v in mappings})!=len(mappings): fail('元 root の対応が重複しています。')
    for index,(old,_) in enumerate(mappings):
        if any(old in other.parents or other in old.parents for other,_ in mappings[index+1:]): fail('元 root の対応が重なっています。')
    entries={v['path']:v for v in manifest['files']};verified={}
    def relocate(value):
        if not isinstance(value,str): fail('成果物の元 root が不正です。')
        old=Path(value)
        if not old.is_absolute() or '..' in old.parts: fail('成果物の元 root は絶対 path が必要です。')
        for before,after in mappings:
            if old.is_relative_to(before): return after/old.relative_to(before)
        return None
    def entry_at(path):
        if not path.is_relative_to(folder): fail('成果物が隔離復元先の外です。')
        return entries.get(path.relative_to(folder).as_posix())
    def verify(path, expected_hash=None, expected_size=None):
        item=entry_at(path)
        if item is None: return False
        if item['kind']!='file': fail('成果物が通常 file として収録されていません。')
        if expected_hash is not None and (item['sha256']!=expected_hash or item['size']!=expected_size):
            fail('job の成果物参照と backup manifest が一致しません。')
        if str(path) not in verified:
            check()
            with source(path) as (stream,info):
                if info.st_size!=item['size'] or hashlib.file_digest(stream,'sha256').hexdigest()!=item['sha256']:
                    fail('復元した成果物の hash が一致しません。')
            verified[str(path)]=True
        return True
    check()
    atomic_private(report_path,b'{"schema_version":1,"phase":"checking","ready_for_activation":false}\n')
    jobs=[];file_count=0
    with sqlite3.connect((folder/'web/accounts.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        for row in db.execute('SELECT id,payload,result,state FROM jobs ORDER BY id'):
            check()
            if len(jobs)>=100000: fail('復元する job 件数が上限を超えています。')
            if not re.fullmatch('[a-f0-9]{32}',row['id']): fail('復元する job ID の形式が不正です。')
            if len(row['payload'])>16*1024**2 or row['result'] and len(row['result'])>16*1024**2:
                fail('復元する job metadata が上限を超えています。')
            payload=json.loads(row['payload']);result=json.loads(row['result']) if row['result'] else None
            if not isinstance(payload,dict) or result is not None and not isinstance(result,dict): fail('job の保存形式が不正です。')
            item=dict(id=row['id'],state=row['state'],payload_sha256=hashlib.sha256(row['payload'].encode()).hexdigest(),
                      result_sha256=hashlib.sha256((row['result'] or '').encode()).hexdigest(),
                      data_state='no_result',files=[],missing=[],folder=None)
            jobs.append(item)
            if not result: continue
            root=relocate(payload.get('storage_root')) if payload.get('input_source')=='device' else folder/'web/jobs'
            if root is None:
                item['data_state']='unmapped_root';continue
            job_folder=root/row['id'];item['folder']=job_folder.relative_to(folder).as_posix()
            if 'artifacts_sha256' not in result:
                # Legacy inventory export consists of one fixed ZIP.
                target=job_folder/'hosts.zip'
                if 'sha256' not in result or 'size' not in result:
                    item['data_state']='unsupported_result';continue
                if verify(target,result['sha256'],result['size']):
                    item['files'].append(dict(id='archive',path='hosts.zip',source=target.relative_to(folder).as_posix(),size=result['size'],sha256=result['sha256']))
                    item['data_state']='available'
                else: item['data_state']='not_in_backup'
                continue
            artifact=job_folder/'artifacts.json';manifest_entry=entry_at(artifact)
            if manifest_entry is None:
                item['data_state']='not_in_backup';continue
            if manifest_entry['size']>64*1024**2: fail('job 成果物一覧が上限を超えています。')
            verify(artifact,result['artifacts_sha256'],manifest_entry['size'])
            with source(artifact) as (stream,info):
                raw=stream.read(64*1024**2+1)
                if len(raw)!=manifest_entry['size'] or hashlib.sha256(raw).hexdigest()!=result['artifacts_sha256']:
                    fail('job 成果物一覧が照合中に変更されています。')
            document=json.loads(raw)
            if not isinstance(document,dict) or not isinstance(document.get('files'),list): fail('job 成果物一覧の形式が不正です。')
            ids=set();paths=set()
            for file in document['files']:
                check();file_count+=1
                if file_count>100000: fail('復元する成果物参照数が上限を超えています。')
                if not isinstance(file,dict): fail('成果物の参照形式が不正です。')
                path=relative(file.get('path'));ident=file.get('id')
                if not isinstance(ident,str) or ident in ids or path in paths: fail('成果物 ID／path が重複しています。')
                ids.add(ident);paths.add(path)
                digest,size=file.get('sha256'),file.get('size')
                if not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest) or type(size) is not int or size<0:
                    fail('成果物の hash／size が不正です。')
                target=job_folder/path
                operation=file.get('operation_source')
                if operation:
                    # Only the restored, manifest-verified Operation index may
                    # select a live directory or an archived member.
                    if not isinstance(operation,dict) or set(operation)!={'root','change_id','member'}: fail('Operation 参照の形式が不正です。')
                    operation_root=relocate(operation['root'])
                    if operation_root is None:
                        item['missing'].append(dict(id=ident,path=path,reason='unmapped_operation_root'));continue
                    from .operation import validate_change_id,load_operation_location
                    change_id=validate_change_id(operation['change_id'])
                    index=operation_root/'.index'/(change_id+'.yaml')
                    if not verify(index):
                        item['missing'].append(dict(id=ident,path=path,reason='not_in_backup'));continue
                    location=load_operation_location(operation_root,change_id)
                    if not location:
                        item['missing'].append(dict(id=ident,path=path,reason='operation_location_missing'));continue
                    located=operation_root/relative(location['spec']['relative_path'])
                    member=relative(operation['member'])
                    if location['spec']['state']=='archived':
                        if not verify(located) or not verify(located.with_suffix(located.suffix+'.sha256')):
                            item['missing'].append(dict(id=ident,path=path,reason='not_in_backup'));continue
                        from .operation_content import member_path
                        target=member_path(dict(root=str(operation_root),change_id=change_id,member=member),digest,size)
                        if not target.is_relative_to(folder): fail('Operation の復元 cache が隔離先の外です。')
                        with source(target) as (stream,info):
                            if info.st_size!=size or hashlib.file_digest(stream,'sha256').hexdigest()!=digest:
                                fail('復元した archive member の hash が一致しません。')
                        item['files'].append(dict(id=ident,path=path,source=target.relative_to(folder).as_posix(),size=size,sha256=digest,
                                                 archive_source=located.relative_to(folder).as_posix()))
                        continue
                    if location['spec']['state']!='live':
                        item['missing'].append(dict(id=ident,path=path,reason='operation_unavailable'));continue
                    target=located/member
                if verify(target,digest,size):
                    item['files'].append(dict(id=ident,path=path,source=target.relative_to(folder).as_posix(),size=size,sha256=digest))
                else: item['missing'].append(dict(id=ident,path=path,reason='not_in_backup'))
            item['data_state']='partial' if item['files'] and item['missing'] else 'not_in_backup' if item['missing'] else 'available'
    summary={state:sum(j['data_state']==state for j in jobs) for state in ('available','partial','not_in_backup','no_result','unmapped_root','unsupported_result')}
    report=dict(schema_version=1,phase='checked',jobs=jobs,summary=summary,activated=False,ready_for_activation=False)
    raw=(json.dumps(report,sort_keys=True)+'\n').encode()
    if len(raw)>64*1024**2: fail('復元成果物の照合 report が上限を超えています。')
    capacity(folder,len(raw)+1024**2,DEFAULT);check();atomic_private(report_path,raw)
    return report
