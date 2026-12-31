"""Administrator image uploads reuse the resumable Evidence byte transport."""
import json
import os
import secrets
import time
import shlex

from .. import clab_image_catalog as common
from .. import clab_image_import as local
from ..clab_servers import ServerError
from ..collection_catalog import encoded, sha
from .config import WebUIError, atomic_private, private_directory, read_private
from .evidence_imports import EvidenceImports, upload_lock
from .large_files import opened
from .audit_usage import require_capacity


def fail(message, status=409):
    raise WebUIError('WEBUI_CLAB_IMAGE', message, status)


class Images(EvidenceImports):
    upload_purpose = 'clab.image'
    fail = staticmethod(fail)

    def __init__(self, inventory, jobs):
        super().__init__(inventory, jobs)
        self.root = self.store.state / 'image-uploads'

    def upload_policy(self):
        return dict(archive_bytes=64*1024**3, total_bytes=128*1024**3)

    def authorize(self, db, token, project=None, sensitive=True):
        actor, failure = self.store._administrator(db, token, 'clab.images')
        if failure: raise failure
        return actor

    def listing(self, token):
        with self.store.transaction("clab_images") as db:
            actor=self.authorize(db,token)
            common.initialize(db)
            self.store.audit(db,actor['user_id'],'clab.images.read','success')
            from .image_defaults import snapshot
            items = common.listing(db)
            return dict(items=items,preferences=snapshot(db, items),root=str(self.store.state/'image-artifacts'),store_path=str(self.store.path),
                        projects=[dict(id=r[0],name=r[1]) for r in db.execute("SELECT id,name FROM scopes WHERE kind='project' ORDER BY name,id")])

    def local_listing(self, token, server_id, revision):
        from ..clab_environment import local_image_list, ProbeError

        def target(db):
            actor = self.authorize(db, token)
            try:
                server = local.servers.get(db, server_id)
            except ServerError as exc:
                fail(str(exc))
            if not server["enabled"] or server["transport"] != "local" or server["revision"] != revision:
                fail("有効なローカルサーバーを選び直してください。")
            return actor["user_id"], server

        action = "clab.images.local.read"
        detail = f"Image 登録候補の取得 {server_id} revision {revision}"
        with self.store.transaction() as db:
            actor, server = target(db)
            self.store.audit(db, actor, action, "start", detail)
        try:
            result = local_image_list(server["docker_endpoint"])
        except (ProbeError, OSError, TimeoutError) as exc:
            with self.store.transaction() as db:
                self.store.audit(db, actor, action, "failure", detail)
            raise WebUIError("WEBUI_CLAB_IMAGE", "Docker の応答とアクセス権を確認して一覧を更新してください。", 409) from exc
        with self.store.transaction() as db:
            if target(db) != (actor, server):
                fail("サーバーの登録が変わりました。一覧を更新してください。")
            self.store.audit(db, actor, action, "success", detail)
        return result

    def seal(self, token, project, ident):
        # Do not hash a multi-GiB image while holding the Web DB writer. The worker
        # freezes, hashes and verifies it; received is explicitly not verified.
        with upload_lock(self.jobs.lock_path,ident), self.store.transaction() as db:
            actor,value=self.load(db,token,project,ident)
            with opened(self.root/ident/'upload.tar.gz') as stream:
                if os.fstat(stream.fileno()).st_size!=value['size']: fail('受領が完了していません。')
            value['state']='received'
            atomic_private(self.root/ident/'upload.json',encoded(value))
            self.store.audit(db,actor['user_id'],'clab.image.upload.seal','success',ident)
            return dict(id=ident,size=value['size'],state='received',verified=False,expires=value['expires'])

    def submit(self,token,ident,body,ip):
        def operation(db,actor):
            if ident is None:
                value={key:getattr(body,key) for key in ("server_id","server_revision","daemon_id","reference","image_id")}
            else:
                _,value=self.load(db,token,'image-catalog',ident)
                if value['state']!='received': fail('Image のアップロードを完了してください。')
            if not body.acknowledge_source: fail('Image の由来と利用許諾を確認してください。',422)
            projects=body.project_ids
            if not projects or len(set(projects))!=len(projects) or '*' in projects and projects!=['*']:
                fail('利用可能な Project を選択してください。',422)
            if projects!=['*'] and any(db.execute("SELECT 1 FROM scopes WHERE id=? AND kind='project'",(p,)).fetchone() is None for p in projects):
                fail('登録済み Project を選択してください。',422)
            fingerprint=sha(encoded(dict(upload=value,body=body.model_dump(exclude={'current_password','reason','request_key'}))))
            old=db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?',(actor['user_id'],body.request_key)).fetchone()
            if old:
                if old['request_hash']!=fingerprint: fail('同じ受付キーで登録内容が変更されています。')
                return self.jobs.public(old),dict(job=old['id'],replay=True)
            if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]>=100 or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'",(actor['user_id'],)).fetchone()[0]>=10:
                fail('待機 job の上限です。',429)
            if ident is None:
                try:
                    common.initialize(db)
                    server=local.source(db,value,projects)
                except ServerError as exc:
                    fail(str(exc))
            require_capacity(self.store,additional_bytes=value.get("size",0)+32*1024**2)
            job,now=secrets.token_hex(16),self.store.clock()
            payload=dict(kind='clab-image-register',owner=actor['user_id'],rows=[],required_scopes=[],state=dict(current=None),
                upload_id=ident,upload_hash=sha(encoded(value)),projects=projects,source_note=body.source_note.strip() or (f"ローカル Docker（{server['id']}）" if ident is None else "保存アーカイブのアップロード"),revision=body.revision)
            if ident is None:
                payload.update(local_image=value,source_server=server)
            db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
                (job,actor['user_id'],body.request_key,fingerprint,json.dumps(payload),now,now))
            return self.jobs.public(db.execute('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()),dict(job=job,upload_id=ident)
        return self.store._admin_mutation(token,body.current_password,body.reason,ip,'clab.image.accept',operation)


def image_progress(store, ident):
    """Transient display only. Never use progress as a publication receipt."""
    root = store.state / "job-progress"
    private_directory(root)
    target = root / (ident + ".json")
    last_phase, next_update, last_done, started = None, 0.0, 0, 0.0

    def update(phase, done=0, total=None):
        nonlocal last_phase, next_update, last_done, started
        now = time.monotonic()
        # Publish the first capacity checkpoint even on a fast stream.
        first_block = last_done < local.SPACE_INTERVAL <= done
        if last_phase == phase and now < next_update and not first_block:
            return
        if last_phase != phase:
            started = now
        last_phase, next_update, last_done = phase, now + 0.75, done
        value = dict(phase=phase, bytes_done=done, bytes_total=total, updated_at=time.time(),
                     phase_seconds=now - started)
        # Atomic replace, without forcing a disk flush for each transient sample.
        tmp = target.with_name("." + ident + "." + secrets.token_hex(8))
        try:
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
                out.write(encoded(value))
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    return update


def execute(jobs,folder,payload,check,*,authorized):
    from .offline_analysis import publish
    store=jobs.store
    pin=payload.get("local_image")
    report = image_progress(store, folder.name) if pin else None
    check()
    try:
        if pin:
            with store.read_snapshot() as db:
                if local.source(db,pin,payload["projects"])!=payload["source_server"]:
                    fail("取得元が変更されました。")
            prepared=local.prepare(payload["source_server"],pin,store.state/"image-artifacts",check,progress=report)
        else:
            upload=store.state/'image-uploads'/payload['upload_id']
            value=json.loads(read_private(upload/'upload.json',maximum=65536))
            if (sha(encoded(value))!=payload['upload_hash'] or value['expires']<=store.clock()
                    or value['actor']!=payload['owner'] or value['state']!='received'):
                fail('受付後に Image の受領状態が変更・失効しました。')
            prepared=common.prepare(store.state/'image-artifacts',upload/'upload.tar.gz',check=check,
                maximum_archive_bytes=value['limits']['archive_bytes'],maximum_content_bytes=value['limits']['total_bytes'])
            if prepared['inspection']['archive_bytes']!=value['size'] or value['checksum'] and value['checksum']!=prepared['id']:
                fail('Image のサイズまたは外部 checksum が一致しません。')
        if report:
            report("register")
        getattr(check, 'force', check)()
        with store.transaction("image_register", timeout=60 if pin else 5) as db:
            if not authorized(db):
                fail('Image 登録の権限または実行状態が変更されています。', 403)
            if payload['projects']!=['*'] and any(db.execute("SELECT 1 FROM scopes WHERE id=? AND kind='project'",(p,)).fetchone() is None for p in payload['projects']):
                fail('登録先 Project が変更されています。')
            if pin and local.source(db,pin,payload["projects"])!=payload["source_server"]:
                fail("登録直前に取得元が変更されました。")
            common.initialize(db); require_capacity(store,additional_bytes=1024**2)
            result=common.register(db,prepared,projects=payload['projects'],source_note=payload['source_note'],actor=payload['owner'],expected_revision=payload['revision'])
            store.audit(db,payload['owner'],'clab.image.register','success',json.dumps(dict(id=result['id'],revision=result['revision'])))
    except ServerError as exc:
        raise WebUIError(exc.code,str(exc),409 if exc.code=='CLAB_IMAGE_CONFLICT' else 422) from exc
    if report:
        report("publish")
    atomic_private(folder/'image.json',encoded(result))
    args=['alred','clab-server','image-import' if pin else 'image-catalog','--root',str(store.state/'image-artifacts'),'--store',str(store.path),'--source-note',payload['source_note']]
    if pin:
        for key,value in pin.items():
            args.extend(["--"+key.replace("_","-"),str(value)])
    else:
        args.extend(['--archive',str(upload/'upload.tar.gz'),'--revision',str(payload['revision'])])
    for project in payload['projects']: args.extend(['--project-id',project])
    return publish(folder,payload,check,'image.json',shlex.join(args),dict(image_artifact=result['id']),archive=False)
