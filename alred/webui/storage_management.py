"""Administrator adapter for portable Operation retention; no device access."""
import hashlib
from pathlib import Path
import re
import sqlite3
import time

from .. import operation_retention as retention
from ..operation import OperationError
from .config import WebUIError


def roots(store):
    with store.transaction() as db:
        projects = db.execute('SELECT p.scope_id,p.root,s.name FROM project_registry p JOIN scopes s ON s.id=p.scope_id').fetchall()
    items = []
    for project in projects:
        base = retention.safe(Path(project['root']))
        fabrics = retention.safe(base / 'fabrics')
        if not fabrics.is_dir():
            continue
        for fabric in sorted(fabrics.iterdir()):
            if not fabric.is_dir() or fabric.is_symlink():
                continue
            root = retention.safe(fabric / 'operations')
            candidates = [root] if root.is_dir() else []
            comparisons = retention.safe(root / 'comparisons')
            if comparisons.is_dir():
                candidates += [p for p in sorted(comparisons.iterdir()) if p.is_dir() and not p.is_symlink() and re.fullmatch('[a-f0-9]{32}', p.name)]
            for candidate in candidates:
                ident = hashlib.sha256(str(candidate).encode()).hexdigest()
                items.append(dict(id=ident, project_id=project['scope_id'], project=project['name'], fabric=fabric.name,
                                  label=project['name'] + ' / ' + fabric.name + ((' / 比較 ' + candidate.name) if candidate != root else ''), path=str(candidate)))
    return items


def authorize(store, token):
    with store.transaction() as db:
        _, failure = store._administrator(db, token, 'storage.retention.read')
        if failure:
            raise failure


def resolve(store, ident):
    result = next((item for item in roots(store) if item['id'] == ident), None)
    if not result:
        raise WebUIError('WEBUI_STORAGE_RETENTION', '登録済みの Fabric 保存先を選択してください。', 404)
    return Path(result['path'])


def listing(store, token, ident=None):
    authorize(store, token)
    try:
        if ident:
            root = resolve(store, ident)
            value = retention.plan(root)
            import shlex
            value['cli'] = 'alred operation retention --operations-root ' + shlex.quote(str(root))
            value['recovery_confirmation'] = retention.fingerprint(value['last_run'])
            return value
        from .storage_usage import measure
        with store.transaction() as db:
            paths = [r[0] for r in db.execute('SELECT root FROM project_registry')]
        return dict(roots=roots(store), storage_usage=measure(paths, store.state))
    except (OperationError, OSError, ValueError) as exc:
        raise WebUIError('WEBUI_STORAGE_RETENTION', f'保存領域・ロック・保持設定を確認してください：{exc}', 409) from exc


def mutate(store, token, body, ip):
    authorize(store, token)
    root = resolve(store, body.root_id)
    if body.action in {'archive', 'delete'} and body.confirm_id != body.change_id:
        raise WebUIError('WEBUI_STORAGE_RETENTION', '対象 Operation ID を再入力してください。', 422)
    if body.action == 'policy':
        try:
            retention.validate(body.policy)
        except OperationError as exc:
            raise WebUIError('WEBUI_STORAGE_RETENTION', str(exc), 422) from exc
    # Reauthentication and committed audit precede any filesystem mutation.
    def prepare(db, actor):
        return {'actor': actor['user_id']}, dict(root=body.root_id, action=body.action, change_id=body.change_id, reason=body.reason, policy=body.policy if body.action == 'policy' else None)
    action = 'storage.retention.cleanup.prepare' if body.action in {'delete', 'acknowledge'} else 'storage.retention.prepare'
    new_token, actor = store._admin_mutation(token, body.current_password, body.reason, ip, action, prepare)
    try:
        if body.action == 'policy':
            retention.save(root, body.policy, body.confirmation)
            result = dict(status='saved', message='保持設定を保存しました。')
        elif body.action == 'acknowledge':
            retention.acknowledge(root, body.confirmation, actor['actor'], body.reason)
            result = dict(status='acknowledged', message='保留を解除しました。原本は変更していません。整理候補を再確認してください。')
        else:
            result = retention.execute(root, body.change_id, body.action, body.confirmation, actor['actor'], body.reason)
            result['message'] = '圧縮しました。' if body.action == 'archive' else 'archive を削除しました。'
    except (OperationError, OSError, ValueError) as exc:
        result = dict(status='deferred', message=f'整理を実行できませんでした。状態を再確認してください：{exc}')
    try:
        with store.transaction() as db:
            store.audit(db, actor['actor'], 'storage.retention.result', result['status'], str(body.root_id))
    except (sqlite3.OperationalError, WebUIError, OSError):
        # The intent/audit and rotated session were already committed. Preserve
        # that session and report the outcome; never repeat a filesystem mutation.
        result['audit_pending'] = True
        result['message'] += ' 結果監査の保存が保留です。管理領域の容量と監査状態を確認してください。'
    return new_token, result


def tick(store, stopping=lambda: False):
    """Once per root per 24h while running. No catch-up or forced reference release."""
    from ..operation_content import guard
    for item in roots(store):
        if stopping():
            return
        root = Path(item['path'])
        try:
            policy, _ = retention.read(root)
            if not policy['auto_archive'] and not policy['auto_delete']:
                continue
            with guard(root):
                stamp = root / '.retention-schedule.json'
                import json
                previous = json.loads(retention.limited_read(stamp)) if stamp.exists() else {}
                if time.time() - previous.get('at', 0) < 86400:
                    continue
                # Audit availability is required even for deleting data.
                with store.transaction() as db:
                    store.audit(db, None, 'storage.retention.schedule', 'start', item['id'])
                retention.write(stamp, {'at': time.time()})
            def audit(candidate):
                with store.transaction() as db:
                    store.audit(db, None, 'storage.retention.automatic', 'prepare', item['id'] + ':' + candidate['change_id'] + ':' + candidate['action'])
            results = retention.apply_policy(root, before=audit, stopping=stopping)
            with store.transaction() as db:
                store.audit(db, None, 'storage.retention.schedule', 'complete', f"{item['id']}:{len(results)}")
        except (OperationError, OSError, ValueError) as exc:
            with store.transaction() as db:
                store.audit(db, None, 'storage.retention.schedule', 'deferred', str(exc)[:500])
