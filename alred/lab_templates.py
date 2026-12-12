"""Revision-checked LabTransformParameters; no credential resolution or execution."""
import hashlib
import re

from .clab_servers import ServerError
from .project import load_text
from .schema import validate_document, DocumentValidationError, UnsupportedSchemaError


class TemplateError(ServerError):
    def __init__(self, message, code='CLAB_TEMPLATE_INVALID'):
        super().__init__(message, code)


def identity(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', value):
        raise TemplateError('server／template ID の形式を確認してください。')
    return value


def initialize(db):
    for statement in (
        'CREATE TABLE IF NOT EXISTS lab_template_sets(server_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, default_id TEXT)',
        'CREATE TABLE IF NOT EXISTS lab_templates(server_id TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, enabled INTEGER NOT NULL, PRIMARY KEY(server_id,id))',
        'CREATE TABLE IF NOT EXISTS lab_template_history(server_id TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL, sha256 TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(server_id,id,revision))',
    ):
        db.execute(statement)


def listing(db, server_id, *, include_disabled=True):
    identity(server_id)
    scope = db.execute('SELECT revision,default_id FROM lab_template_sets WHERE server_id=?',(server_id,)).fetchone()
    result = dict(server_id=server_id, revision=scope[0] if scope else 0, default_id=scope[1] if scope else None, items=[])
    for row in db.execute('SELECT t.id,t.revision,t.enabled,h.document,h.sha256 FROM lab_templates t JOIN lab_template_history h ON h.server_id=t.server_id AND h.id=t.id AND h.revision=t.revision WHERE t.server_id=? ORDER BY t.id', (server_id,)):
        if include_disabled or row[2]:
            result['items'].append(dict(id=row[0], revision=row[1], enabled=bool(row[2]), document=row[3], sha256=row[4]))
    return result


def save(db, server_id, template_id, document, *, expected_revision, enabled, default, actor, at):
    identity(server_id); identity(template_id)
    if not db.in_transaction:
        raise TemplateError('template 保存には transaction が必要です。')
    if (type(expected_revision) is not int or expected_revision < 0 or type(enabled) is not bool or type(default) is not bool
            or not isinstance(actor, str) or not actor or len(actor) > 256
            or not isinstance(at, str) or not at or len(at) > 128):
        raise TemplateError('期待 revision・有効状態・実施者を確認してください。')
    if default and not enabled:
        raise TemplateError('無効な template は既定にできません。')
    if not isinstance(document, str) or not 1 <= len(document.encode()) <= 2 * 1024**2:
        raise TemplateError('template YAML は 2 MiB 以下で指定してください。')
    value = load_text(document)
    try:
        validate_document(value, kind='LabTransformParameters')
    except (DocumentValidationError, UnsupportedSchemaError) as exc:
        raise TemplateError('LabTransformParameters の schema・kind・spec を確認してください。入力値はエラーへ掲載しません。') from exc
    current = listing(db, server_id)
    if current['revision'] != expected_revision:
        raise TemplateError('テンプレート一覧が更新されています。再読込して確認してください。', 'CLAB_TEMPLATE_CONFLICT')
    existing = next((v for v in current['items'] if v['id'] == template_id), None)
    if existing is None and len(current['items']) >= 1000:
        raise TemplateError('サーバーごとの template 上限は 1,000 件です。')
    revision = existing['revision'] + 1 if existing else 1
    digest = hashlib.sha256(document.encode()).hexdigest()
    db.execute('INSERT INTO lab_template_history VALUES(?,?,?,?,?,?,?)', (server_id, template_id, revision, document, digest, actor, at))
    db.execute('INSERT INTO lab_templates VALUES(?,?,?,?) ON CONFLICT(server_id,id) DO UPDATE SET revision=excluded.revision,enabled=excluded.enabled', (server_id, template_id, revision, int(enabled)))
    default_id = template_id if default else None if current['default_id'] == template_id else current['default_id']
    db.execute('INSERT INTO lab_template_sets VALUES(?,?,?) ON CONFLICT(server_id) DO UPDATE SET revision=excluded.revision,default_id=excluded.default_id', (server_id, expected_revision + 1, default_id))
    return listing(db, server_id)


def selection(db, server_id, template_id, revision):
    value = listing(db, server_id, include_disabled=False)
    item = next((v for v in value['items'] if v['id'] == template_id), None)
    if item is None or item['revision'] != revision:
        raise TemplateError('選択した template が無効または更新されています。再選択してください。', 'CLAB_TEMPLATE_CONFLICT')
    # Values, not dynamic references, are passed to the existing generator.
    return dict(server_id=server_id, template_id=template_id, revision=revision,
                sha256=item['sha256'], document=item['document'])


def origin(value):
    if (not isinstance(value, dict) or set(value) != {'server_id','template_id','revision','sha256'}
            or type(value['revision']) is not int or value['revision'] < 1
            or not isinstance(value['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', value['sha256'])):
        raise TemplateError('template の出典 ID・revision・hash を確認してください。')
    identity(value['server_id']); identity(value['template_id'])
    return dict(value)
