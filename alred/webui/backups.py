"""Admin backup selection and job execution through the common backup pipeline."""
from contextlib import contextmanager
import hashlib
import os
import json
from pathlib import Path
import secrets
import re
import sys
import shlex
import sqlite3
import time
from types import SimpleNamespace

from .. import backup_requests
from ..backup_crypto import password
from ..collection_catalog import encoded, sha
from ..runtime_locks import alive
from . import backup_maintenance as maintenance
from .config import WebUIError, atomic_private, private_directory, read_private


def fail(message,status=409):
    raise WebUIError('WEBUI_BACKUP',message,status)


def policy(store,db):
    row=db.execute("SELECT value FROM metadata WHERE key='backup_policy'").fetchone()
    return json.loads(row[0]) if row else dict(revision=1,directory=str(store.state.parent/'backups'),auto_delete=False)


def listing(store,token):
    with store.transaction() as db:
        actor,error=store._administrator(db,token,'backup.read')
        if error: raise error
        config=policy(store,db)
        store.audit(db,actor['user_id'],'backup.read','success')
    items=[]
    folder=store.state/'backup-plans'
    for item in sorted(folder.glob('*.result.json'))[-1000:]:
        value=json.loads(read_private(item,maximum=65536))
        items.append(dict(value,plan_id=item.name.removesuffix('.result.json')))
    return dict(policy=config,items=items,all_projects=True)


def configure(store,token,body,ip):
    def operation(db,actor):
        current=policy(store,db)
        if current['revision']!=body.revision: fail('保存先の設定が変更されています。')
        if not Path(body.directory).is_absolute() or any(ord(c)<32 for c in body.directory):
            fail('保存先は制御文字のない絶対 path にしてください。',422)
        path=Path(body.directory).absolute()
        if path.resolve()!=path or not path.is_dir(): fail('既存の実 directory を指定してください。',422)
        value=dict(revision=current['revision']+1,directory=str(path),auto_delete=False)
        db.execute("INSERT INTO metadata(key,value) VALUES('backup_policy',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps(value),))
        return value,dict(directory=str(path))
    return store._admin_mutation(token,body.current_password,body.reason,ip,'backup.policy.update',operation)


def plan(store,settings,token,body):
    with store.transaction() as db:
        actor,error=store._administrator(db,token,'backup.plan')
        if error: raise error
        config=policy(store,db)
        if config['revision']!=body.revision: fail('保存先を再確認してください。')
    target=Path(config['directory'])
    if target==store.state.parent/'backups': private_directory(target)
    result=backup_requests.make(settings,body.model_dump(exclude={'revision'}),target,config_file=settings.source_config)
    with store.transaction() as db:
        actor,error=store._administrator(db,token,'backup.plan')
        if error: raise error
        if policy(store,db)!=config: fail('見積り中に保存先が変更されています。')
        store.audit(db,actor['user_id'],'backup.plan','success',json.dumps(dict(plan=result['id'],profile=result['options']['profile'])))
    result['destination_revision']=config['revision']
    return result


def submit(jobs,settings,token,body,ip):
    value=body.passphrase.get_secret_value();password(value)
    if not body.confirmed: fail('対象・容量・鍵を含む暗号化 archive の保管を確認してください。',422)
    def operation(db,actor):
        config=policy(jobs.store,db)
        record=backup_requests.load(settings,body.plan_id)
        if config['revision']!=body.revision or config['directory']!=record['output_directory']:
            fail('保存先が見積り時から変更されています。')
        fingerprint=sha(encoded(dict(plan=record,revision=body.revision)))
        previous=db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?',(actor['user_id'],body.request_key)).fetchone()
        if previous:
            if previous['request_hash']!=fingerprint: fail('同じ受付キーの backup 要求が変更されています。')
            return jobs.public(previous),dict(job=previous['id'],replay=True)
        if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested') LIMIT 1").fetchone():
            fail('他の job の完了・中断確認後に backup を実行してください。')
        ident=secrets.token_hex(16);now=jobs.store.clock()
        payload=dict(kind='backup-create',owner=actor['user_id'],rows=[],required_scopes=[],state=dict(current=None),
                     plan_id=body.plan_id,plan_hash=sha(encoded(record)),destination=config,
                     settings=dict(definitions={k:str(v) for k,v in settings.definitions.items()},cert=str(settings.cert) if settings.cert else None,
                                   key=str(settings.key) if settings.key else None,runtime_source=str(settings.runtime.source) if settings.runtime else None,
                                   source_config=str(settings.source_config) if settings.source_config else None))
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
                   (ident,actor['user_id'],body.request_key,fingerprint,json.dumps(payload),now,now))
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()),dict(job=ident,plan=body.plan_id)
    with jobs.credentials.mutex:
        response=jobs.store._admin_mutation(token,body.current_password,body.reason,ip,'backup.create.accept',operation)
        if response[1]['state']=='queued': jobs.credentials.put(response[1]['id'],{'backup_passphrase':value})
        return response


