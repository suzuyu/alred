"""Offline management backup CLI. Passphrases never enter arguments or plans."""
from dataclasses import replace
import getpass
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

from ..backup_crypto import BackupCryptoError, password, decrypt
from ..backup_snapshot import BackupSnapshotError
from ..project import ProjectError
from ..collection_catalog import CatalogError
from ..runtime_locks import LockError
from ..ssh_bastion import BastionError
from .config import WebUIError, load_settings, read_private


def secret(args, *, confirm=False):
    if args.passphrase_file:
        value=read_private(Path(args.passphrase_file).absolute(),maximum=1024).decode('utf-8').rstrip('\r\n')
    else:
        if not sys.stdin.isatty():
            raise BackupCryptoError('TTY の対話入力または --passphrase-file を指定してください。')
        value=getpass.getpass('Backup passphrase: ')
        if confirm and value!=getpass.getpass('Confirm backup passphrase: '):
            raise BackupCryptoError('passphrase が一致しません。')
    password(value)
    return value


def run(args):
    try:
        action=args.backup_command
        if action=='restore-activate':
            from ..backup_restore_finalize import activate
            result=activate(args.directory)
        elif action in {'verify','restore-check'}:
            from ..backup_archive import inspect_archive
            value=secret(args)
            parent=Path(args.output_directory).absolute() if action=='restore-check' else Path(tempfile.gettempdir())
            if not parent.is_dir() or parent.resolve()!=parent:
                raise BackupSnapshotError('既存の実出力 directory を指定してください。')
            with tempfile.TemporaryDirectory(prefix='.alred-backup-verify-',dir=parent) as temp:
                plaintext=Path(temp)/'backup.tar.gz'
                decrypt(args.archive,plaintext,value,maximum_bytes=args.max_bytes)
                target=Path(temp)/'snapshot' if action=='verify' else parent/'restored'
                result=inspect_archive(plaintext,target,maximum_bytes=args.max_bytes,check=lambda:None,
                                       prepare_web_restore=action=='restore-check')
                manifest=result['manifest']
                if action=='restore-check':
                    metadata=manifest.get('metadata')
                    if not isinstance(metadata,dict) or not isinstance(metadata.get('project_mapping'),dict) or not isinstance(metadata.get('collections'),list):
                        raise BackupSnapshotError('管理 backup の Project 対応・collection 選択 metadata がありません。')
                    from ..backup_catalog_restore import prepare as catalog_prepare
                    from ..backup_restore_management import prepare as management_prepare
                    for selected in manifest['metadata'].get('collections',[]):
                        catalog_prepare(target,manifest,selected,check=lambda:None)
                    report=management_prepare(target,manifest,manifest['metadata']['project_mapping'])
                    from ..backup_operation_aliases import restore as aliases_restore
                    aliases = aliases_restore(target, manifest)
                    from ..backup_restore_settings import prepare as settings_prepare
                    settings_report=settings_prepare(target,manifest,report)
                    from ..backup_restore_artifacts import prepare as artifacts_prepare
                    artifact_report=artifacts_prepare(target,manifest,report)
                    from ..backup_restore_job_references import prepare as references_prepare
                    reference_report=references_prepare(target,manifest,report,artifact_report)
                    from ..backup_restore_finalize import seal
                    sealed=seal(target,manifest)
                    result=dict(report,folder=str(target),operation_aliases=aliases,settings=settings_report,
                                artifacts=dict(summary=artifact_report['summary'],report=str(target/'restore-artifacts.json')),
                                job_references=reference_report,final_review=sealed,ready_for_activation=True,pending_gates=[])
                else:
                    result=dict(verified_files=True,activated=False,files=len(manifest['files']),snapshot_at=manifest['snapshot_at'])
        else:
            from .. import backup_requests
            from .cli import StateLock
            settings=load_settings(args)
            if args.state_dir: settings=replace(settings,state=Path(args.state_dir).absolute())
            if action=='plan':
                options={name:getattr(args,name) for name in backup_requests.OPTIONS}
                result=backup_requests.make(settings,options,args.output_directory,config_file=args.config)
            else:
                value=secret(args,confirm=True)
                # CLI backup does not implicitly pause a running Web process.
                # Web's own job path uses the same finite-wait writer barrier.
                with StateLock(settings.state/'server.lock'):
                    result=backup_requests.execute(settings,args.plan,value,config_file=args.config)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0
    except (BackupCryptoError,BackupSnapshotError,ProjectError,CatalogError,LockError,BastionError,WebUIError) as exc:
        print(json.dumps(dict(code=exc.code,message=str(exc)),ensure_ascii=False),file=sys.stderr)
        return 2
    except (OSError,UnicodeError,sqlite3.Error,json.JSONDecodeError):
        print(json.dumps(dict(code='BACKUP_STORAGE',message='対象・保存先・plan・archive の file、形式、権限を確認してください。'),ensure_ascii=False),file=sys.stderr)
        return 2


def add_parser(commands):
    parser=commands.add_parser('backup',help='Plan/create encrypted management backups or verify an isolated restore; never restart devices')
    actions=parser.add_subparsers(dest='backup_command',required=True)
    plan=actions.add_parser('plan',help='Estimate all registered Projects and management data; does not freeze or copy data')
    plan.add_argument('--state-dir')
    plan.add_argument('--output-directory',required=True,help='Existing output directory outside backed-up roots')
    plan.add_argument('--profile',choices=['management','management-config','management-latest','full'],default='management-config')
    plan.add_argument('--config-history',choices=['latest','all'],default='latest')
    for name in ('include-config-git','include-operations','include-images'):
        plan.add_argument('--'+name,action='store_true')
    create=actions.add_parser('create',help='Create one verified AES256 encrypted archive from an unchanged plan; stop WebUI first')
    create.add_argument('--state-dir')
    create.add_argument('--plan',required=True)
    create.add_argument('--passphrase-file',help='Private UTF-8 file; omitted: prompt on TTY')
    verify=actions.add_parser('verify',help='Decrypt and validate every member in a private temporary directory')
    restore=actions.add_parser('restore-check',help='Prepare an isolated recovery review; does not activate a restored WebUI')
    restore.add_argument('--output-directory',required=True,help='Existing directory; its restored/ child must not exist')
    activate=actions.add_parser('restore-activate',help='Verify sealed isolated recovery while stopped and authorize startup; never start or replay jobs')
    activate.add_argument('--directory',required=True,help='Unmoved restored/ directory from restore-check')
    for command in (verify,restore):
        command.add_argument('--archive',required=True)
        command.add_argument('--passphrase-file')
        command.add_argument('--max-bytes',type=int,default=256*1024**3,help='Maximum compressed/decompressed plaintext bytes (default: 256 GiB)')
    for command in (plan,create,verify,restore,activate): command.set_defaults(func=run)
