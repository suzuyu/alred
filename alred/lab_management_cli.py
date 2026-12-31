"""Private standalone registry adapter for management networks."""

import json
import sqlite3
import sys
from . import lab_management as networks
from .clab_registry_store import transaction
from .clab_servers import ServerError
from .project import ProjectError, load_text
from .project_cli import read_input


def run(args):
    try:
        with transaction(args.store) as db:
            networks.initialize(db)
            data = load_text(read_input(args.input)) if args.input else {}
            if args.action == "list":
                result = networks.listing(db, args.server_id)
            elif args.action in ("save", "release"):
                fn = networks.save if args.action == "save" else networks.release
                result = fn(db, args.server_id, data, args.revision, "cli")
            else:
                networks.require(
                    args.project and args.lab and args.host,
                    "--project、--lab、--host を指定してください。",
                )
                scope = args.project
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='project_identities'"
                ).fetchone():
                    row = db.execute(
                        "SELECT scope_id FROM project_identities WHERE metadata_id=?",
                        (args.project,),
                    ).fetchone()
                    networks.require(row, "Web 登録の Project ID を指定してください。")
                    scope = row[0]
                p = next(
                    (
                        o["profile"]
                        for o in networks.options(db, scope, args.project, args.lab)
                        if o["profile"]["server"] == args.server_id
                        and o["profile"]["network"] == args.network
                    ),
                    None,
                )
                networks.require(p, "管理網を選択してください。")
                selection = data if args.input else dict(profile=p, assignments={})
                networks.require(
                    isinstance(selection, dict) and selection.get("profile") == p,
                    "管理網の版が変わりました。",
                )
                value = networks.allocate(
                    db,
                    scope,
                    args.project,
                    args.lab,
                    args.host,
                    selection,
                    "cli" if args.action == "reserve" else None,
                )
                result = (
                    value if args.action == "preview" else networks.management(value)
                )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ServerError, ProjectError, OSError, sqlite3.Error) as exc:
        print(
            json.dumps(
                dict(
                    code=getattr(exc, "code", "CLAB_MANAGEMENT_STORAGE"),
                    message=str(exc)
                    if isinstance(exc, (ServerError, ProjectError))
                    else "管理 DB と入力を確認してください。",
                ),
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


def add_parser(commands):
    parser = commands.add_parser(
        "management", help="List, configure and reserve external management addresses"
    )
    parser.add_argument(
        "action", choices=["list", "save", "preview", "reserve", "release"]
    )
    parser.add_argument("--store", required=True)
    parser.add_argument("--server-id", required=True)
    parser.add_argument("--revision", type=int)
    parser.add_argument("--input")
    parser.add_argument("--network")
    parser.add_argument("--project")
    parser.add_argument("--lab")
    parser.add_argument("--host", action="append")
    parser.set_defaults(func=run)
