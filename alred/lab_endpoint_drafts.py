"""Revision-checked shared CLI/Web endpoint drafts, independent of Web job DB."""
import json
import time

from .lab_endpoint_candidates import catalog
from .project import encoded, fail, key


def _path(project, lab_id, draft_id):
    key(lab_id)
    key(draft_id)
    return project.path(f'labs/{lab_id}/endpoint-drafts/{draft_id}.json')


def _read(path):
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 38 * 1024**2:
        fail('下書きが通常 file ではないか、上限を超えています。', 'PROJECT_LAB_DRAFT')
    try:
        record = json.loads(path.read_text())
        if (record['schema_version'] != 1 or not isinstance(record['revision'], int)
                or isinstance(record['revision'], bool) or record['revision'] < 1
                or not isinstance(record['linux_csv'], str) or not isinstance(record['kind_cluster_csv'], str)
                or not isinstance(record.get('image_profile', ''), str)
                or not isinstance(record['config_hashes'], dict)
                or not all(isinstance(record[k], str) for k in ('lab_id', 'draft_id', 'generation_id'))):
            raise ValueError()
        return record
    except (ValueError, TypeError, KeyError):
        fail('下書きの schema が不正です。', 'PROJECT_LAB_DRAFT')


def read(project, lab_id, draft_id):
    path = _path(project, lab_id, draft_id)
    with project.locked(readonly=True):
        record = _read(path)
    if record is None:
        return dict(schema_version=1, revision=0, lab_id=lab_id, draft_id=draft_id)
    context = catalog(project, lab_id, record['generation_id'])
    hashes = {h: v['source_sha256'] for h, v in context['hosts'].items()}
    if (record['lab_id'] != lab_id or record['draft_id'] != draft_id
            or record['config_hashes'] != hashes):
        fail('下書きの固定元 Config が一致しません。', 'PROJECT_LAB_DRAFT')
    return record


def save(project, lab_id, generation_id, draft_id, revision, linux_csv, kind_cluster_csv, *, image_profile='', actor='cli'):
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        fail('下書きの期待 revision を指定してください。', 'PROJECT_LAB_DRAFT')
    for value in (linux_csv, kind_cluster_csv, image_profile):
        if not isinstance(value, str) or len(value.encode()) > 2 * 1024**2:
            fail('CSV／Image profile 下書きは各 2 MiB 以下にしてください。', 'PROJECT_LAB_DRAFT')
    context = catalog(project, lab_id, generation_id)
    path = _path(project, lab_id, draft_id)
    with project.locked() as db:
        previous = _read(path)
        if (previous['revision'] if previous else 0) != revision:
            fail('他の操作で下書きが更新されています。再読込して確認してください。', 'PROJECT_CONFLICT')
        project.capacity(len(linux_csv.encode()) * 8 + len(kind_cluster_csv.encode()) * 8 + len(image_profile.encode()) * 8 + 65536)
        value = dict(schema_version=1, lab_id=lab_id, generation_id=generation_id, draft_id=draft_id,
                     revision=revision + 1, updated_at=time.time(), validated=False,
                     config_hashes={h: v['source_sha256'] for h, v in context['hosts'].items()},
                     linux_csv=linux_csv, kind_cluster_csv=kind_cluster_csv, image_profile=image_profile)
        db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'lab.endpoints.draft.save.intent', generation_id))
        db.commit()
        project.write(path.relative_to(project.root).as_posix(), encoded(value))
        db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'lab.endpoints.draft.save', generation_id))
        db.commit()
    return value
