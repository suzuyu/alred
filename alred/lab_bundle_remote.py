"""Remote immutable placement with append-only receipts and no deployment."""
import hashlib
import io
import json
from pathlib import PurePosixPath
import secrets
import tempfile

from .clab_remote_files import RemoteFiles
from .lab_bundle_inspect import inspected
from .lab_bundle_transfer import validated, invalid
from .runtime_capacity import DEFAULT
from .ssh_bastion import Session


def encoded(value): return (json.dumps(value,sort_keys=True)+'\n').encode()


def _json(files,path,value):
    raw=encoded(value)
    files.write_new(path,io.BytesIO(raw),len(raw),hashlib.sha256(raw).hexdigest())


def _read_json(files,path,maximum):
    raw=files.read(path,maximum)
    try:
        return json.loads(raw)
    except (ValueError,UnicodeError):
        invalid('remote 転送記録の JSON 形式を確認できません。')


def _verify(files,directory,document):
    if files.file_paths(directory)!={e['path'] for e in document['files']}|{'transfer-manifest.json'}:
        invalid('remote bundle の file 集合が一致しません。')
    if _read_json(files,directory/'transfer-manifest.json',16*1024**2)!=document:
        invalid('remote bundle の manifest が一致しません。')
    for entry in document['files']:
        files.verify(directory/entry['path'],entry['size'],entry['sha256'],entry['mode'])


def _upload(files,source,destination,document):
    from .backup_crypto import source as opened
    files.mkdir_new(destination)
    files.ensure_capacity(sum(e['size'] for e in document['files'])+16*1024**2)
    for entry in document['files']:
        with opened(source/entry['path']) as (stream,_):
            files.write_new(destination/entry['path'],stream,entry['size'],entry['sha256'],entry['mode'])
    _json(files,destination/'transfer-manifest.json',document)
    _verify(files,destination,document)


