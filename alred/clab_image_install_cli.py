"""Explicit registered local load/reconciliation, standalone OS authorization."""
import getpass
import json
from pathlib import Path
import sqlite3
import sys

from .clab_image_install_service import install,reconcile
from .clab_image_load_journal import read
from .clab_servers import ServerError
from .clab_environment import ProbeError
from .project import ProjectError
from .runtime_locks import LockError
from .ssh_bastion import BastionError
from .webui.config import WebUIError


def run(args):
    parent=Path(args.store).absolute().parent
    common=dict(directory=args.directory,server_store=args.store,image_store=args.image_store or Path(args.image_root)/'catalog.sqlite3',
        image_root=args.image_root,journal_root=args.journal_root or parent/'image-load-journals',attempt=args.attempt,revalidate=lambda:None)
    try:
        from .project import Project
        from .ssh_bastion_cli import configured
        from .ssh_bastion import load_session
        identity=Project(args.directory).inspect()['project']['id']
        with configured(args,purpose='server',project_identity=identity) as session:
            def revalidate():
                if session is None: return
                fixed=args._ssh_bastion_record
                current,_=load_session(fixed['source_path'],fixed['route_id'],session.credentials,
                    expected=fixed,project=identity,origin='cli',purpose='server')
                current.close()
            common.update(session=session,server_connection=getattr(args,'_ssh_bastion_record',None),revalidate=revalidate)
            if args.image_action=='load':
                result=install(read(Path(args.preview_file).absolute()),**common,lock_root=args.lock_root or parent/'runtime-locks',
                    confirmation=args.confirmation,actor=getpass.getuser(),reason=args.reason,acknowledge=args.acknowledge_image_load)
            else:
                result=reconcile(**common,lock_root=args.lock_root or parent/'runtime-locks')
        print(json.dumps(result,ensure_ascii=False,indent=2))
        success=result['state']=='IMAGE_PRESENT_VERIFIED' and (args.image_action=='observe' or result['reply'] is None or result['reply']['returncode']==0)
        return 0 if success else 2
    except (ServerError,ProbeError,ProjectError,LockError,WebUIError,BastionError) as exc:
        print(json.dumps(dict(code=exc.code,message=str(exc)),ensure_ascii=False),file=sys.stderr);return 2
    except TimeoutError:
        print(json.dumps(dict(code='CLAB_IMAGE_LOAD_UNKNOWN',message='導入応答を確認できません。journal と共通 lock を保持しています。load を再送せず、image-load-observe とロック診断で確認してください。'),ensure_ascii=False),file=sys.stderr);return 2
    except (OSError,sqlite3.Error):
        print(json.dumps(dict(code='CLAB_IMAGE_STORAGE',message='登録・Image object・journal・容量を確認してください。送信済み intent がある場合は再送せず、image-load-observe とロック診断で確認してください。'),ensure_ascii=False),file=sys.stderr);return 2


def add_parser(commands):
    for command,action in [('image-load','load'),('image-load-observe','observe')]:
        parser=commands.add_parser(command,help='Explicit registered local/SSH image load' if action=='load' else 'Read-only existing Image attempt; never resend or unlock')
        parser.add_argument('--directory',required=True,help='Existing authorized Project')
        parser.add_argument('--store',default='.alred/clab-servers.sqlite3')
        parser.add_argument('--image-root',default='.alred/image-artifacts')
        parser.add_argument('--image-store',help='Existing registry; default <image-root>/catalog.sqlite3')
        parser.add_argument('--journal-root',help='Private immutable attempts; default <store parent>/image-load-journals')
        parser.add_argument('--attempt',required=True,help='32 lowercase hex attempt ID; do not reuse a sent attempt')
        parser.add_argument('--lock-root',help='Common daemon lock directory; default <store parent>/runtime-locks')
        if action=='load':
            parser.add_argument('--preview-file',required=True,help='Private JSON output of image-load-preview')
            parser.add_argument('--confirmation',required=True,help='Exact plan confirmation SHA-256')
            parser.add_argument('--acknowledge-image-load',action='store_true',help='Explicitly confirm this Docker daemon/image change')
            parser.add_argument('--reason',required=True)
        from .ssh_bastion_cli import add_arguments
        add_arguments(parser)
        parser.set_defaults(func=run,image_action=action)
