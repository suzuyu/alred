"""Private preparation, bounded admission and audited final publication."""
from functools import wraps
import json
import os
import secrets
import shutil
from contextlib import ExitStack

from ..collection_catalog import encoded, sha
from ..runtime_locks import LockRoot, identity, alive
from ..preview_barrier import barrier
from .config import WebUIError, private_directory, read_private, atomic_private
from .reference_access import authorized


def receipt_key(kind, ident):
    return 'preview-ready:' + kind + ':' + ident


def previewed(method):
    @wraps(method)
    def prepare(self, token, project, body):
        if getattr(self, '_preparing', False):
            return method(self, token, project, body)
        with ExitStack() as stack:
            try:
                stack.enter_context(barrier(self.store.state))
            except BlockingIOError as exc:
                raise WebUIError('WEBUI_BACKUP_MAINTENANCE', '整合バックアップ中です。完了後に再確認してください。', 503) from exc
            with authorized(self.jobs, token) as auth:
                return publication(self, method, token, project, body, auth)
    return prepare


def publication(service, method, token, project, body, auth):
    from .collection_exports import read_confirmation, failure
    public = service.root
    private_directory(public)
    claims = public / '.claims'
    private_directory(claims)
    guard = LockRoot(public / '.coordination')
    claim = secrets.token_hex(32)
    deadline = service.store.clock() + 1200
    owner = identity()
    abandoned = []
    expired_workspaces = []
    with guard.guard():
        count, owned = 0, 0
        for path in public.glob('*.json'):
            fixed = read_confirmation(path)
            if fixed['expires'] <= service.store.clock():
                path.unlink()
                path.with_suffix('.plan').unlink(missing_ok=True)
                expired_workspaces.append(path.stem)
                continue
            count += 1
            owned += fixed['actor'] == auth.actor
        for path in claims.glob('*.json'):
            value = json.loads(read_private(path, maximum=16384))
            if alive(value['owner']) is False:
                path.unlink()
                abandoned.append(public / '.building' / path.stem)
                if not (public / (path.stem + '.json')).exists():
                    expired_workspaces.append(path.stem)
                continue
            count += 1
            owned += value['actor'] == auth.actor
        if owned >= 5 or count >= 100:
            failure('取得確認の保存上限です。既存の確認を実行するか、20 分後に再確認してください。', 429)
        claim_path = claims / (claim + '.json')
        atomic_private(claim_path, encoded(dict(actor=auth.actor, owner=owner, expires=deadline)))
    staging = public / '.building' / claim
    service._preparing, service._published_root, service.root = True, public, staging
    service._preview_claim = claim
    ident = claim
    ready = False
    try:
        # A dead writer's private staging is never an accepted job's workspace.
        for folder in abandoned[:100]:
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
        # Receipts are short-lived admission evidence, not operation history.
        with service.store.transaction('preview') as db:
            rows = db.execute("SELECT key FROM metadata WHERE key LIKE ? AND "
                              "CASE WHEN json_valid(value) THEN json_extract(value,'$.expires') END <= ? LIMIT 100",
                              ('preview-ready:' + service.kind + ':%', service.store.clock())).fetchall()
            for row in rows:
                db.execute('DELETE FROM metadata WHERE key=?', (row[0],))
            unused = [ident for ident in expired_workspaces[:100] if not db.execute(
                "SELECT 1 FROM jobs WHERE json_extract(payload,'$.preview_id')=? OR payload LIKE ? LIMIT 1",
                (ident, '%' + ident + '.workspace%')).fetchone()]
        # Accepted jobs own their workspace independently of preview expiry.
        for old in unused:
            folder = public / (old + '.workspace')
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
        private_directory(staging.parent)
        private_directory(staging)
        reply = method(service, token, project, body)
        ident = reply['confirmation']
        fixed_path = staging / (ident + '.json')
        fixed = read_confirmation(fixed_path)
        fixed['expires'] = min(fixed['expires'], deadline)
        fixed['payload']['preview_id'] = ident
        atomic_private(fixed_path, encoded(fixed))
        raw = read_private(fixed_path, maximum=4 * 1024**2)
        plan = read_private(staging / (ident + '.plan'), maximum=4 * 1024**2)
        record = dict(version=1, state='authorized', actor=auth.actor, project=project,
                      scope=body.scope_id, expires=fixed['expires'], confirmation_sha256=sha(raw),
                      plan_sha256=sha(plan), claim=claim)
        auth.verify_projects()
        with service.store.transaction('preview') as db:
            auth.check(db)
            if not service.jobs.permitted(db, auth.actor, fixed['payload']):
                failure('権限が変更されています。再確認してください。', 403)
            service.store.audit(db, auth.actor, service.audit_prefix + '.preview-authorized', 'success', project)
            db.execute('INSERT INTO metadata VALUES (?,?)', (receipt_key(service.kind, ident), json.dumps(record)))
        with guard.guard():
            value = json.loads(read_private(claim_path, maximum=16384))
            if value['owner'] != owner or value['expires'] <= service.store.clock():
                failure('確認データの作成期限が切れました。再確認してください。', 410)
            os.replace(staging / (ident + '.plan'), public / (ident + '.plan'))
            os.replace(fixed_path, public / (ident + '.json'))
        auth.verify_projects()
        with service.store.transaction('preview') as db:
            auth.check(db)
            if fixed['expires'] <= service.store.clock():
                failure('確認データの期限が切れました。再確認してください。', 410)
            if not service.jobs.permitted(db, auth.actor, fixed['payload']):
                failure('権限が変更されています。再確認してください。', 403)
            record['state'] = 'ready'
            db.execute('UPDATE metadata SET value=? WHERE key=?', (json.dumps(record), receipt_key(service.kind, ident)))
            service.store.audit(db, auth.actor, service.audit_prefix + '.preview', 'success', project)
        ready = True
        if reply.get('cli'):
            reply['cli'] = reply['cli'].replace(str(staging), str(public))
        reply['expires_at'] = fixed['expires']
        return reply
    finally:
        service.root, service._preparing = public, False
        with guard.guard():
            claim_path.unlink(missing_ok=True)
        if staging.exists():
            shutil.rmtree(staging)
        if ident and not ready:
            (public / (ident + '.json')).unlink(missing_ok=True)
            (public / (ident + '.plan')).unlink(missing_ok=True)
            workspace = public / (ident + '.workspace')
            if workspace.exists() and not workspace.is_symlink():
                shutil.rmtree(workspace)