def remote(archive,server,request,session,*,revalidate,check=lambda:None,policy=DEFAULT,
           prepare_execution=False,runtime_name_bound=None,files_factory=None,reconcile_completed=False,recovery=None,inspect_runtime=False,inspect_start=False,control=None):
    files_factory=files_factory or RemoteFiles
    if not isinstance(session,Session) or session.purpose!='server':
        invalid('server 用途で許可された SSH session が必要です。')
    config=validated(server,request,'ssh',ssh_profiles={session.description()['profile_id']:session.profile},ssh_project_id=session.project)
    if (not isinstance(session,Session) or session.purpose!='server'
            or session.description()['profile_id']!=server['ssh_profile']
            or session.description()['project']!=request['project_id']
            or not callable(revalidate)
            or type(prepare_execution) is not bool or type(reconcile_completed) is not bool):
        invalid('登録サーバーと server 用途の SSH profile が一致しません。')
    root=PurePosixPath(config['runtime_root'])
    base=root/request['project_id']/request['workspace_id']/request['lab_id']
    target=base/'generations'/request['generation_id']/'bundles'/request['sha256']
    execution=base/'instances'/request['instance_id']/'runs'/request['generation_id']
    journal=base/'jobs'/request['transfer_id']
    requested=dict(request,ssh_server=session.description(),prepare_execution=prepare_execution,runtime_name=runtime_name_bound,server_id=server['id'],
                   server_config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest())
    revalidate();check()
    # Local inspection precedes authentication and any remote write.
    with tempfile.TemporaryDirectory(prefix='alred-remote-bundle-') as temporary:
        with inspected(archive,temporary,sha256=request['sha256'],project_id=request['project_id'],lab_id=request['lab_id'],
                       generation_id=request['generation_id'],execution_directory=str(execution),runtime_name=runtime_name_bound,check=check,policy=policy) as bundle:
            with files_factory(session,str(root),check=check,policy=policy) as files:
                revalidate();check()
                if recovery is not None:
                    from .lab_transfer_recovery import recover
                    return recover(files,base,requested,bundle['manifest'],recovery,revalidate=revalidate,check=check)
                if files.exists(base/'.transfer-recovery-lock'):
                    invalid('転送の復旧処理が未完了です。復旧記録を再照合してください。新規転送・完了照合は行いません。')
                if (reconcile_completed or inspect_runtime or inspect_start) and not files.exists(journal):
                    invalid('照合対象の転送記録がありません。新規転送は行いません。')
                files.directory(base,create=not (reconcile_completed or inspect_runtime or inspect_start))
                if files.exists(journal):
                    if _read_json(files,journal/'request.json',16384)!=requested:
                        invalid('同じ remote transfer ID の固定要求が異なります。')
                    if not files.exists(journal/'completed.json'):
                        invalid('前回の remote transfer は未確認です。記録と残留 lock を確認してください。自動再送しません。')
                    from .lab_transfer_receipt import completed
                    result=completed(_read_json(files,journal/'completed.json',16384),requested,target,execution,prepare_execution)
                    _verify(files,target,bundle['manifest'])
                    if inspect_runtime or inspect_start:
                        if not prepare_execution or files.exists(base/'.transfer-lock'):
                            invalid('実行コピーを準備し、残留転送 lock を照合・解錠してから稼働状態を確認してください。')
                        def verify():
                            _verify(files,target,bundle['manifest'])
                            if _read_json(files,execution/'transfer-manifest.json',16*1024**2)!=bundle['manifest']:
                                invalid('実行コピーの manifest が変更されています。')
                            for entry in bundle['manifest']['files']:
                                files.verify(execution/entry['path'],entry['size'],entry['sha256'],entry['mode'])
                        from .lab_runtime_observation import observe
                        if control and control.action:
                            from .lab_lifecycle import verified_operation
                            return verified_operation(control,server,request,bundle,execution,verify=verify,revalidate=revalidate,check=check,session=session,files=files)
                        if inspect_start:
                            from .lab_start_inspection import inspect_start as preflight
                            return preflight(server,request,bundle,execution,verify=verify,revalidate=revalidate,check=check,session=session)
                        return observe(server,request,bundle,execution,verify=verify,revalidate=revalidate,check=check,session=session,control=control)
                    if prepare_execution: _verify(files,execution,bundle['manifest'])
                    revalidate();check()
                    if reconcile_completed:
                        lock=base/'.transfer-lock'
                        if files.exists(lock):
                            owner=files.read(lock/'owner',4096)
                            try: identity=json.loads(owner)
                            except (ValueError,UnicodeError): invalid('残留 lock の所有記録が不正です。解錠しません。')
                            if (not isinstance(identity,dict) or identity.get('transfer_id')!=request['transfer_id']
                                    or set(identity)!={'transfer_id','token'}
                                    or not isinstance(identity['token'],str) or len(identity['token'])!=64):
                                invalid('残留 lock は別転送の所有です。解錠しません。')
                            revalidate();check();files.remove_owned_lock(lock,owner)
                        result['reconciled']=True
                    return result
                if reconcile_completed:
                    invalid('成功済み転送だけを照合できます。自動再送しません。')
                lock=base/'.transfer-lock'
                # A disconnected owner leaves this marker intact. Never infer
                # remote owner death from the local PID or a TTL.
                files.mkdir_new(lock)
                owner=encoded(dict(transfer_id=request['transfer_id'],token=secrets.token_hex(32)))
                files.write_new(lock/'owner',io.BytesIO(owner),len(owner),hashlib.sha256(owner).hexdigest())
                try:
                    files.mkdir_new(journal);_json(files,journal/'request.json',requested)
                    staging=base/'staging'/request['transfer_id']
                    outcome=dict(schema_version=1,request=requested,phase='STARTED',directory=str(target),runtime_ready=False,execution_prepared=False)
                    _json(files,journal/'started.json',outcome)
                    reused=files.exists(target)
                    if reused: _verify(files,target,bundle['manifest'])
                    else:
                        _upload(files,bundle['folder'],staging,bundle['manifest'])
                        revalidate();check()
                        files.rename_new(staging,target)
                    if prepare_execution:
                        if files.exists(execution): _verify(files,execution,bundle['manifest'])
                        else:
                            stage=base/'staging'/(request['transfer_id']+'-execution')
                            _upload(files,bundle['folder'],stage,bundle['manifest'])
                            revalidate();check();files.rename_new(stage,execution)
                        outcome.update(execution_prepared=True,execution_directory=str(execution))
                    revalidate();check()
                    outcome.update(phase='COMPLETED',reused=reused)
                    _json(files,journal/'completed.json',outcome)
                    files.remove_owned_lock(lock,owner)
                    return outcome
                except BaseException:
                    # Request/started receipts and lock remain for reconciliation;
                    # no second write attempt on a possibly disconnected session.
                    raise
