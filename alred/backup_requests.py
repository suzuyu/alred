"""Persisted backup selection, not persisted passphrases or mutable file lists."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex

from . import backup_web_targets as targets
from .backup_engine import estimate
from .backup_barrier import maintenance, runtime_blocker
from .backup_snapshot import fail
from .webui.config import private_directory, atomic_private, read_private

OPTIONS={'profile','config_history','include_config_git','include_operations','include_images'}


def cli_prefix(settings,config_file=None):
    args=['alred','webui']
    if config_file: args.extend(['--config',str(config_file)])
    for name,path in sorted(settings.definitions.items()):
        args.extend(['--'+name.replace('_','-'),str(path)])
    if settings.cert and settings.key:
        args.extend(['--tls-cert',str(settings.cert),'--tls-key',str(settings.key)])
    if settings.runtime: args.extend(['--runtime-config',str(settings.runtime.source)])
    return args


def fingerprint(selection):
    value=dict(registry=selection['registry'],members=selection['members'],metadata=selection['metadata'],
               projects=[dict(project=p['project_fingerprint'],catalog=p['catalog_fingerprint']) for p in selection['projects']])
    # Excluded transient paths may appear/disappear; the selection policy and
    # included members are pinned instead of cache-directory existence.
    value['metadata']=dict(value['metadata']);value['metadata'].pop('excluded',None)
    value['metadata'].pop('product_version', None)
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def selection(settings, options, *, config_file=None, check=lambda:None):
    if set(options)!=OPTIONS:
        fail('backup の選択項目を確認してください。')
    return targets.plan(settings.state,definitions=settings.definitions,tls_cert=settings.cert,tls_key=settings.key,
                        runtime=settings.runtime,extra_files={'webui-config':config_file} if config_file else {},check=check,**options)


def make(settings, options, output_directory, *, config_file=None, check=lambda:None):
    output=Path(output_directory).absolute()
    if output.resolve()!=output or not output.is_dir():
        fail('backup 保存先は既存の実 directory を指定してください。')
    accepted=selection(settings,options,config_file=config_file,check=check)
    roots=[Path(accepted['state']),*[Path(p['root']) for p in accepted['projects']]]
    if any(output==r or r in output.parents for r in roots):
        fail('この adapter の backup 保存先は対象 root の外に指定してください。')
    summary=estimate(accepted['members'],output,check=check)
    ident=secrets.token_hex(16)
    record=dict(schema_version=1,id=ident,created_at=datetime.now(timezone.utc).isoformat(),options=options,
                config_file=str(Path(config_file).absolute()) if config_file else None,
                output_directory=str(output),fingerprint=fingerprint(accepted),estimate=summary)
    folder=settings.state/'backup-plans';private_directory(folder)
    atomic_private(folder/(ident+'.json'),(json.dumps(record,sort_keys=True)+'\n').encode())
    command=cli_prefix(settings,config_file)+['backup','plan','--state-dir',str(settings.state),'--output-directory',str(output),
        '--profile',options['profile'],'--config-history',options['config_history']]
    for name in ('include_config_git','include_operations','include_images'):
        if options[name]: command.append('--'+name.replace('_','-'))
    create_command=cli_prefix(settings,config_file)+['backup','create','--state-dir',str(settings.state),'--plan',ident]
    return dict(record,metadata=accepted['metadata'],project_count=len(accepted['projects']),
                cli_plan=shlex.join(command),cli_create=shlex.join(create_command),
                observations=[row for p in accepted['projects'] if p['collection'] for row in p['collection']['observations']],
                blocker=runtime_blocker(accepted['runtime_roots']),executed=False)


def load(settings, ident):
    if not isinstance(ident,str) or not re.fullmatch(r'[a-f0-9]{32}',ident):
        fail('backup plan ID は 32 桁の小文字 hex にしてください。')
    record=json.loads(read_private(settings.state/'backup-plans'/(ident+'.json'),maximum=1024**2))
    if not isinstance(record,dict) or set(record)!={'schema_version','id','created_at','options','config_file','output_directory','fingerprint','estimate'} or record['id']!=ident or record['schema_version']!=1:
        fail('保存された backup plan の形式が不正です。')
    return record


def execute(settings, ident, passphrase, *, config_file=None, check=lambda:None, phase=lambda value:None, backup_job_id=None):
    try:
        with maintenance(settings.state):
            return _execute(settings,ident,passphrase,config_file,check,phase,backup_job_id)
    except BlockingIOError:
        fail('別のバックアップ・復元処理が実行中です。')


def _execute(settings,ident,passphrase,config_file,check,phase,backup_job_id):
    record=load(settings,ident)
    config=str(Path(config_file).absolute()) if config_file else None
    if record['config_file']!=config:
        fail('計画時と同じ WebUI 起動設定を指定してください。')
    accepted=selection(settings,record['options'],config_file=config_file,check=check)
    if fingerprint(accepted)!=record['fingerprint']:
        fail('見積り後に対象・設定・生成世代が変更されています。新しい backup plan を確認してください。')
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output=Path(record['output_directory'])/f'alred-backup-{stamp}-{record["options"]["profile"]}-{ident}.tar.gz.zip'
    # Private output receipt ensures one successful create per accepted plan.
    receipt=settings.state/'backup-plans'/(ident+'.result.json')
    if receipt.exists() or receipt.is_symlink():
        fail('この backup plan は実施済みです。一覧を確認し、再作成には新しい plan を使用してください。')
    from .runtime_locks import LockRoot
    # Keep this coordination lock outside the runtime roots frozen by backup.
    with LockRoot(settings.state/'backup-plans/.locks').acquire(['output:backup-'+ident],'offline-analysis'):
        if receipt.exists() or receipt.is_symlink():
            fail('この backup plan は実施済みです。')
        atomic_private(receipt,(json.dumps(dict(phase='STARTED',output=str(output)))+'\n').encode())
        try:
            result=targets.create(accepted,output,passphrase,check=check,phase=phase,backup_job_id=backup_job_id)
            result['phase']='COMPLETED'
            result['product_version']=accepted['metadata']['product_version']
            atomic_private(receipt,(json.dumps(result,sort_keys=True)+'\n').encode())
            return result
        except BaseException as exc:
            status=dict(phase='UNKNOWN' if output.exists() else 'FAILED',output=str(output),error=getattr(exc,'code','BACKUP_FAILED'))
            if getattr(exc,'reason',None) in ('lock','hold','both'):
                status['blocker'] = exc.reason
            try: atomic_private(receipt,(json.dumps(status)+'\n').encode())
            except OSError as write_error: exc.add_note('backup 試行記録の保存失敗: '+type(write_error).__name__)
            raise
