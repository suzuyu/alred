"""Registered image preflight: shared CLI/Web service, no transfer or Docker load."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import hashlib
import re
import os
from pathlib import Path
import sqlite3
import stat
import time

from . import clab_image_catalog as catalog
from .clab_image_archive import inspect_archive
from .clab_image_load_plan import plan, encoded
from .clab_environment import LocalProbeRunner, probe, MAX_OUTPUT
from .clab_registry_store import readonly
from .clab_servers import ServerError, _path
from .lab_transfer_service import registration
from .project import Project
from .runtime_capacity import DEFAULT, inspect_capacity


def fail(message, code='CLAB_IMAGE_LOAD_CHANGED'):
    raise ServerError(message,code)


def _artifact(store, ident, revision, project_ids):
    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{64}',ident): fail('Image artifact ID が不正です。')
    with readonly(store) as db:
        row=db.execute('SELECT revision,inspection,projects FROM clab_image_artifacts WHERE id=?',(ident,)).fetchone()
        if not row or type(revision) is not int or revision<1 or row[0]!=revision:
            fail('Image artifact の登録 revision が変更されています。')
        try: inspection,allowed=json.loads(row[1]),json.loads(row[2])
        except (ValueError,TypeError,RecursionError): fail('Image artifact の登録を確認できません。')
        if (not isinstance(allowed,list) or not allowed or any(not isinstance(v,str) for v in allowed)
                or '*' in allowed and allowed!=['*'] or not any(v in allowed for v in ('*',*project_ids))):
            fail('この Project から Image artifact を利用できません。','CLAB_SERVER_DENIED')
        return dict(id=ident,revision=revision,inspection=inspection,allowed_projects=allowed)


def _signature(path):
    if path.absolute().resolve()!=path.absolute(): fail('Image object に symlink は使用できません。')
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_mode&0o077
            or hasattr(os,'getuid') and info.st_uid!=os.getuid()):
        fail('Image object の種別・所有者・権限が変更されています。')
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


def pinned_source(*,directory,server_store,image_store,image_root,server_id,server_revision,
                  artifact_id,artifact_revision,session=None,revalidate=lambda:None,check=lambda:None):
    """Pin registry rows, canonical Project and private source identity once."""
    project=Project(directory);metadata=project.inspect()['project']

    def read_pins():
        # Only retry closed registry reads. Never repeat a probe or a load.
        deadline = time.monotonic() + 15
        while True:
            try:
                current, scope = registration(server_store, server_id, project, metadata['id'], session=session)
                if type(server_revision) is not int or current['revision'] != server_revision:
                    fail('実行サーバーの登録 revision が変更されています。', 'CLAB_SERVER_CONFLICT')
                artifact = _artifact(image_store, artifact_id, artifact_revision, (metadata['id'], scope))
                return current, scope, artifact
            except sqlite3.OperationalError as exc:
                if (getattr(exc, 'sqlite_errorcode', 0) & 255) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)
                check()
                if time.monotonic() >= deadline:
                    raise

    server, scope, initial = read_pins()
    root=Path(image_root).absolute();archive=root/'sha256'/artifact_id/'image.tar'
    inspection_path=archive.parent/'inspection.json'
    signatures=(_signature(archive),_signature(inspection_path))
    def checked():
        check();revalidate();check()
        current, current_scope, current_artifact = read_pins()
        if (current!=server or current_scope!=scope or project.inspect()['project']!=metadata
                or current_artifact!=initial
                or (_signature(archive),_signature(inspection_path))!=signatures):
            fail('確認中に Project・サーバー・Image object が変更されています。再確認してください。')
    return project,metadata,server,initial,root,archive,checked


def preview(*,directory,server_store,image_store,image_root,server_id,server_revision,
            artifact_id,artifact_revision,session=None,revalidate=lambda:None,check=lambda:None,
            runner_factory=None,capacity_factory=None,server_connection=None,policy=DEFAULT,now=lambda:datetime.now(timezone.utc)):
    """Both adapters enforce caller authority; this service rechecks all fixed rows.

    The optional factories are trusted transport adapters, never user JSON.
    Existing archive is hashed and reparsed before SSH authentication. Fresh
    daemon root and both destination capacities are required for a READY plan.
    """
    from .clab_ssh_probe import SSHProbeRunner
    project,metadata,server,initial,root,archive,checked=pinned_source(directory=directory,server_store=server_store,
        image_store=image_store,image_root=image_root,server_id=server_id,server_revision=server_revision,
        artifact_id=artifact_id,artifact_revision=artifact_revision,session=session,revalidate=revalidate,check=check)
    connection = None
    if session is not None:
        from .clab_image_load_journal import ssh_descriptor
        connection = ssh_descriptor(server_connection or session.description())
        if {k:connection.get(k) for k in session.description()} != session.description():
            fail('確認用 SSH Session と固定 descriptor が一致しません。')
    elif server_connection is not None:
        fail('local の Image 確認に SSH descriptor を指定できません。')
    checked()
    loaded=catalog.load(root,artifact_id,check=check)
    inspection=inspect_archive(archive,check=check)
    if 'manifest_digest' not in loaded:
        inspection.pop('manifest_digest', None)
    if inspection!=loaded or inspection!=initial['inspection']:
        fail('Image archive の実検査と登録済み metadata が一致しません。')
    checked()
    if runner_factory is None:
        runner=SSHProbeRunner(session,endpoint=server['docker_endpoint'],check=check) if session else LocalProbeRunner(endpoint=server['docker_endpoint'],check=check)
    else: runner=runner_factory(deepcopy(server),session,check)
    docker_root=None
    def execute(name,argv):
        nonlocal docker_root
        checked()
        response=runner(name,argv)
        if name=='docker_info' and response.get('returncode')==0:
            raw=response.get('stdout','')
            if isinstance(raw,str) and len(raw.encode())<=MAX_OUTPUT:
                try: value=json.loads(raw)
                except (ValueError,RecursionError): value={}
                directory=value.get('DockerRootDir') if isinstance(value,dict) else None
                if _path(directory): docker_root=directory
        checked()
        return response
    snapshot=probe(execute,server_id=server['id'],revision=server['revision'],endpoint=server['docker_endpoint'],check=check,now=now)
    paths={'staging':server['runtime_root'],'docker':docker_root}
    unknown=lambda additional:dict(status='unknown',additional_bytes=additional,total_bytes=None,available_bytes=None,
        available_percent=None,inode_available_percent=None,hold_reserve_bytes=None,shortfall_bytes=None)
    relation='unknown'
    if capacity_factory is not None:
        capacity,relation=capacity_factory(deepcopy(paths),runner,policy,check)
    elif session is None:
        try:
            stages=Path(paths['staging']);docker=Path(paths['docker']) if docker_root else None
            if stages.resolve()!=stages or not stages.is_dir() or not docker or docker.resolve()!=docker or not docker.is_dir():
                raise OSError('unconfirmed filesystem')
            info=stages.stat()
            if info.st_mode&0o077 or hasattr(os,'getuid') and info.st_uid!=os.getuid(): raise OSError('unconfirmed private staging root')
            relation='same' if info.st_dev==docker.stat().st_dev else 'different'
            capacity=lambda role,additional:inspect_capacity(paths[role],additional,policy)
        except (OSError,ValueError): capacity=lambda role,additional:unknown(additional)
    else:
        # Remote capacities are supplied by the dedicated fixed read-only
        # projection; failure or unavailable filesystem flags stay UNKNOWN.
        from .clab_image_load_capacity import remote_capacity
        capacity,relation=remote_capacity(paths,runner,policy,check)
    checked()
    result=plan(inspection,snapshot,capacity=capacity,revalidate=checked,check=check,filesystem_relation=relation,now=now)
    # A final whole-object hash detects changes that a filesystem signature
    # alone cannot prove; no load authorisation is created by this preview.
    if catalog.load(root,artifact_id,check=check)!=loaded: fail('確認後の Image object が変更されています。')
    checked()
    return dict(schema_version=1,phase='IMAGE_LOAD_PREVIEW',project_id=metadata['id'],
        server_revision=server['revision'],artifact_revision=artifact_revision,
        plan=result,inspection=inspection,destinations=paths,runtime_ready=False,execution_authorized=False,
        source_sha256=hashlib.sha256(encoded(initial)).hexdigest(),
        **({'ssh_server':connection} if connection is not None else {}))
