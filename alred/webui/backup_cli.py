"""Offline management backup CLI. Passphrases never enter arguments or plans."""
from dataclasses import replace
import getpass
import json
from pathlib import Path
import sqlite3
import sys

from ..backup_crypto import BackupCryptoError, password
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
            from ..backup_recovery import inspect_backup
            result = inspect_backup(args.archive, secret(args), maximum_bytes=args.max_bytes,
                                    output_directory=args.output_directory if action=='restore-check' else None)
        else:
            from .. import backup_requests
            from .cli import StateLock
            settings=load_settings(args)
            if args.state_dir: settings=replace(settings,state=Path(args.state_dir).absolute())
            if action=='plan':
                options={name:getattr(args,name) for name in backup_requests.OPTIONS}
                result=backup_requests.make(settings,options,args.output_directory,config_file=args.config)
                result.pop('blocker', None)
                result['metadata'].pop('product_version', None)
            else:
                value=secret(args,confirm=True)
                # CLI backup does not implicitly pause a running Web process.
                # Web's own job path uses the same finite-wait writer barrier.
                with StateLock(settings.state/'server.lock'):
                    result=backup_requests.execute(settings,args.plan,value,config_file=args.config)
                result.pop('product_version', None)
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
