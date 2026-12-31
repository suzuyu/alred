"""Registered local image installation; common CLI/Web adapter contract."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from pathlib import Path

from . import clab_image_catalog as catalog
from .clab_image_load_service import pinned_source, preview
from .clab_image_load_journal import ImageLoadJournal, read, validated_plan, ATTEMPT, text
from .clab_image_load_local import execute, observe
from .clab_image_load_plan import encoded
from .clab_servers import ServerError
from .runtime_capacity import DEFAULT
from .runtime_locks import LockRoot
from .webui.config import private_directory


PREVIEW_FIELDS={'schema_version','phase','project_id','server_revision','artifact_revision','plan','inspection',
                'destinations','runtime_ready','execution_authorized','source_sha256'}


def fail(message,code='CLAB_IMAGE_LOAD_CHANGED'):
    raise ServerError(message,code)


def context(value):
    result = dict(project_id=value['project_id'],artifact_id=value['inspection']['archive_sha256'],
        artifact_revision=value['artifact_revision'],source_sha256=value['source_sha256'],destinations=deepcopy(value['destinations']))
    if 'ssh_server' in value: result['ssh_server'] = deepcopy(value['ssh_server'])
    return result


def install(accepted,*,directory,server_store,image_store,image_root,journal_root,lock_root,attempt,
            confirmation,actor,reason,acknowledge,revalidate,check=lambda:None,policy=DEFAULT,
            runner_factory=None,observer_factory=None,preview_runner_factory=None,preview_capacity_factory=None,
            session=None,server_connection=None,remote_files_factory=None,remote_probe_factory=None,now=lambda:datetime.now(timezone.utc)):
    """No client argv/transport callback is accepted by the public adapters."""
    if (not isinstance(accepted,dict) or set(accepted) not in (PREVIEW_FIELDS,PREVIEW_FIELDS|{'ssh_server'})
            or type(accepted['schema_version']) is not int or accepted['schema_version']!=1
            or accepted['phase']!='IMAGE_LOAD_PREVIEW' or accepted['runtime_ready'] is not False
            or accepted['execution_authorized'] is not False or not isinstance(accepted['plan'],dict)
            or not isinstance(accepted['inspection'],dict)):
        fail('登録 Image の固定導入前確認 JSON が必要です。','CLAB_IMAGE_LOAD_PLAN')
    if (not isinstance(attempt,str) or not ATTEMPT.fullmatch(attempt) or not text(actor,256) or not text(reason,1000)):
        fail('固定 attempt・実施者・導入理由が必要です。','CLAB_IMAGE_LOAD_PLAN')
    journal_root=Path(journal_root).absolute()
    accepted=deepcopy(accepted)
    validated_plan(accepted['plan'],confirmation)
    if acknowledge is not True: fail('Image 導入には明示確認が必要です。','CLAB_IMAGE_LOAD_PLAN')
    from .clab_image_load_plan import inspect_metadata
    inspect_metadata(accepted['inspection'])
    server_pin=accepted['plan'].get('server',{})
    arguments=dict(directory=directory,server_store=server_store,image_store=image_store,image_root=image_root,
        server_id=server_pin.get('id'),server_revision=accepted['server_revision'],artifact_id=accepted['inspection']['archive_sha256'],
        artifact_revision=accepted['artifact_revision'],revalidate=revalidate,check=check,session=session)
    _,metadata,server,initial,root,archive,checked=pinned_source(**arguments)
    plan=accepted['plan']
    if (plan['artifact']['archive_sha256']!=accepted['inspection']['archive_sha256']
            or plan['artifact'].get('manifest_digest') != accepted['inspection'].get('manifest_digest')
            or plan['artifact']['image_id']!=accepted['inspection']['image_config_digest']
            or plan['artifact']['platform']!=accepted['inspection']['platform']):
        fail('確認 JSON の Image 計画と検査 metadata が一致しません。')
    if server['transport']=='ssh':
        from .clab_image_load_journal import ssh_descriptor
        actual=ssh_descriptor(server_connection or (session.description() if session else None))
        if actual!=accepted.get('ssh_server'):
            fail('導入前確認と今回の SSH 経路・定義・鍵・Project・実行元が一致しません。新規確認してください。')
    elif 'ssh_server' in accepted or server_connection is not None:
        fail('local 導入に SSH descriptor を混在できません。')
    if (accepted['project_id']!=metadata['id'] or accepted['inspection']!=initial['inspection']
            or accepted['source_sha256']!=hashlib.sha256(encoded(initial)).hexdigest()
            or accepted['server_revision']!=server['revision'] or server_pin.get('revision')!=server['revision']
            or not isinstance(accepted['destinations'],dict) or accepted['destinations'].get('staging')!=server['runtime_root']):
        fail('確認後の Project・登録・Image object・保存先が変わりました。再確認してください。')
    if catalog.load(root,initial['id'],check=check)!=accepted['inspection']:
        fail('Image object の hash／検査 metadata が変わりました。')
    checked()
    # Exact confirmation validation precedes directory creation too.
    plan=accepted['plan']
    if (acknowledge is not True or not isinstance(confirmation,str)
            or confirmation!=plan.get('confirmation') or hashlib.sha256(encoded({k:v for k,v in plan.items() if k!='confirmation'})).hexdigest()!=confirmation):
        fail('Image 導入の明示確認と固定 confirmation hash が必要です。','CLAB_IMAGE_LOAD_PLAN')
    locks=LockRoot(lock_root)
    if locks.root==journal_root or locks.root in journal_root.parents or journal_root in locks.root.parents:
        fail('journal と共通 runtime lock は別の root にしてください。','CLAB_IMAGE_LOAD_JOURNAL')
    # A Web backup holds this same guard. Receipt creation cannot write around
    # the backup barrier before the daemon lease has been acquired.
    with locks.guard():
        private_directory(journal_root)
        journal=ImageLoadJournal.begin(journal_root,attempt,plan,confirmation=confirmation,actor=actor,reason=reason,
            acknowledge=acknowledge,revalidate=checked,check=check,now=now,context=context(accepted))
    def fresh():
        value=preview(**arguments,policy=policy,runner_factory=preview_runner_factory,capacity_factory=preview_capacity_factory,
            server_connection=server_connection,now=now)
        if context(value)!=context(accepted):
            fail('導入前確認の context が変わりました。新しい確認が必要です。')
        return value['plan']
    if server['transport']=='ssh':
        from .clab_image_load_ssh import execute as remote_execute
        options = dict(session=session,session_pin=accepted['ssh_server'],server_root=server['runtime_root'],
            archive=archive,lock_root=locks,fresh_plan=fresh,revalidate=checked,check=check,policy=policy,now=now)
        for name, value in [('runner_factory',runner_factory),('observer_factory',observer_factory),
                            ('files_factory',remote_files_factory),('probe_factory',remote_probe_factory)]:
            if value is not None: options[name]=value
        return remote_execute(journal,**options)
    return execute(journal,archive=archive,docker_root=accepted['destinations']['docker'],lock_root=locks,
        fresh_plan=fresh,revalidate=checked,check=check,policy=policy,runner_factory=runner_factory,
        observer_factory=observer_factory,now=now)


def reconcile(*,directory,server_store,image_store,image_root,journal_root,attempt,revalidate,check=lambda:None,
              runner_factory=None,lock_root=None,session=None,server_connection=None,remote_files_factory=None,remote_probe_factory=None):
    """Observe an existing local attempt, without acquiring/releasing its lease."""
    from .clab_image_load_journal import ATTEMPT,private
    from .lab_image_preflight import LocalImageRunner
    if not isinstance(attempt,str) or not ATTEMPT.fullmatch(attempt): fail('Image attempt ID が不正です。','CLAB_IMAGE_LOAD_JOURNAL')
    root=Path(journal_root).absolute();private(root);folder=root/attempt;private(folder)
    request=read(folder/'request.json')
    if (not isinstance(request,dict) or set(request)!={'schema_version','attempt_id','actor','reason','plan','accepted_at','context'}
            or type(request['schema_version']) is not int or request['schema_version']!=1 or request['attempt_id']!=attempt
            or not isinstance(request['plan'],dict) or not isinstance(request['context'],dict)):
        fail('登録 Project と結び付いた Image journal が必要です。','CLAB_IMAGE_LOAD_JOURNAL')
    from .clab_image_load_plan import stamp
    stamp(request['accepted_at'])
    pin=request['context'];plan=request['plan'];server_pin=plan.get('server',{})
    validated_plan(plan,plan.get('confirmation'))
    _,metadata,server,initial,objects,archive,checked=pinned_source(directory=directory,server_store=server_store,
        image_store=image_store,image_root=image_root,server_id=server_pin.get('id'),server_revision=server_pin.get('revision'),
        artifact_id=pin.get('artifact_id'),artifact_revision=pin.get('artifact_revision'),revalidate=revalidate,check=check,session=session)
    if (metadata['id']!=pin.get('project_id')
            or hashlib.sha256(encoded(initial)).hexdigest()!=pin.get('source_sha256')
            or not isinstance(pin.get('destinations'),dict) or server['runtime_root']!=pin['destinations'].get('staging')
            or catalog.load(objects,initial['id'],check=check)!=initial['inspection']):
        fail('照会対象の Project・server・Image 登録が変わっています。自動再送しません。')
    locks=LockRoot(lock_root or Path(server_store).absolute().parent/'runtime-locks')
    if locks.root==root or locks.root in root.parents or root in locks.root.parents:
        fail('journal と共通 runtime lock は別の root にしてください。','CLAB_IMAGE_LOAD_JOURNAL')
    with locks.guard():
        journal=ImageLoadJournal.begin(root,attempt,plan,confirmation=plan.get('confirmation'),actor=request['actor'],
            reason=request['reason'],acknowledge=True,revalidate=checked,check=check,context=pin)
    if journal.snapshot()['intent'] is None and plan.get('load_required') is True:
        fail('未送信の導入 attempt です。照会から load を実行しません。','CLAB_IMAGE_LOAD_REPLAY')
    if server['transport']=='ssh':
        from .clab_image_load_ssh import observe as remote_observe
        from .clab_image_load_journal import ssh_descriptor
        actual=ssh_descriptor(server_connection or (session.description() if session else None))
        if actual!=pin.get('ssh_server'): fail('元の Image 導入と今回の SSH context が一致しません。')
        options=dict(session=session,session_pin=actual,server_root=server['runtime_root'],lock_root=locks,
            revalidate=checked,check=check)
        for name,value in [('observer_factory',runner_factory),('files_factory',remote_files_factory),('probe_factory',remote_probe_factory)]:
            if value is not None: options[name]=value
        return remote_observe(journal,**options)
    if 'ssh_server' in pin or server_connection is not None: fail('local の照会に SSH context を指定できません。')
    checked()
    runner=runner_factory(server['docker_endpoint'],check) if runner_factory else LocalImageRunner(endpoint=server['docker_endpoint'],check=check)
    return observe(journal,runner=runner,revalidate=checked,check=check,coordination=locks)
