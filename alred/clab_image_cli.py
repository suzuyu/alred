"""Offline image catalog adapter; OS file permissions, no Web login or Docker."""
import json
import sqlite3
import sys

from . import clab_image_catalog as common
from .clab_registry_store import transaction
from .clab_servers import ServerError
from .webui.config import WebUIError


def run(args):
    try:
        root=common.root_directory(args.root)
        prepared=None
        if args.archive:
            if not args.source_note or not args.project_id or args.revision is None:
                raise ServerError('登録には --source-note、--project-id、--revision が必要です。')
            prepared=common.prepare(root,args.archive,maximum_archive_bytes=args.max_archive_bytes,
                                    maximum_content_bytes=args.max_content_bytes)
        elif args.source_note or args.project_id or args.revision is not None:
            raise ServerError('登録 option には --archive が必要です。')
        with transaction(args.store or root/'catalog.sqlite3') as db:
            common.initialize(db)
            if prepared is not None:
                common.register(db,prepared,projects=args.project_id,source_note=args.source_note,
                                actor='cli',expected_revision=args.revision)
            result=dict(items=common.listing(db),root=str(root))
        print(json.dumps(result,ensure_ascii=False,indent=2)); return 0
    except (ServerError,WebUIError) as exc:
        print(json.dumps(dict(code=exc.code,message=str(exc)),ensure_ascii=False),file=sys.stderr); return 2
    except (OSError,sqlite3.Error):
        print(json.dumps(dict(code='CLAB_IMAGE_STORAGE',message='Image 保管先の file・権限・容量・同時更新を確認してください。'),ensure_ascii=False),file=sys.stderr); return 2


def add_parser(commands):
    parser=commands.add_parser('image-catalog',help='List/register verified local Docker-save archives; never load, pull or deploy')
    parser.add_argument('--root',default='.alred/image-artifacts',help='Private image object directory')
    parser.add_argument('--store',help='Private SQLite registry; default <root>/catalog.sqlite3, explicitly select Web DB to share')
    parser.add_argument('--archive',help='Register this local Docker-save tar/tar.gz; omit to list')
    parser.add_argument('--project-id',action='append',help='Permitted Project ID; repeat, or use * alone')
    parser.add_argument('--source-note',help='Record verified provenance and right to use/distribute; mandatory for registration')
    parser.add_argument('--revision',type=int,help='Expected registration revision; zero for new archive hash')
    parser.add_argument('--max-archive-bytes',type=int,default=64*1024**3)
    parser.add_argument('--max-content-bytes',type=int,default=128*1024**3)
    parser.set_defaults(func=run)
