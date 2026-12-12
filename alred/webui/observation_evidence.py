"""Bounded reads of authorized immutable Web collection Configs."""
import json
from datetime import datetime, timezone
from pathlib import Path

from .artifact_views import resolve, verified
from .config import WebUIError

MAX_FILE = 16 * 1024**2
MAX_READ = 128 * 1024**2


def saved_configs(jobs, token, project, rows, diagnostics=None):
    known = {r['hostname']: r for r in rows}
    diagnostics = diagnostics if diagnostics is not None else {}
    def note(host, code, cause, action):
        diagnostics[host] = [dict(code=code, cause=cause, action=action)]
    for host in known:
        note(host, 'CONFIG_NOT_FOUND', '参照可能な成功した Web 機器収集（検索は最新 200 job）に Config が見つかりません。',
             '「収集・正常性確認」→「機器から収集」でこの機器を収集し、完了後に候補を再取得してください。CLI 単独収集・import は現在未連携です。')
    configs, provenance, seen = {}, {}, set()
    remaining = MAX_READ
    now = datetime.now(timezone.utc)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        ids = [r[0] for r in db.execute(
            "SELECT id FROM jobs WHERE project=? AND state='succeeded' AND (actor=? OR ?) ORDER BY rowid DESC LIMIT 200",
            (project, actor['user_id'], bool(actor['system_admin'])))]

    def read(ident, folder, entry):
        nonlocal remaining
        relative = Path(entry['path'])
        if relative.is_absolute() or '..' in relative.parts or not 0 <= entry['size'] <= min(MAX_FILE, remaining):
            raise ValueError('Config evidence exceeds bounds')
        remaining -= entry['size']
        with verified(jobs, token, ident, folder / relative, entry) as stream:
            return stream.read(entry['size'] + 1)

    for ident in ids:
        if remaining <= 0 or set(known) <= seen:
            break
        # Authorize before reading payload or exposing any source metadata.
        matching = set()
        try:
            with jobs.store.transaction() as db:
                _, row = jobs.access(db, token, ident)
                payload = json.loads(row['payload'])
            if payload.get('input_source') != 'device' or payload.get('kind') not in {'health-snapshot', 'managed-health'}:
                continue
            candidates = {r['hostname'] for r in payload['rows'] if r['hostname'] in known and r['hostname'] not in seen}
            seen.update(candidates)
            matching = {r['hostname'] for r in payload['rows'] if r['hostname'] in candidates
                        and all(r.get(k) == known[r['hostname']].get(k) for k in ('ip', 'device_type'))}
            for host in candidates - matching:
                note(host, 'CONFIG_IDENTITY_MISMATCH', '保存時の IP・機種が現在の公開台帳と一致しません。', '公開台帳を確認し、現在の機器を WebUI で再収集してください。')
            for host in matching:
                note(host, 'CONFIG_SNAPSHOT_MISSING', '最新の成功 job に参照可能な snapshot がありません。', '収集結果の成果物を確認し、必要に応じて再収集してください。')
            if not matching:
                continue
            _, _, manifest, _, _ = resolve(jobs, token, ident)
            folder = jobs.folder(ident, payload)
            phase = 'after' if payload.get('purpose') == 'after' else 'before'
            entries = manifest['files']
            for entry in entries:
                if not entry['path'].endswith(f'/health/{phase}/snapshot.json'):
                    continue
                snapshot = json.loads(read(ident, folder, entry))
                for host in matching & snapshot['hosts'].keys():
                    source = snapshot['hosts'][host].get('sources', {}).get('running_config', {})
                    if source.get('status') != 'success' or source.get('parse_status') != 'parsed':
                        note(host, 'CONFIG_COLLECTION_OR_PARSE_FAILED', 'running-config の収集または解析が成功していません。', '該当収集結果の raw・収集ログで show running-config の失敗や解析結果を確認してください。')
                        continue
                    stamp = datetime.fromisoformat(source['collected_at'].replace('Z', '+00:00'))
                    if stamp.tzinfo is None or (now - stamp).total_seconds() < 0:
                        note(host, 'CONFIG_TIMESTAMP_INVALID', 'Config の取得日時が未来、または timezone がありません。', '収集サーバーの日時を確認し、再収集してください。経過時間による除外はありません。')
                        continue
                    name = Path(source['file']).name
                    raw = next((e for e in entries if e['sha256'] == source['sha256']
                                and Path(e['path']).name == name and name == f'{host}_run.txt'), None)
                    if raw is None:
                        note(host, 'CONFIG_ARTIFACT_MISSING', 'snapshot と一致する running-config の成果物がありません。', '該当 job の成果物を確認し、欠落している場合は再収集してください。')
                        continue
                    if raw['size'] > min(MAX_FILE, remaining):
                        note(host, 'CONFIG_READ_LIMIT', 'Config の読み取り上限（単一 16 MiB、合計 128 MiB）を超えています。', '対象 Fabric を絞るか、対向機器を手動選択してください。')
                        continue
                    configs[host] = read(ident, folder, raw).decode('utf-8')
                    provenance[host] = dict(job_id=ident, sha256=raw['sha256'], collected_at=source['collected_at'], path=str(folder / raw['path']), artifact_id=raw['id'])
                    diagnostics.pop(host, None)
        except (WebUIError, OSError, ValueError, KeyError, TypeError):
            for host in matching - configs.keys():
                note(host, 'CONFIG_READ_OR_VERIFY_FAILED', '保存済み成果物の読み取り・形式・整合性・アクセス検証に失敗しました。', '該当収集結果を開いて成果物を確認してください。破損・欠落時は再収集し、アクセス不可なら権限を確認してください。')
            continue
    return configs, provenance
