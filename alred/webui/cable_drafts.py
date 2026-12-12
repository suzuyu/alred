"""Authorized cable intent persistence through the common Project service."""
import json
import shlex

from .artifact_views import resolve, verified
from .config import WebUIError
from .audit_usage import require_capacity
from ..cable_plan import parse
from ..cable_plan_drafts import read, save


def manage(inventory, jobs, token, ident, artifact_id, body=None):
    payload, _, _, entry, path = resolve(jobs, token, ident, artifact_id)
    if payload.get('kind') != 'topology-generate' or entry['path'] != 'report/physical-cables.json':
        raise WebUIError('CABLE_PLAN_INVALID', '固定したケーブル帳票を選択してください。', 422)
    if entry['size'] > 64 * 1024**2:
        raise WebUIError('CABLE_PLAN_INVALID', '下書き用帳票の上限は 64 MiB です。描画範囲を絞って再生成してください。', 413)
    with verified(jobs, token, ident, path, entry) as stream:
        source = stream.read(64 * 1024**2 + 1)
    with jobs.store.transaction() as db:
        actor, row = jobs.access(db, token, ident)
        if not jobs.permitted(db, actor['user_id'], json.loads(row['payload'])):
            raise WebUIError('WEBUI_FORBIDDEN', '対象範囲の計画・機密参照権限が必要です。', 403)
        _, project = inventory.registered(db, payload['project'])
        state = project.inspect()
        inventory.require_identity(db, payload['project'], state)
        jobs.store.audit(db, actor['user_id'], 'cable.draft.' + ('save.intent' if body else 'read'), 'success', ident)
        if body:
            require_capacity(jobs.store, project.root, additional_bytes=len(body.csv.encode()) * 8 + 65536)
            value = save(project, ident, body.revision, source, body.csv, actor='web:' + actor['user_id'])
        else:
            value = read(project, ident, source)
    value['rows'] = parse(value['csv'].encode()) if value.get('csv') else []
    value['cli'] = shlex.join(['alred', 'project', 'cable-plan', '--project-dir', str(project.root),
                              '--source-report', str(path), '--draft-id', ident])
    return value
