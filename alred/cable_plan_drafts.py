"""Project-scoped cable intent, shared by CLI and Web and tied to source hashes."""
import csv
import io
import json
import time

from .cable_plan import COLUMNS, parse, validate_against_report
from .collection_catalog import encoded, sha
from .project import key, fail


def report(raw):
    if not isinstance(raw, bytes) or len(raw) > 64 * 1024**2:
        fail('観測帳票は 64 MiB 以下の JSON にしてください。', 'CABLE_PLAN_INVALID')
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        fail('観測帳票の JSON を確認してください。', 'CABLE_PLAN_INVALID')
    validate_against_report(value, [])
    return value


def _read(project, draft_id):
    key(draft_id)
    path = project.path(f'settings/cable-plans/{draft_id}.json')
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        fail('ケーブル下書きの file 種別・容量を確認してください。', 'CABLE_PLAN_INVALID')
    try:
        value = json.loads(path.read_text())
        if (value['schema_version'] != 1 or value['draft_id'] != draft_id
                or type(value['revision']) is not int or value['revision'] < 1
                or not isinstance(value['csv'], str) or value['csv_sha256'] != sha(value['csv'].encode())):
            raise ValueError()
        parse(value['csv'].encode())
        return value
    except (ValueError, KeyError, TypeError):
        fail('ケーブル下書きの形式・hash を確認してください。', 'CABLE_PLAN_INVALID')


def read(project, draft_id, source):
    observed = report(source)
    with project.locked(readonly=True) as db:
        value = _read(project, draft_id)
        ident = project.meta(db)['id']
    if value is None:
        return dict(schema_version=1, draft_id=draft_id, revision=0, source_sha256=sha(source))
    if value.get('project_id') != ident or value.get('source_sha256') != sha(source):
        fail('下書きの Project／観測帳票が一致しません。新しい帳票から別の下書きを作成してください。', 'PROJECT_CONFLICT')
    validate_against_report(observed, parse(value['csv'].encode()))
    return value


def save(project, draft_id, revision, source, csv_text, *, actor='cli'):
    key(draft_id)
    if type(revision) is not int or revision < 0 or not isinstance(csv_text, str):
        fail('期待 revision と CSV を指定してください。', 'CABLE_PLAN_INVALID')
    rows = parse(csv_text.encode())
    validate_against_report(report(source), rows)
    # Normalize CSV quoting while retaining order and every explicit empty field.
    text = io.StringIO(newline='')
    writer = csv.DictWriter(text, fieldnames=COLUMNS); writer.writeheader(); writer.writerows(rows)
    csv_text = text.getvalue()
    with project.locked() as db:
        previous = _read(project, draft_id)
        if (previous['revision'] if previous else 0) != revision:
            fail('他の操作で下書きが更新されています。再読込して確認してください。', 'PROJECT_CONFLICT')
        ident = project.meta(db)['id']
        if previous and (previous.get('project_id') != ident or previous.get('source_sha256') != sha(source)):
            fail('下書きの元帳票を別の帳票へ変更できません。別名で作成してください。', 'PROJECT_CONFLICT')
        value = dict(schema_version=1, project_id=ident, draft_id=draft_id, revision=revision + 1,
                     source_sha256=sha(source), csv_sha256=sha(csv_text.encode()), csv=csv_text,
                     updated_at=time.time(), status='UNVERIFIED', applies_changes=False)
        project.capacity(len(encoded(value)) * 2 + 65536)
        db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'cable.draft.save.intent', draft_id)); db.commit()
        project.write(f'settings/cable-plans/{draft_id}.json', encoded(value).decode())
        db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'cable.draft.save', draft_id)); db.commit()
    return value