def execute(jobs,folder,payload,claim,credentials):
    from ..collection_control import CollectionStopped
    from ..runtime_config import load_runtime_config
    from .job_worker import Stopped
    from .offline_analysis import publish
    store=jobs.store;ident=folder.name
    value=(credentials or {}).get('backup_passphrase')
    if not value: fail('backup passphrase が失効しています。再確認して新しい要求を作成してください。')
    config=payload['settings']
    settings=SimpleNamespace(state=store.state,definitions={k:Path(v) for k,v in config['definitions'].items()},cert=config['cert'],key=config['key'],
        runtime=load_runtime_config(config['runtime_source']) if config['runtime_source'] else None)
    if sha(encoded(backup_requests.load(settings,payload['plan_id'])))!=payload['plan_hash']:
        fail('受付後に backup plan が変更されています。')
    last=0.0
    def check(force=False):
        nonlocal last
        now=time.monotonic()
        if not force and now<last: return
        last=now+0.25
        if maintenance.path(store,ident,'.cancel.json').exists():
            raise CollectionStopped('WEBUI_BACKUP_CANCELLED')
        with maintenance.reader(store) as db:
            row=db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
            if not row or row['claim_hash']!=hashlib.sha256(claim.encode()).hexdigest() or alive(json.loads(row['manager'])) is not True:
                raise Stopped()
            if row['state']=='cancel_requested': raise CollectionStopped('WEBUI_BACKUP_CANCELLED')
            if row['state']!='running': raise Stopped()
            if not jobs.eligible(db,row) or policy(store,db)!=payload['destination']:
                fail('backup の権限または保存先が変更されています。',403)
    try:
        check(True)
        result=backup_requests.execute(settings,payload['plan_id'],value,config_file=config['source_config'],
            check=check,phase=lambda phase:maintenance.progress(store,ident,phase),backup_job_id=ident)
        check(True)
        atomic_private(folder/'backup.json',encoded(result))
        command=backup_requests.cli_prefix(settings,config['source_config'])
        command.extend(['backup','create','--state-dir',str(store.state),'--plan',payload['plan_id']])
        return publish(folder,payload,check,'backup.json',shlex.join(command),dict(backup=dict(plan_id=payload['plan_id'],verified_files=True)),archive=False)
    finally:
        failure = sys.exception()
        try:
            maintenance.progress(store,ident,'finished')
        except (OSError, ValueError, WebUIError) as cleanup:
            if failure is None:
                raise
            failure.add_note('backup 保守 marker の終了記録に失敗: ' + type(cleanup).__name__)


@contextmanager
def download(store,token,settings,ident):
    from .large_files import CHUNK, FileSource, digest_file, fail as invalid_file, opened
    maintenance.administrator(store,token)
    record=backup_requests.load(settings,ident)
    receipt=json.loads(read_private(store.state/'backup-plans'/(ident+'.result.json'),maximum=65536))
    target=Path(receipt.get('output',''))
    if (receipt.get('phase')!='COMPLETED' or not receipt.get('verified_files') or target.parent!=Path(record['output_directory'])
            or not re.fullmatch(r'alred-backup-[0-9]{8}T[0-9]{6}Z-(?:management|management-config|management-latest|full)-'+ident+r'\.tar\.gz\.zip', target.name) or type(receipt.get('encrypted_bytes')) is not int):
        fail('検証済み backup 出力がありません。')
    value = FileSource(target, receipt.get('sha256', ''), receipt['encrypted_bytes'])
    with opened(target) as stream:
        def signature():
            info = os.fstat(stream.fileno())
            return (info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        original = signature()
        if original[0] != value.size or digest_file(stream) != value.sha256 or signature() != original:
            invalid_file()
        stream.seek(0)
        with store.transaction() as db:
            actor, error = store._administrator(db, token, 'backup.download')
            if error:
                raise error
            store.audit(db, actor['user_id'], 'backup.download', 'success', ident)

        def chunks():
            while True:
                chunk = stream.read(CHUNK)
                if signature() != original:
                    invalid_file()
                if not chunk:
                    break
                maintenance.administrator(store, token)
                yield chunk

        yield value, chunks()
