"""Standalone template store adapter; no Web login, SSH or device access."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

from . import lab_templates as templates
from .project import ProjectError
from .schema import DocumentValidationError, UnsupportedSchemaError


def run(args):
    try:
        from .webui.config import WebUIError
        from .runtime_capacity import inspect_capacity
        from .clab_registry_store import transaction
        path = Path(args.store).absolute()
        with transaction(path) as db:
            templates.initialize(db)
            if args.yaml:
                if args.export or not args.id or args.revision is None:
                    raise templates.TemplateError('保存には --id と --revision が必要です。export とは分けてください。')
                from .project_cli import read_input
                text = read_input(args.yaml)
                if inspect_capacity(path.parent, len(text.encode()) * 4 + 65536)['status'] not in {'ok', 'warning'}:
                    raise templates.TemplateError('template の保存容量を確保できません。')
                result = templates.save(db, args.server_id, args.id, text, expected_revision=args.revision,
                    enabled=not args.disabled, default=args.default, actor='cli', at=datetime.now(timezone.utc).isoformat())
            else:
                if args.revision is not None or args.default or args.disabled:
                    raise templates.TemplateError('保存 option には --yaml が必要です。')
                result = templates.listing(db, args.server_id)
            if args.export:
                selected = next((v for v in result['items'] if v['id'] == args.id), None)
                if not selected: raise templates.TemplateError('export する template ID を選択してください。')
                output = selected['document'].rstrip('\n')
            else:
                output = json.dumps(result, ensure_ascii=False, indent=2)
        print(output)
        return 0
    except (templates.ServerError, ProjectError, DocumentValidationError, UnsupportedSchemaError, WebUIError) as exc:
        print(json.dumps(dict(code=getattr(exc, 'code', 'CLAB_TEMPLATE_INVALID'), message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, sqlite3.Error):
        print(json.dumps(dict(code='CLAB_TEMPLATE_STORAGE', message='template store の path・権限・同時更新を確認してください。')), file=sys.stderr)
        return 2


def add_parser(commands):
    p = commands.add_parser('template', help='List/save/export revisioned LabTransformParameters without accessing the execution server')
    p.add_argument('--store', default='.alred/lab-templates.sqlite3', help='Private SQLite file; explicitly select Web management DB to share')
    p.add_argument('--server-id', required=True)
    p.add_argument('--id', help='Template ID; unique within the server')
    p.add_argument('--yaml', help='LabTransformParameters to save; omit to list')
    p.add_argument('--revision', type=int, help='Expected server template list revision for save')
    p.add_argument('--default', action='store_true', help='Select this enabled template as the server default')
    p.add_argument('--disabled', action='store_true')
    p.add_argument('--export', action='store_true', help='Write the selected template YAML to stdout')
    p.set_defaults(func=run)