def verified_receipt(service, fixed, ident):
    from .collection_exports import failure
    with service.store.transaction("enqueue") as db:
        row = db.execute("SELECT value FROM metadata WHERE key=?", (receipt_key(service.kind, ident),)).fetchone()
    if not row:
        failure("更新前または未確定の確認情報です。入力と対象を再確認してください。", 410)
    raw_receipt = row[0]
    try:
        receipt = json.loads(raw_receipt)
        if not isinstance(receipt, dict):
            failure("取得確認の受付証跡を確認できません。再確認してください。")
        raw = read_private(service.root / (ident + '.json'), maximum=4 * 1024**2)
        plan = read_private(service.root / (ident + '.plan'), maximum=4 * 1024**2)
    except (ValueError, FileNotFoundError) as exc:
        raise WebUIError('WEBUI_COLLECTION_EXPORT', '取得確認の受付証跡・固定ファイルを確認できません。再確認してください。', 409) from exc
    if (receipt.get('state') != 'ready' or receipt.get('version') != 1
        or any(receipt.get(key) != fixed[key] for key in ('actor', 'project', 'scope', 'expires'))
        or raw != encoded(fixed) or sha(raw) != receipt.get('confirmation_sha256') or sha(plan) != receipt.get('plan_sha256')):
        failure("取得確認の固定入力が変更または未確定です。再確認してください。")
    return raw_receipt
