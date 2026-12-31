"""Explicit admin local image change and read-only unknown-attempt observation."""
import json
import os
import secrets
import shlex
from time import monotonic

from .. import clab_servers
from ..clab_image_install_service import install,reconcile
from ..collection_catalog import sha,encoded
from .config import WebUIError,atomic_private,private_directory
from .audit_usage import require_capacity
from .clab_connection import project_context,prepare,execution
from .offline_analysis import checked_bytes
from .large_files import MAX_MANIFEST
from .storage_error import image_input_diagnostic


def invalid(message,code='CLAB_IMAGE_LOAD_CHANGED'):
    raise WebUIError(code,message,409)


def _read_input(folder, expected):
    directory = folder / "private-inputs"
    if directory.is_symlink():
        invalid("確認結果の保存先が変わっています。")
    return checked_bytes(directory / "preview.json", expected, 64 * 1024)


def source(jobs,row,action):
    payload=json.loads(row['payload'])
    if payload.get('restoration'): invalid('復元した旧履歴を導入許可に使用できません。')
    folder=jobs.folder(row['id'],payload)
    if any(p.is_symlink() for p in [folder,*folder.parents]): invalid('確認結果の保存先が変わっています。')
    if action=='load':
        if payload.get('kind')!='clab-image-load-preview' or row['state']!='succeeded' or not row['result']:
            invalid('成功した Image 導入前確認を選択してください。')
        result=json.loads(row['result'])
        manifest=json.loads(checked_bytes(folder/'artifacts.json',result['artifacts_sha256'],MAX_MANIFEST))
        if manifest.get('result_path')!='image-preview.json': invalid('確認成果物の種類が一致しません。')
        entries=[v for v in manifest['files'] if v['path']=='image-preview.json']
        if len(entries)!=1: invalid('固定確認の成果物がありません。')
        raw=checked_bytes(folder/'image-preview.json',entries[0]['sha256'],64*1024)
    else:
        if payload.get('kind')!='clab-image-load' or row['state'] not in {'succeeded','failed','cancelled','unknown'}:
            invalid('停止・完了した元の Image 導入 job を選択してください。稼働中の load は再送・照会しません。')
        raw = _read_input(folder, payload["preview_sha256"])
    return payload,raw


def submit(jobs,token,body,ip):
    store=jobs.store
    created=False
    def operation(db,actor):
        nonlocal created
        original=db.execute('SELECT * FROM jobs WHERE id=?',(body.source_job,)).fetchone()
        if not original or not jobs.permitted(db,actor['user_id'],json.loads(original['payload'])):
            invalid('参照できる Image 確認・導入 job がありません。','CLAB_SERVER_DENIED')
        previous,raw=source(jobs,original,body.action)
        accepted=json.loads(raw)
        if body.action=='load' and (body.acknowledge_image_load is not True or body.confirmation!=accepted['plan']['confirmation']):
            invalid('導入先・Image の明示確認と確認 hash が必要です。','CLAB_IMAGE_LOAD_PLAN')
        clab_servers.initialize(db)
        server=clab_servers.get(db,previous['server']['id'])
        if server!=previous['server'] or not server['enabled']: invalid('サーバー登録が変更されています。')
        connection=prepare(jobs,db,server,previous['project_id'] if server['transport']=='ssh' else None,body.bastion)
        if connection and (not previous.get('server_connection') or connection['record']!=previous['server_connection']['record']):
            invalid('元の Image 確認と今回の SSH 経路・定義・鍵・Project が一致しません。新規確認してください。')
        identity,root=project_context(jobs,db,server,previous['project_id'])
        if identity!=accepted['project_id'] or root!=previous['project_root']: invalid('Project が変更されています。')
        registration=db.execute('SELECT revision,inspection,projects FROM clab_image_artifacts WHERE id=?',(previous['artifact_id'],)).fetchone()
        if not registration or sha(encoded(list(registration)))!=previous['artifact_registration_sha256']:
            invalid('Image 登録が変更されています。')
        fixed=dict(server=server,project_id=previous['project_id'],project_identity=identity,project_root=root,
            artifact_id=previous['artifact_id'],artifact_revision=previous['artifact_revision'],server_connection=connection,
            artifact_registration_sha256=previous['artifact_registration_sha256'],preview_sha256=sha(raw),
            source_job=body.source_job,source_payload_sha256=sha(original['payload'].encode()),action=body.action,
            confirmation=accepted['plan']['confirmation'],reason=body.reason.strip(),attempt_id=body.source_job if body.action=='observe' else None)
        fingerprint=sha(encoded(fixed))
        old=db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?',(actor['user_id'],body.request_key)).fetchone()
        if old:
            if old['request_hash']!=fingerprint: invalid('同じ受付キーで導入・照会内容が変わりました。')
            return jobs.public(old),dict(job=old['id'],replay=True)
        if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]>=100 or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'",(actor['user_id'],)).fetchone()[0]>=10:
            raise WebUIError('WEBUI_JOB_LIMIT','待機 job の上限です。',429)
        require_capacity(store,additional_bytes=16*1024**2)
        ident,now=secrets.token_hex(16),store.clock()
        fixed['attempt_id']=body.source_job if body.action=='observe' else ident
        payload=dict(fixed,preview_on_worker=True,kind='clab-image-load' if body.action=='load' else 'clab-image-load-observe',owner=actor['user_id'],
            rows=[],required_scopes=[],state=dict(current=None),mutation=body.action=='load',reason=body.reason,
            actor_name=actor['username'])
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
            (ident,actor['user_id'],body.request_key,fingerprint,json.dumps(payload),now,now))
        created=True
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()),dict(job=ident,attempt_id=fixed['attempt_id'],server_id=server['id'],artifact_id=previous['artifact_id'],action=body.action)
    with jobs.credentials.mutex:
        reply=store._admin_mutation(token,body.current_password,body.reason,ip,'clab.image.'+body.action+'.accept',operation)
        if created and body.bastion is not None:
            from .bastion_execution import ephemeral
            jobs.credentials.put(reply[1]['id'],ephemeral(body.bastion))
        return reply


