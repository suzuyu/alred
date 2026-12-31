"""Standalone register/list adapter for the CLI/Web shared server registry."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

from . import clab_servers as common
from .clab_registry_store import transaction
from .runtime_capacity import inspect_capacity
from .project import ProjectError, load_text
from .webui.config import WebUIError


def run(args):
    try:
        from .clab_sharing import changing
        from contextlib import ExitStack
        with ExitStack() as locks, transaction(args.store) as db:
            common.initialize(db)
            if args.server_config:
                if args.id is None or args.revision is None:
                    raise common.ServerError('登録・更新には --id と --revision を指定してください。')
                from .project_cli import read_input
                text = read_input(args.server_config)
                if inspect_capacity(Path(args.store).absolute().parent, len(text.encode()) * 4 + 65536)["status"] not in {"ok", "warning"}:
                    raise common.ServerError("登録情報の保存容量を確保できません。", "CLAB_SERVER_CAPACITY")
                if args.revision:
                    locks.enter_context(changing(args.store, args.id))
                common.save(db, args.id, load_text(text), expected_revision=args.revision,
                            actor='cli', at=datetime.now(timezone.utc).isoformat())
            elif args.revision is not None:
                raise common.ServerError('--revision は --server-config と合わせて指定してください。')
            identifiers = [args.id] if args.id else [row[0] for row in db.execute('SELECT id FROM clab_servers ORDER BY id')]
            result = dict(items=[common.view(db, ident, include_cpu=True) for ident in identifiers])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (common.ServerError, ProjectError, WebUIError) as exc:
        print(json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, sqlite3.Error):
        print(json.dumps(dict(code='CLAB_SERVER_STORAGE', message='管理 store の path・権限・同時更新を確認してください。'), ensure_ascii=False), file=sys.stderr)
        return 2


def add_parser(commands):
    p = commands.add_parser('registry', help='List/register/update execution servers in a private local SQLite store; never connect')
    p.add_argument('--store', default='.alred/clab-servers.sqlite3', help='Private SQLite file; explicitly select Web management DB to share')
    p.add_argument('--id', help='Registered server ID; required for save')
    p.add_argument('--server-config', help='Registry config YAML/JSON; omit to list')
    p.add_argument('--revision', type=int, help='Expected server revision; zero for registration')
    p.set_defaults(func=run)
