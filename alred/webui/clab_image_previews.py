"""Administrator image preflight job; uses the CLI service and no load executor."""
import json
import secrets
import shlex

from .. import clab_servers
from ..clab_image_load_service import preview
from ..collection_catalog import encoded,sha
from .clab_connection import prepare,project_context,execution
from .config import WebUIError,atomic_private
from .audit_usage import require_capacity


def submit(jobs,token,body,ip):
    store=jobs.store;created=False
    def operation(db,actor):
        nonlocal created
        clab_servers.initialize(db)
        server=clab_servers.get(db,body.server_id)
        if not server['enabled'] or server['revision']!=body.server_revision:
            raise WebUIError('CLAB_SERVER_CONFLICT','登録サーバーが変更されています。',409)
        identity,root=project_context(jobs,db,server,body.project_id)
        # The image row shares this transaction; _artifact's independent read
        # would deadlock a fresh store, so read and validate the same contract here.
        from .. import clab_image_catalog
        clab_image_catalog.initialize(db)
        row=db.execute('SELECT revision,inspection,projects FROM clab_image_artifacts WHERE id=?',(body.artifact_id,)).fetchone()
        if not row or row[0]!=body.artifact_revision:
            raise WebUIError('CLAB_IMAGE_LOAD_CHANGED','Image 登録 revision が変更されています。',409)
        allowed=json.loads(row[2])
        if '*' not in allowed and body.project_id not in allowed and identity not in allowed:
            raise WebUIError('CLAB_SERVER_DENIED','この Project から Image を利用できません。',403)
        connection=prepare(jobs,db,server,body.project_id if server['transport']=='ssh' else None,body.bastion)
        fixed=dict(server=server,project_id=body.project_id,project_identity=identity,project_root=root,
            artifact_id=body.artifact_id,artifact_revision=body.artifact_revision,artifact_registration_sha256=sha(encoded(list(row))),server_connection=connection)
        fingerprint=sha(encoded(fixed))
        old=db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?',(actor['user_id'],body.request_key)).fetchone()
        if old:
            if old['request_hash']!=fingerprint: raise WebUIError('CLAB_IMAGE_LOAD_CHANGED','同じ受付キーで確認内容が変わりました。',409)
            return jobs.public(old),dict(job=old['id'],replay=True)
        if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]>=100 or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'",(actor['user_id'],)).fetchone()[0]>=10:
            raise WebUIError('WEBUI_JOB_LIMIT','待機 job の上限です。',429)
        require_capacity(store,additional_bytes=16*1024**2)
        ident,now=secrets.token_hex(16),store.clock()
        payload=dict(fixed,kind='clab-image-load-preview',owner=actor['user_id'],rows=[],required_scopes=[],state=dict(current=None))
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
            (ident,actor['user_id'],body.request_key,fingerprint,json.dumps(payload),now,now))
        created=True
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()),dict(job=ident,artifact_id=body.artifact_id,server_id=body.server_id)
    with jobs.credentials.mutex:
        reply=store._admin_mutation(token,body.current_password,body.reason,ip,'clab.image.preview.accept',operation)
        if created and body.bastion is not None:
            from .bastion_execution import ephemeral
            jobs.credentials.put(reply[1]['id'],ephemeral(body.bastion))
        return reply


def revalidate_image(jobs, payload, check, *, source=None):
    """Pin DB inputs on both sides of the filesystem checks, without a writer."""
    from .clab_connection import project_service, inspect_project
    from .project_inventory import ProjectInventory

    server, project = payload["server"], payload["project_id"]
    inventory = ProjectInventory(jobs.iam, jobs)

    def snapshot():
        check()
        with jobs.store.read_snapshot() as db:
            account = db.execute(
                "SELECT enabled,system_admin FROM users WHERE id=?", (payload["owner"],)
            ).fetchone()
            if not account or not account["enabled"] or not account["system_admin"]:
                raise WebUIError("CLAB_SERVER_DENIED", "管理権限が変更されています。", 403)
            if clab_servers.get(db, server["id"]) != server:
                raise WebUIError("CLAB_SERVER_CONFLICT", "実行サーバーが変更されています。", 409)
            service = project_service(jobs, db, server, project, expected_root=payload["project_root"])
            if (str(service.root) != payload["project_root"]
                    or inventory.expected_identity(db, project) != payload["project_identity"]):
                raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "Project identity が変更されています。", 409)
            row = db.execute(
                "SELECT revision,inspection,projects FROM clab_image_artifacts WHERE id=?",
                (payload["artifact_id"],),
            ).fetchone()
            if not row or sha(encoded(list(row))) != payload["artifact_registration_sha256"]:
                raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "Image 登録が変更されています。", 409)
            original = None
            if source is not None:
                original = db.execute(
                    "SELECT id,state,payload,result FROM jobs WHERE id=?", (payload["source_job"],)
                ).fetchone()
                if not original or sha(original["payload"].encode()) != payload["source_payload_sha256"]:
                    raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "元の確認・導入 job が変更されています。", 409)
            return service, original

    service, original = snapshot()
    if inspect_project(service)["project"]["id"] != payload["project_identity"]:
        raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "Project identity が変更されています。", 409)
    if payload.get("server_connection"):
        from .bastion_execution import verify
        verify(payload["server_connection"])
    raw = None
    if source is not None:
        _, raw = source(jobs, original, payload["action"])
        if sha(raw) != payload["preview_sha256"]:
            raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "元の固定確認が変更されています。", 409)
    if snapshot()[1] != original:
        raise WebUIError("CLAB_IMAGE_LOAD_CHANGED", "照合中に元の job が変更されています。", 409)
    return raw


def execute(jobs,folder,payload,check,credentials=None):
    store,server=jobs.store,payload['server']
    def checked():
        revalidate_image(jobs, payload, check)
    checked()
    with execution(jobs,payload['server_connection'],server,credentials,checked) as session:
        result=preview(directory=payload['project_root'],server_store=store.path,image_store=store.path,
            image_root=store.state/'image-artifacts',server_id=server['id'],server_revision=server['revision'],
            artifact_id=payload['artifact_id'],artifact_revision=payload['artifact_revision'],session=session,revalidate=checked,check=check,
            server_connection=payload['server_connection']['record'] if payload['server_connection'] else None,
            )
    checked()
    atomic_private(folder/'image-preview.json',encoded(result))
    argv=['alred','clab-server','image-load-preview','--directory',payload['project_root'],'--store',str(store.path),
        '--image-store',str(store.path),'--image-root',str(store.state/'image-artifacts'),'--server-id',server['id'],
        '--server-revision',str(server['revision']),'--artifact-id',payload['artifact_id'],'--artifact-revision',str(payload['artifact_revision'])]
    cli=shlex.join(argv)
    if payload['server_connection']:
        from .bastion_execution import cli_options
        cli=cli+' '+shlex.join(cli_options(payload['server_connection'])) if payload['server_connection']['cli_allowed'] else ''
    from .offline_analysis import publish
    with store.transaction("image_preview") as db:
        store.audit(db,payload['owner'],'clab.image.preview','success',json.dumps(dict(server_id=server['id'],artifact_id=payload['artifact_id'],state=result['plan']['state'])))
    return publish(folder,payload,checked,'image-preview.json',cli,dict(image_load_preview_state=result['plan']['state']),archive=False)
