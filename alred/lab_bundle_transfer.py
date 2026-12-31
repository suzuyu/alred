"""Local immutable bundle placement. Does not prepare execution copies or deploy."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .atomic_directory import publish
from .backup_crypto import source
from .backup_snapshot import private_parents
from .clab_servers import validate, authorize
from .lab_bundle_inspect import inspected
from .project import fail
from .runtime_locks import LockRoot
from .runtime_capacity import DEFAULT
from .webui.config import atomic_private, read_private


def invalid(message): fail(message,'CLAB_TRANSFER_INVALID')


def _private(path):
    info=path.lstat()
    if path.resolve()!=path or not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        invalid('配置 root は実行ユーザー所有の実 directory、0700 にしてください。')


def _read_json(path, maximum):
    raw=read_private(path,maximum=maximum)
    try: return json.loads(raw)
    except (ValueError,UnicodeError): invalid('転送記録の JSON 形式を確認できません。')


def _verify(folder,document,check):
    _private(folder)
    expected={e['path']:e for e in document['files']}
    paths=set()
    for index,path in enumerate(folder.rglob('*')):
        check()
        if index>=30000: invalid('配置済み bundle の directory／file 件数が上限を超えています。')
        if path.is_symlink(): invalid('配置済み bundle に symlink があります。')
        if path.is_dir(): _private(path);continue
        paths.add(path.relative_to(folder).as_posix())
        if len(paths)>10001: invalid('配置済み bundle の file 件数が上限を超えています。')
    if paths!=set(expected)|{'transfer-manifest.json'}: invalid('配置済み bundle の file 集合が一致しません。')
    value=_read_json(folder/'transfer-manifest.json',16*1024**2)
    if value!=document: invalid('配置済み bundle の manifest が固定要求と一致しません。')
    for name,entry in expected.items():
        check()
        with source(folder/name) as (stream,info):
            if info.st_size!=entry['size'] or stat.S_IMODE(info.st_mode)!=entry['mode']:
                invalid('配置済み bundle の size／mode が一致しません。')
            digest=hashlib.sha256();count=0
            while True:
                check()
                block=stream.read(min(1024**2,entry['size']-count+1))
                if not block: break
                count+=len(block);digest.update(block)
                if count>entry['size']: invalid('配置済み file が検証中に増加しました。')
            if count!=entry['size'] or digest.hexdigest()!=entry['sha256']:
                invalid('配置済み bundle の hash／size／mode が一致しません。')


def validated(server,request,transport,*,ssh_profiles=None,ssh_project_id=None):
    fields={'project_id','authorization_project_id','workspace_id','lab_id','generation_id','instance_id','transfer_id','sha256','server_revision'}
    if not isinstance(request,dict) or set(request)!=fields: invalid('固定した転送要求と再検証が必要です。')
    for key in ('project_id','generation_id','transfer_id'):
        if not isinstance(request[key],str) or not re.fullmatch(r'[a-f0-9]{32}',request[key]): invalid('転送 identity が不正です。')
    for key in ('workspace_id','lab_id','instance_id'):
        if not isinstance(request[key],str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',request[key]): invalid('転送範囲 ID が不正です。')
    if not isinstance(request['sha256'],str) or not re.fullmatch(r'[a-f0-9]{64}',request['sha256']): invalid('bundle hash が不正です。')
    if type(request['server_revision']) is not int or request['server_revision']!=server.get('revision'): invalid('登録サーバーの revision が変更されています。')
    config=validate({k:v for k,v in server.items() if k not in {'id','revision'}})
    if config['transport']!=transport: invalid('登録サーバーの transport が固定要求と一致しません。')
    authorize(config,request['authorization_project_id'],ssh_profiles=ssh_profiles,ssh_project_id=ssh_project_id)
    return config


def local(archive,server,request,*,revalidate,check=lambda:None,policy=DEFAULT,prepare_execution=False,runtime_name_bound=None,reconcile_completed=False,inspect_runtime=False,inspect_start=False,control=None):
    """Caller revalidates server registration and source IAM without taking this lease.

    request is fixed by the adapter. actor credentials never enter it. The root
    must be provisioned privately; arbitrary remote roots are not auto-created.
    """
    if not callable(revalidate): invalid('転送の再検証処理が必要です。')
    if type(prepare_execution) is not bool or type(reconcile_completed) is not bool: invalid('実行用コピーの選択は boolean にしてください。')
    config=validated(server,request,'local')
    revalidate();check()
    root=Path(config['runtime_root']);_private(root)
    base=root/request['project_id']/request['workspace_id']/request['lab_id']
    private_parents(root,base)
    stage=base/'staging';private_parents(root,stage)
    target=base/'generations'/request['generation_id']/'bundles'/request['sha256']
    private_parents(root,target.parent)
    jobs=base/'jobs';private_parents(root,jobs)
    receipt=jobs/(request['transfer_id']+'.json')
    requested=dict(request,prepare_execution=prepare_execution,runtime_name=runtime_name_bound,server_id=server['id'],server_config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest())
    locks=LockRoot(base/'.locks')
    lease=locks.acquire(['output:lab-transfer-'+request['project_id']+'-'+request['workspace_id']+'-'+request['lab_id']],'offline-analysis')
    try:
        prior=None
        if receipt.exists() or receipt.is_symlink():
            prior=_read_json(receipt,16384)
            if prior.get('request')!=requested: invalid('同じ transfer ID の要求が変更されています。')
            if prior.get('phase')!='COMPLETED': invalid('前回の transfer は未完了です。状態を確認し、新しい transfer ID で再実行してください。')
        if (reconcile_completed or inspect_runtime or inspect_start) and prior is None:
            invalid('照合対象の完了記録がありません。新規転送は行いません。')
        execution_directory=str(base/'instances'/request['instance_id']/'runs'/request['generation_id'])
        with inspected(archive,stage,sha256=request['sha256'],project_id=request['project_id'],lab_id=request['lab_id'],generation_id=request['generation_id'],execution_directory=execution_directory,runtime_name=runtime_name_bound,policy=policy,check=check) as value:
            revalidate();check()
            if prior:
                _verify(target,value['manifest'],check)
                if inspect_runtime or inspect_start:
                    if not prepare_execution: invalid('実行用コピーを準備してから稼働状態を確認してください。')
                    from .lab_runtime_observation import observe
                    def verify():
                        from .backup_crypto import source
                        _verify(target,value['manifest'],check)
                        _private(Path(execution_directory))
                        if _read_json(Path(execution_directory)/'transfer-manifest.json',16*1024**2)!=value['manifest']:
                            invalid('実行コピーの manifest が変更されています。')
                        for entry in value['manifest']['files']:
                            check();path=Path(execution_directory)/entry['path']
                            for parent in path.parents:
                                if parent==Path(execution_directory).parent: break
                                _private(parent)
                            with source(path) as (stream,info):
                                if info.st_size!=entry['size'] or stat.S_IMODE(info.st_mode)!=entry['mode']:
                                    invalid('実行コピーの size／mode が変更されています。')
                                digest=hashlib.sha256();size=0
                                while True:
                                    check();block=stream.read(min(1024**2,entry['size']-size+1))
                                    if not block: break
                                    size+=len(block);digest.update(block)
                                    if size>entry['size']: invalid('実行コピーが検証中に増加しました。')
                                if size!=entry['size'] or digest.hexdigest()!=entry['sha256']:
                                    invalid('実行コピーの hash が変更されています。')
                    from .lab_transfer_receipt import completed
                    completed(prior,requested,target,execution_directory,prepare_execution,local=True)
                    if control and control.action:
                        from .lab_lifecycle import verified_operation
                        return verified_operation(control,server,request,value,Path(execution_directory),verify=verify,revalidate=revalidate,check=check)
                    if inspect_start:
                        from .lab_start_inspection import inspect_start as preflight
                        return preflight(server,request,value,execution_directory,verify=verify,revalidate=revalidate,check=check)
                    return observe(server,request,value,execution_directory,verify=verify,revalidate=revalidate,check=check,control=control)
                if prepare_execution:
                    _verify(Path(execution_directory),value['manifest'],check)
                from .lab_transfer_receipt import completed
                result=completed(prior,requested,target,execution_directory,prepare_execution,local=True)
                if reconcile_completed: result['reconciled']=True
                return result
            outcome=dict(schema_version=1,request=requested,phase='STARTED',directory=str(target),runtime_ready=False,execution_prepared=False)
            atomic_private(receipt,(json.dumps(outcome,sort_keys=True)+'\n').encode())
            try:
                reused=target.exists() or target.is_symlink()
                if reused:
                    _verify(target,value['manifest'],check)
                else:
                    _verify(value['folder'],value['manifest'],check)
                    revalidate();check()
                    publish(value['folder'],target)
                if prepare_execution:
                    from .lab_execution_copy import prepare
                    private_parents(root,Path(execution_directory).parent)
                    outcome.update(prepare(target,Path(execution_directory),value['manifest'],revalidate=revalidate,check=check,policy=policy))
                # No running binding/current pointer is updated here.
                outcome.update(phase='COMPLETED',reused=reused)
                atomic_private(receipt,(json.dumps(outcome,sort_keys=True)+'\n').encode())
                return outcome
            except BaseException as exc:
                # A sync failure can occur after rename. Retain any immutable
                # published tree; never delete someone else's prior generation.
                outcome.update(phase='UNKNOWN' if target.exists() else 'FAILED',error=getattr(exc,'code','CLAB_TRANSFER_FAILED'))
                try: atomic_private(receipt,(json.dumps(outcome,sort_keys=True)+'\n').encode())
                except OSError as failed: exc.add_note('転送の試行記録保存失敗: '+type(failed).__name__)
                raise
    finally:
        # Placement does not execute anything: failed private staging cannot be
        # interpreted as a running operation or require a device recovery hold.
        lease.release()
