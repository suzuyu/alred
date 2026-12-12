"""Recoverable cleanup of derived ZIPs; immutable evidence is never deleted."""
import hashlib
from contextlib import contextmanager
import json

from .store import iso
from .config import WebUIError
from .large_files import FileSource, MAX_MANIFEST, create_archive, opened
from .artifact_sources import path_for
from .download_policy import read as download_policy
from ..runtime_locks import fingerprint, LockRoot


def fail(message):
    raise WebUIError('WEBUI_JOB_RETENTION', message, 409)


def inspect(jobs, row, verify=False):
    payload, result = json.loads(row['payload']), json.loads(row['result'] or '{}')
    if row['state'] != 'succeeded' or payload.get('temporary') or payload.get('kind') not in {'health-snapshot', 'managed-health', 'route-diff', 'saved-logging', 'overlay-diagnostics', 'evidence-create', 'support-create'}:
        fail('公開済み Project の収集・解析 ZIP のみ整理できます。')
    folder = jobs.folder(row['id'], payload)
    with opened(folder / 'artifacts.json') as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST or hashlib.sha256(raw).hexdigest() != result['artifacts_sha256']:
        fail('原本 Manifest を確認できません。ZIP を保持します。')
    manifest = json.loads(raw)
    if verify:
        for item in manifest['files']:
            FileSource(path_for(folder, item), item['sha256'], item['size']).verify()
    zip_path = folder / 'result.zip'
    size = 0
    if zip_path.exists():
        with opened(zip_path) as stream:
            import os
            size = os.fstat(stream.fileno()).st_size
        pending_regeneration = result.get('zip_maintenance', {}).get('status') == 'pending' and result.get('zip_maintenance', {}).get('action') == 'regenerate'
        if not pending_regeneration and (result.get('archive_state') == 'ready' or result.get('sha256')):
            if verify:
                FileSource(zip_path, result['sha256'], result['size']).verify()
        elif not result.get('zip_maintenance'):
            fail('未確認の ZIP が存在します。')
    return payload, result, folder, raw, manifest, size


def candidate(jobs, row, root, verify=False):
    from .job_retention import unlocked
    unlocked(root, row['id'])
    payload, result, folder, raw, manifest, size = inspect(jobs, row, verify)
    return dict(job_id=row['id'], project_id=row['project'], status='pending' if result.get('zip_maintenance', {}).get('status') == 'pending' else 'available' if size else 'zip_absent',
                maintenance_action=result.get('zip_maintenance', {}).get('action'),
                bytes=size, source_bytes=sum(f['size'] for f in manifest['files']),
                kind='collection-zip', completed_at=iso(row['updated']),
                confirmation=fingerprint(dict(job=row['id'], revision=row['revision'], result=result, zip_bytes=size)),
                reason='取得用 ZIP のみ整理します。原本・比較元は保持します。')


def prepare(jobs, db, row, confirmation, actor, reason, action='purge'):
    root = LockRoot(jobs.lock_path)
    with root.guard():
        value = candidate(jobs, row, root, verify=True)
        if value['confirmation'] != confirmation:
            fail('整理候補が変更されています。再確認してください。')
        result = json.loads(row['result'])
        result['zip_maintenance'] = dict(status='pending', action=action, actor=actor)
        jobs.store.audit(db, actor, 'job.zip.' + action + '.prepare', 'success', json.dumps(dict(job=row['id'], reason=reason)))
        db.execute('UPDATE jobs SET result=?,revision=revision+1 WHERE id=?', (json.dumps(result), row['id']))
    return dict(job_id=row['id'], status='pending')


@contextmanager
def cache_lease(root, ident):
    lease = root.acquire(['output:job:' + ident], 'zip-maintenance')
    try:
        yield
    finally:
        # No device writes: committed intent and atomic ZIP are sufficient to retry.
        # Process death still leaves the ordinary diagnostic lock for explicit recovery.
        lease.release()


def finish(jobs, ident):
    root = LockRoot(jobs.lock_path)
    with cache_lease(root, ident):
        with jobs.store.transaction() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            payload, result, folder, raw, manifest, size = inspect(jobs, row, verify=True)
            intent = result.get('zip_maintenance', {})
            if intent.get('status') != 'pending':
                fail('確定した ZIP 整理予定がありません。')
            jobs.store.audit(db, intent['actor'], 'job.zip.' + intent['action'] + '.start', 'success', ident)
        if intent['action'] == 'purge':
            (folder / 'result.zip').unlink(missing_ok=True)
            result.update(archive_state='removed', size=0)
            status = 'deleted'
        else:
            target = folder / 'result.zip'
            if target.exists():
                # A crash after atomic creation is recoverable only by verifying every ZIP member.
                import zipfile
                with zipfile.ZipFile(target) as archive:
                    expected = {f['path']: f for f in manifest['files']}
                    if set(archive.namelist()) != set(expected) | {'artifacts.json'}:
                        fail('未確定 ZIP の内容が一致しません。')
                    for name, item in expected.items():
                        from .large_files import digest_file
                        with archive.open(name) as stream:
                            if digest_file(stream) != item['sha256']:
                                fail('未確定 ZIP の hash が一致しません。')
                    if archive.read('artifacts.json') != raw:
                        fail('未確定 ZIP の Manifest が一致しません。')
                from .large_files import digest_file
                with opened(target) as stream:
                    result.update(sha256=digest_file(stream), size=target.stat().st_size, archive_state='ready')
            else:
                (folder / '.result.zip.part').unlink(missing_ok=True)
                result.update(create_archive(folder, manifest['files'], raw, lambda: None, download_policy(jobs.store.state)))
            status = 'regenerated'
        import os
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        with jobs.store.transaction() as db:
            current = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            if current['revision'] != row['revision']:
                fail('ZIP の管理状態が変更されています。再確認してください。')
            jobs.store.audit(db, intent['actor'], 'job.zip.' + intent['action'] + '.complete', 'success', ident)
            result['zip_maintenance'] = dict(intent, status=status)
            db.execute('UPDATE jobs SET result=?,revision=revision+1 WHERE id=?', (json.dumps(result), ident))
        return dict(job_id=ident, status=status)
