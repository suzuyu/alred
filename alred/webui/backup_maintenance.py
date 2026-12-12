"""Snapshot maintenance status and cancellation without a SQLite writer lock."""
from contextlib import contextmanager
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3

from ..runtime_locks import identity, alive
from .config import WebUIError, atomic_private, private_directory, read_private


def root(store):
    return store.state/'backup-plans'


def active(store):
    try:
        value=json.loads(read_private(root(store)/'maintenance.json',maximum=16384))
    except FileNotFoundError:
        return False
    except (ValueError, UnicodeError, OSError, WebUIError):
        # A damaged maintenance marker cannot silently reopen writers.
        return True
    if not isinstance(value, dict) or value.get('phase') != 'snapshot':
        return True
    return alive(value.get('owner')) is not False


@contextmanager
def reader(store):
    db=sqlite3.connect(store.path.as_uri()+'?mode=ro',uri=True,timeout=1)
    db.row_factory=sqlite3.Row
    try:
        db.execute('BEGIN')
        yield db
    finally:
        db.close()


def administrator(store,token,csrf=None):
    with reader(store) as db:
        actor,failure=store._session(db,token,readonly=True)
        if failure: raise failure
        if not actor['system_admin']:
            raise WebUIError('WEBUI_FORBIDDEN','管理者権限が必要です。',403)
        if csrf is not None:
            key=bytes.fromhex(db.execute("SELECT value FROM metadata WHERE key='csrf_key'").fetchone()[0])
            expected=hmac.new(key,('csrf:'+token).encode(),hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected,csrf):
                raise WebUIError('WEBUI_CSRF_DENIED','操作の検証に失敗しました。',403)
        return actor


def path(store,job,suffix):
    if not isinstance(job,str) or not re.fullmatch(r'[a-f0-9]{32}',job):
        raise WebUIError('WEBUI_JOB_NOT_FOUND','利用可能な job がありません。',404)
    return root(store)/(job+suffix)


def status(jobs,token,ident):
    administrator(jobs.store,token)
    target=path(jobs.store,ident,'.progress.json')
    with reader(jobs.store) as db:
        row=db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
        if not row or json.loads(row['payload']).get('kind')!='backup-create':
            raise WebUIError('WEBUI_JOB_NOT_FOUND','利用可能な job がありません。',404)
        result=jobs.public(row)
    try: result['backup_progress']=json.loads(read_private(target,maximum=16384))
    except FileNotFoundError: result['backup_progress']=None
    return result


def cancel(jobs,token,ident,csrf):
    actor=administrator(jobs.store,token,csrf)
    result=status(jobs,token,ident)
    if result['state'] not in {'queued','running','cancel_requested'}:
        raise WebUIError('WEBUI_CONFLICT','この backup は実行中ではありません。',409)
    private_directory(root(jobs.store))
    atomic_private(path(jobs.store,ident,'.cancel.json'),json.dumps(dict(actor=actor['user_id'],at=jobs.store.clock())).encode())
    return dict(requested=True,message='安全な file 処理境界で中断します。')


def progress(store,job,phase):
    private_directory(root(store))
    value=dict(job_id=job,phase=phase,at=store.clock(),owner=identity())
    atomic_private(path(store,job,'.progress.json'),json.dumps(value).encode())
    marker=root(store)/'maintenance.json'
    if phase=='snapshot':
        atomic_private(marker,json.dumps(value).encode())
    elif marker.exists():
        current=json.loads(read_private(marker,maximum=16384))
        if current.get('job_id')==job and current.get('owner')==identity():
            marker.unlink()