class ImageInputSaveError(WebUIError):
    """Only raised before opening a transport or writing a load intent."""


def _save_input(folder, raw, expected):
    directory = folder / "private-inputs"
    started = monotonic()
    try:
        # A new worker owns this directory exclusively. Never repair a partial attempt.
        directory.mkdir(mode=0o700)
        atomic_private(directory / "preview.json", raw)
        # atomic_private synced the leaf. Persist the newly created parent entries
        # before an uncertain Docker result could require a later observation.
        for parent in (folder, folder.parent):
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return _read_input(folder, expected)
    except (OSError, WebUIError) as exc:
        raise ImageInputSaveError(getattr(exc, "code", "WEBUI_JOB_STORAGE"),
                                  "導入前確認のコピーを保存・検証できません。", 409) from exc
    finally:
        image_input_diagnostic(monotonic() - started)


def execute(jobs,folder,payload,check,credentials=None):
    store=jobs.store
    from .clab_image_previews import revalidate_image

    def checked():
        revalidate_image(jobs, payload, check, source=source)

    raw = revalidate_image(jobs, payload, check, source=source)
    if payload.get("preview_on_worker") is True:
        saved = _save_input(folder, raw, payload["preview_sha256"])
        checked()
    elif "preview_on_worker" not in payload:
        # Old jobs already have their admission copy. Missing evidence stays missing.
        saved = _read_input(folder, payload["preview_sha256"])
    else:
        invalid("確認結果の保存方式を確認してください。")
    accepted = json.loads(saved)
    common=dict(directory=payload['project_root'],server_store=store.path,image_store=store.path,
        image_root=store.state/'image-artifacts',journal_root=store.state/'image-load-journals',attempt=payload['attempt_id'],
        revalidate=checked,check=check)
    with execution(jobs,payload.get('server_connection'),payload['server'],credentials,checked) as session:
        common.update(session=session,server_connection=payload['server_connection']['record'] if payload.get('server_connection') else None)
        if payload['action']=='load':
            result=install(accepted,**common,lock_root=jobs.lock_path,confirmation=payload['confirmation'],
                actor=payload['actor_name'],reason=payload['reason'],acknowledge=True)
        else: result=reconcile(**common,lock_root=jobs.lock_path)
    checked()
    atomic_private(folder/'image-load-result.json',encoded(result))
    argv=['alred','clab-server','image-load' if payload['action']=='load' else 'image-load-observe',
        '--directory',payload['project_root'],'--store',str(store.path),'--image-store',str(store.path),
        '--image-root',str(store.state/'image-artifacts'),'--journal-root',str(store.state/'image-load-journals'),
        '--attempt',payload['attempt_id'],'--lock-root',str(jobs.lock_path)]
    if payload['action']=='load':
        # This is the exact fixed attempt: copying after execution will refuse a
        # second load. A new change requires a fresh preview and new attempt.
        argv+=['--preview-file',str(folder/'private-inputs/preview.json'),'--confirmation',payload['confirmation'],
            '--acknowledge-image-load','--reason',payload['reason']]
    from .offline_analysis import publish
    verified=result['state']=='IMAGE_PRESENT_VERIFIED'
    acknowledged=result['reply'] is None or result['reply']['returncode']==0
    with store.transaction("image_load") as db:
        store.audit(db,payload['owner'],'clab.image.'+payload['action'],'success' if verified and acknowledged else 'failed',
            json.dumps(dict(attempt_id=payload['attempt_id'],server_id=payload['server']['id'],artifact_id=payload['artifact_id'],state=result['state'],reply=result['reply']['returncode'] if result['reply'] else None)))
    return publish(folder,payload,checked,'image-load-result.json','' if payload.get('server_connection') else shlex.join(argv),
        dict(image_load_state=result['state'],image_present_verified=verified,load_reply_success=acknowledged),archive=False)
