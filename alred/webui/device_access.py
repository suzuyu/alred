"""Session/Project access ceiling, separate from IAM authorization."""
import json
from .config import WebUIError
from .iam import ancestors, roles_for
from .role_policy import permits, reference_only
from .store import token_hash


def family(db, actor):
    row = db.execute('SELECT value FROM metadata WHERE key=?', ('access-family:' + actor['id'],)).fetchone()
    return row[0] if row else actor['id']


def reference(db, actor, project):
    return 'device-access:' + family(db, actor) + ':' + project


def enabled(db, key):
    if reference_only(db, key.rsplit(":", 1)[-1]):
        return False
    value = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
    if value and value[0] == 'write':
        from .direct_changes import reservation
        try:
            reservation(db, key)
        except WebUIError:
            return False
        return True
    return bool(value and value[0] == 'read')


def revision(db, key):
    row = db.execute('SELECT value FROM metadata WHERE key=?', (key + ':revision',)).fetchone()
    return int(row[0]) if row else 0


def require(db, actor, project):
    key = reference(db, actor, project)
    if not enabled(db, key):
        raise WebUIError('WEBUI_DEVICE_ACCESS', 'ヘッダーの機器アクセスを「読み取りのみ」に変更してください。', 403)
    return key


def carry(db, actor, new_token):
    new = db.execute('SELECT id FROM sessions WHERE token_hash=?', (token_hash(new_token),)).fetchone()
    if new:
        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('access-family:' + new['id'], family(db, actor)))


def get(jobs, token, project, scope=None, mode=None):
    with jobs.store.read_snapshot() if mode is None else jobs.store.transaction() as db:
        if mode is None:
            actor, failure = jobs.store._session(db, token, readonly=True)
            if failure:
                raise failure
        else:
            actor = jobs.access(db, token)
        scopes, grants = jobs.iam._graph(db, actor['user_id'])
        selected = scope or project
        visible = {s['id'] for s in jobs.store.scopes(actor['user_id'], db=db)}
        if project not in visible or selected not in visible or project not in ancestors(scopes, selected):
            raise WebUIError('WEBUI_SCOPE_NOT_FOUND', '利用可能な機器範囲がありません。', 404)
        allowed = any(project in ancestors(scopes, s) and selected in ancestors(scopes, s) and permits(db, project, roles_for(scopes, grants, s), 'collect') for s in scopes)
        if scopes[selected]['kind'] == 'dci':
            members = [r[0] for r in db.execute('SELECT member_id FROM dci_members WHERE dci_id=?', (selected,))]
            allowed = bool(members) and all(permits(db, project, roles_for(scopes, grants, s), 'collect') for s in members)
        key = reference(db, actor, project)
        if mode in {"read", "write"} and reference_only(db, project):
            raise WebUIError("PROJECT_REFERENCE_ONLY", "参照専用 Project から機器へは接続できません。", 403)
        if mode == 'write':
            from .direct_changes import reservation
            from .role_policy import permits as can
            saved = reservation(db, key)
            if saved['scope'] != selected or not can(db, project, roles_for(scopes, grants, selected), 'configure'):
                raise WebUIError('WEBUI_DEVICE_ACCESS', '選択した Fabric の変更権限と変更予約が必要です。', 403)
        if mode is not None:
            if mode == 'read' and not allowed:
                raise WebUIError('WEBUI_IAM_FORBIDDEN', '対象範囲の収集権限が必要です。', 403)
            if (db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone() or ['none'])[0] != mode:
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key + ':revision', str(revision(db, key) + 1)))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, mode))
            if mode == 'none':
                for row in db.execute("SELECT * FROM jobs WHERE project=? AND state IN ('queued','running') AND json_extract(payload,'$.access_key')=?", (project, key)).fetchall():
                    jobs.transition(db, row, 'cancelled' if row['state'] == 'queued' else 'cancel_requested', actor['user_id'], 'ヘッダーで機器アクセスを接続しないへ変更')
            jobs.store.audit(db, actor['user_id'], 'device.access.update', 'success', json.dumps(dict(project=project, mode=mode)))
        pending = db.execute("SELECT count(*) FROM jobs WHERE project=? AND state='cancel_requested' AND json_extract(payload,'$.access_key')=?", (project, key)).fetchone()[0]
        value = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        import time
        from ..runtime_reservations import Reservations
        from ..runtime_locks import LockRoot
        lease = None
        saved = db.execute('SELECT value FROM metadata WHERE key=?', ('change-reservation:' + key,)).fetchone()
        if saved:
            saved = json.loads(saved[0])
            if saved['scope'] == selected:
                item = next((r for r in Reservations(LockRoot(saved['root'])).listing() if r['id'] == saved['id']), None)
                if item:
                    lease = dict(
                        status='released' if item['released'] else 'protected' if item['protection'] == 'mutation_pending' else 'active' if item['active'] else 'finishing' if item['busy'] else 'expired',
                        expires_at=min(item['expires_at'], item['last_activity'] + 600),
                        absolute_expires_at=item['expires_at'],
                    )
                else:
                    lease = dict(status='expired', expires_at=0, absolute_expires_at=0)
        current = value[0] if value and enabled(db, key) else 'none'
        if current == 'write' and (not lease or lease['status'] not in {'active', 'protected'}):
            current = 'none'
        return dict(mode=current, can_read=allowed, can_write=permits(db, project, roles_for(scopes, grants, selected), 'configure') and scopes[selected]['kind'] == 'fabric', pending=pending, server_time=time.time(), reservation=lease)
