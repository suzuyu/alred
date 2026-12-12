"""Read-only image installation preview; OS authorization, no Web login."""
import json
from pathlib import Path
import sqlite3
import sys

from .clab_environment import ProbeError
from .clab_servers import ServerError
from .project import Project, ProjectError
from .ssh_bastion import BastionError
from .webui.config import WebUIError
from .clab_image_load_service import preview


def run(args):
    from .ssh_bastion_cli import configured
    from .ssh_bastion import load, read_regular, relative, fail
    from .collection_catalog import sha
    try:
        identity=Project(args.directory).inspect()['project']['id']
        with configured(args,purpose='server',project_identity=identity) as session:
            def revalidate():
                if session is None: return
                record=args._ssh_bastion_record;path=Path(record['source_path'])
                document,digest=load(path);profile=document['ssh_profiles'].get(record['profile_id'])
                if (digest!=record['source_sha256'] or not profile
                        or sha(read_regular(path.parent/relative(profile['host_key_ref'])))!=record['known_hosts_sha256']):
                    fail('Image 確認中に SSH 定義・ホスト鍵が変更されています。','SSH_ROUTE_CHANGED')
            result=preview(directory=args.directory,server_store=args.store,image_store=args.image_store or Path(args.image_root)/'catalog.sqlite3',
                image_root=args.image_root,server_id=args.server_id,server_revision=args.server_revision,
                artifact_id=args.artifact_id,artifact_revision=args.artifact_revision,session=session,revalidate=revalidate,
                server_connection=getattr(args,"_ssh_bastion_record",None))
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if result['plan']['state'] in {'READY','ALREADY_PRESENT'} else 2
    except (ProbeError,ServerError,ProjectError,BastionError,WebUIError) as exc:
        print(json.dumps(dict(code=exc.code,message=str(exc)),ensure_ascii=False),file=sys.stderr);return 2
    except (OSError,sqlite3.Error,EOFError):
        print(json.dumps(dict(code='CLAB_IMAGE_STORAGE',message='登録 store・Image object・実行先 root の存在、権限と容量を確認してください。'),ensure_ascii=False),file=sys.stderr);return 2


def add_parser(commands):
    parser=commands.add_parser('image-load-preview',help='Fresh read-only daemon/TAG/capacity check of a registered image; never load, pull or deploy')
    parser.add_argument('--directory',required=True,help='Existing Project directory for server and image grants')
    parser.add_argument('--store',default='.alred/clab-servers.sqlite3',help='Private registered server store')
    parser.add_argument('--server-id',required=True)
    parser.add_argument('--server-revision',required=True,type=int)
    parser.add_argument('--image-root',default='.alred/image-artifacts',help='Existing verified private image objects')
    parser.add_argument('--image-store',help='Private image registry; default <image-root>/catalog.sqlite3')
    parser.add_argument('--artifact-id',required=True,help='Full archive SHA-256 from image-catalog')
    parser.add_argument('--artifact-revision',required=True,type=int)
    from .ssh_bastion_cli import add_arguments
    add_arguments(parser)
    parser.set_defaults(func=run)
