"""Native HTTP attachments with bounded memory and renewed authorization."""
import json
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import time
from urllib.parse import quote

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from .config import WebUIError
from .large_files import FileSource, CHUNK, MAX_MANIFEST, opened, digest_file, fail
from .download_policy import read as policy_read
from .storage_error import timed_stage


def resolve(jobs, token, ident, artifact_id=None):
    from .temporary_analysis import require_data
    from .offline_analysis import checked_bytes, export_allowed, KINDS
    with jobs.store.transaction() as db:
        actor, row = jobs.access(db, token, ident)
        require_data(jobs.store, row)
        from .jobs import has_published_result
        if not has_published_result(row):
            raise WebUIError('WEBUI_JOB_RESULT', '公開済みの成果物がありません。', 409)
        payload, result = json.loads(row['payload']), json.loads(row['result'])
        if result.get('purge'):
            raise WebUIError('WEBUI_JOB_RESULT_EXPIRED', '成果物は整理済みです。', 410)
        if payload.get('kind') in KINDS:
            export_allowed(jobs, db, actor, payload)
        root = jobs.folder(ident, payload)
        projected = ident in getattr(jobs, 'visible', {})
        if artifact_id is None:
            if projected:
                raise WebUIError('WEBUI_JOB_NOT_FOUND', '成果物がありません。', 404)
            from .restored_paths import require_archive
            require_archive(payload)
            if result.get('zip_maintenance', {}).get('status') == 'pending':
                raise WebUIError('WEBUI_ARCHIVE_UNAVAILABLE', 'ZIP の整理・再生成が保留中です。管理画面で状態を確認してください。', 409)
            if result.get('archive_state') in {'failed', 'removed'}:
                raise WebUIError('WEBUI_ARCHIVE_UNAVAILABLE', 'ZIP は未作成または整理済みです。管理画面で再生成できます。解析結果・個別取得は利用できます。', 409)
            path = root / ('result.zip' if payload.get('kind') else 'hosts.zip')
            source = FileSource(path, result['sha256'], result['size'])
            filename = result['filename']
        else:
            if not result.get('artifacts_sha256'):
                raise WebUIError('WEBUI_JOB_NOT_FOUND', '成果物がありません。', 404)
            manifest = json.loads(checked_bytes(root / 'artifacts.json', result['artifacts_sha256'], MAX_MANIFEST))
            if hasattr(jobs, 'project_manifest'):
                manifest = jobs.project_manifest(ident, manifest)
            item = next((f for f in manifest['files'] if f['id'] == artifact_id), None)
            if not item:
                raise WebUIError('WEBUI_JOB_NOT_FOUND', '成果物がありません。', 404)
            relative = Path(item['path'])
            if relative.is_absolute() or '..' in relative.parts:
                fail()
            from .artifact_sources import path_for
            source = FileSource(path_for(root, item), item['sha256'], item['size'])
            filename = relative.name
            if payload.get('kind')=='lab-transfer' and filename=='lab-transfer.json' and b'"external_cli"' in checked_bytes(source.path,item['sha256'],4 * 1024**2):
                raise WebUIError('WEBUI_JOB_RESULT','旧転送記録は履歴の概要から確認してください。',409)
    policy = policy_read(jobs.store.state)
    maximum = policy['max_artifact_bytes' if artifact_id is not None else 'max_archive_bytes']
    if maximum and source.size > maximum:
        raise WebUIError('WEBUI_DOWNLOAD_LIMIT', 'ファイルが管理者の設定上限を超えています。', 413)
    return source, dict(filename=filename, size=source.size, source_bytes=None if projected else result.get('source_bytes'), warning_bytes=policy['warning_bytes'], size_warning=source.size >= policy['warning_bytes'])


def download(jobs, token, ident, artifact_id=None, *, info=False):
    source, metadata = resolve(jobs, token, ident, artifact_id)
    if info:
        return metadata
    @contextmanager
    def download_stream():
        with ExitStack() as stack:
            if artifact_id is None:
                from ..runtime_locks import LockRoot
                with timed_stage("archive_lock"):
                    stack.enter_context(LockRoot(jobs.lock_path).acquire(
                        ['output:job:' + ident], 'artifact-download'
                    ))
            with opened(source.path) as stream:
                yield stream
    manager = download_stream()
    try:
        stream = manager.__enter__()
        def authorize():
            current, _ = resolve(jobs, token, ident, artifact_id)
            if current != source:
                fail()
        original = os.fstat(stream.fileno())
        signature = lambda value: (value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        last = [time.monotonic()]
        def check():
            if signature(os.fstat(stream.fileno())) != signature(original):
                fail()
            if time.monotonic() - last[0] >= 1:
                authorize()
                last[0] = time.monotonic()
        with timed_stage("download_hash"):
            if os.fstat(stream.fileno()).st_size != source.size or digest_file(stream, check) != source.sha256:
                fail()
        stream.seek(0)
        authorize()
        with jobs.store.transaction("download_start") as db:
            actor, _ = jobs.access(db, token, ident)
            jobs.store.audit(db, actor['user_id'], 'job.download.start', 'success', ident)
    except BaseException:
        manager.__exit__(None, None, None)
        raise
    def body():
        try:
            total = 0
            while chunk := stream.read(CHUNK):
                check()
                total += len(chunk)
                if total > source.size:
                    fail()
                yield chunk
            check()
            if total != source.size:
                fail()
            with jobs.store.transaction("download_complete") as db:
                actor, _ = jobs.access(db, token, ident)
                jobs.store.audit(db, actor['user_id'], 'job.download.complete', 'success', ident)
        finally:
            manager.__exit__(None, None, None)
    return StreamingResponse(body(), media_type='application/octet-stream', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(metadata['filename'], safe=''),
        'Content-Length': str(source.size), 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Accept-Ranges': 'none',
    }, background=BackgroundTask(manager.__exit__, None, None, None))
