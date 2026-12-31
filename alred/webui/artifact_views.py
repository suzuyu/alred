"""Authorized, paged views of immutable Health artifacts; never change source data."""
from contextlib import contextmanager, closing
from collections import Counter
import codecs
import csv
import io
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
import time

import ijson
from ..report_tables import checks, csv_rows
from ..collection_catalog import CatalogError

from .config import WebUIError
from .large_files import MAX_MANIFEST, opened, digest_file, fail

PAGE_ROWS = 100
TEXT_BYTES = 256 * 1024
CELL_CHARS = 4096
ROW_CHARS = 8192
CSV_RECORD_CHARS = 16 * 1024**2
csv.field_size_limit(CSV_RECORD_CHARS)


def invalid(message):
    raise WebUIError('WEBUI_ARTIFACT_VIEW', message, 422)


def _access_scope(jobs):
    # Session-backed readers can update activity. Only opt in for read-only ACLs.
    return getattr(jobs, "artifact_access", jobs.store.transaction)()


def resolve(jobs, token, ident, artifact_id=None):
    from .temporary_analysis import require_data
    from .jobs import has_published_result
    from .offline_analysis import KINDS
    with _access_scope(jobs) as db:
        actor, row = jobs.access(db, token, ident)
        from .reference_access import CURRENT
        current = CURRENT.get()
        if current is not None and current.store is jobs.store:
            row = current.remember(row)
        require_data(jobs.store, row)
        if not has_published_result(row):
            raise WebUIError('WEBUI_JOB_RESULT', '公開済みの解析結果がありません。', 409)
        payload, result = json.loads(row['payload']), json.loads(row['result'])
        if payload.get('kind') not in KINDS or result.get('purge'):
            raise WebUIError('WEBUI_JOB_RESULT', '表示可能な成果物がありません。', 409)
        folder = jobs.folder(ident, payload)
    # Allocate for the actual manifest size, not the 64 MiB permitted maximum.
    # File I/O does not hold SQLite's writer transaction.
    with opened(folder / 'artifacts.json') as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_MANIFEST:
            fail()
        raw = stream.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != result['artifacts_sha256']:
            fail()
        from .large_files import strict_json
        try:
            manifest = strict_json(raw)
        except (ValueError, RecursionError):
            fail()
    # The parent batch index is verified internally but never offered by ID.
    project_manifest = getattr(jobs, 'project_manifest', None)
    original = manifest
    if project_manifest:
        manifest = project_manifest(ident, manifest)
    entries = original['files'] if artifact_id is None else manifest['files']
    entry = next((f for f in entries if (f['id'] == artifact_id if artifact_id is not None else f['path'] == manifest['result_path'])), None)
    if not entry:
        raise WebUIError('WEBUI_JOB_NOT_FOUND', '対象の成果物がありません。', 404)
    relative = Path(entry['path'])
    if relative.is_absolute() or '..' in relative.parts:
        fail()
    from .artifact_sources import path_for
    if artifact_id is not None and payload.get("kind")=="lab-transfer" and entry["path"]=="lab-transfer.json":
        from .offline_analysis import checked_bytes
        if b'"external_cli"' in checked_bytes(path_for(folder,entry),entry['sha256'],4*1024**2):
            invalid('旧転送記録は履歴の概要から確認してください。')
    return payload, result, manifest, entry, path_for(folder, entry)



def authorize(jobs, token, ident):
    from .jobs import has_published_result
    from .temporary_analysis import require_data
    with _access_scope(jobs) as db:
        _, row = jobs.access(db, token, ident)
        from .reference_access import CURRENT
        current = CURRENT.get()
        if current is not None and current.store is jobs.store:
            current.remember(row)
        require_data(jobs.store, row)
        if not has_published_result(row) or json.loads(row['result']).get('purge'):
            fail()


@contextmanager
def verified(jobs, token, ident, path, entry, *, audit_deadline=None):
    with opened(path) as stream:
        signature = lambda: (lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))(os.fstat(stream.fileno()))
        original = signature()
        last = [time.monotonic()]
        def check():
            if signature() != original:
                fail()
            if time.monotonic() - last[0] >= 1:
                authorize(jobs, token, ident)
                last[0] = time.monotonic()
        if original[2] != entry['size'] or digest_file(stream, check) != entry['sha256']:
            fail()
        stream.seek(0)
        yield stream
        if signature() != original:
            fail()
        authorize(jobs, token, ident)
    audit = jobs.store.transaction() if audit_deadline is None else jobs.mcp_audit(audit_deadline)
    with audit as db:
        actor, _ = jobs.access(db, token, ident)
        jobs.store.audit(db, actor['user_id'], 'job.artifact.read', 'success', ident)


def compact_row(cells):
    remaining, result, clipped = ROW_CHARS, [], False
    for value in cells:
        value = str(value if value is not None else '')
        count = min(CELL_CHARS, remaining)
        short = value[:count]
        remaining -= len(short)
        clipped |= len(value) > count
        result.append(short + ('…（表示省略）' if len(value) > count else ''))
    return result, clipped


def select_rows(rows, columns, page, query, checklist_filters=None, positions=None):
    total, matched, result, clipped = 0, 0, [], False
    indices = []
    needle = query.casefold()
    hosts, profiles, statuses = set(), {}, Counter()
    for row in rows:
        total += 1
        if len(row) != len(columns):
            invalid('CSV の列数が一致しません。元ファイルを確認してください。')
        if checklist_filters is not None:
            host, profile, _, status = row[:4]
            hosts.add(host)
            profiles.setdefault(profile, Counter())[status] += 1
            statuses[status] += 1
            if positions is not None and total - 1 not in positions:
                continue
            if any(wanted and wanted != actual for wanted, actual in zip(checklist_filters, (host, profile, status))):
                continue
        if needle and not any(needle in str(cell).casefold() for cell in row):
            continue
        if page * PAGE_ROWS <= matched < (page + 1) * PAGE_ROWS:
            values, truncated = compact_row(row)
            result.append(values)
            indices.append(total - 1)
            clipped |= truncated
        matched += 1
    columns, header_clipped = compact_row(columns)
    clipped |= header_clipped
    reply = dict(columns=columns, rows=result, total=total, matched=matched, page=page, page_size=PAGE_ROWS, has_next=(page + 1) * PAGE_ROWS < matched, cells_truncated=clipped, paged=True)
    if checklist_filters is not None:
        reply['row_indices'] = indices
        reply['summary'] = dict(counts=dict(statuses), hosts=len(hosts), profiles=[dict(profile=p, counts=dict(c), total=sum(c.values())) for p, c in profiles.items()])
        reply['filters'] = dict(host=sorted(hosts), profile=list(profiles), status=list(statuses))
    return reply



def column_table(rows, columns, page, query, column, value, sort_column, descending):
    """Filter/sort all records before pagination; private disk spool bounds RAM."""
    for index in (column, sort_column):
        if index is not None and not 0 <= index < len(columns):
            invalid('列番号が表の範囲外です。表を再読込してください。')
    def natural(text):
        return [(1, len(v.lstrip("0")), v.lstrip("0")) if v.isdecimal() else (0, v.casefold())
                for v in re.split(r'(\d+)', text)]
    with tempfile.TemporaryDirectory(prefix='alred-table-') as folder:
        from .audit_usage import require_capacity
        require_capacity(None, path=Path(folder), additional_bytes=16 * 1024**2)
        with closing(sqlite3.connect(str(Path(folder) / 'rows.sqlite'))) as db:
            db.execute('PRAGMA temp_store=FILE')
            db.execute('PRAGMA journal_mode=OFF')
            db.create_collation('natural_order', lambda a, b: (natural(a) > natural(b)) - (natural(a) < natural(b)))
            db.execute('CREATE TABLE rows (ordinal INTEGER, sort_key TEXT, cells TEXT, clipped INTEGER)')
            total = matched = 0
            for row in rows:
                total += 1
                if len(row) != len(columns):
                    invalid('CSV の列数が一致しません。元ファイルを確認してください。')
                if query.casefold() not in ' '.join(row).casefold():
                    continue
                if column is not None and value.casefold() not in row[column].casefold():
                    continue
                if total % 1000 == 0 or sum(map(len, row)) > 1024**2:
                    require_capacity(None, path=Path(folder), additional_bytes=max(16 * 1024**2, 12 * sum(map(len, row))))
                cells, clipped = compact_row(row)
                db.execute('INSERT INTO rows VALUES (?,?,?,?)',
                           (total, row[sort_column] if sort_column is not None else '', json.dumps(cells), clipped))
                matched += 1
            if sort_column is None:
                select_rows = 'SELECT cells, clipped FROM rows ORDER BY ordinal LIMIT ? OFFSET ?'
            elif descending:
                select_rows = ('SELECT cells, clipped FROM rows '
                               'ORDER BY sort_key COLLATE natural_order DESC, ordinal LIMIT ? OFFSET ?')
            else:
                select_rows = ('SELECT cells, clipped FROM rows '
                               'ORDER BY sort_key COLLATE natural_order ASC, ordinal LIMIT ? OFFSET ?')
            require_capacity(None, path=Path(folder), additional_bytes=2 * (Path(folder) / 'rows.sqlite').stat().st_size + 16 * 1024**2)
            selected = db.execute(select_rows, (PAGE_ROWS, page * PAGE_ROWS)).fetchall()
    headers, clipped = compact_row(columns)
    return dict(columns=headers, rows=[json.loads(r[0]) for r in selected], total=total,
                matched=matched, page=page, page_size=PAGE_ROWS,
                has_next=(page + 1) * PAGE_ROWS < matched,
                cells_truncated=clipped or any(r[1] for r in selected), paged=True)


def table_view(jobs, token, ident, artifact_id, page=0, query='', host='', profile='', status='', *, transform=None, column=None, value='', sort_column=None, descending=False, cable_group=None):
    _, _, manifest, entry, path = resolve(jobs, token, ident, artifact_id)
    try:
        with verified(jobs, token, ident, path, entry) as stream:
            if cable_group is not None:
                if cable_group not in {'confirmed', 'candidates'} or entry['path'] != 'report/physical-cables.json':
                    invalid('工事計画の編集元と接続分類を確認してください。')
                from ..cable_plan import COLUMNS
                columns = [*COLUMNS, 'FromHostname', 'ToHostname', 'FromSFP', 'ToSFP']
                def cable_rows():
                    for row in ijson.items(stream, cable_group + '.item'):
                        if not isinstance(row, dict) or any(not isinstance(row.get(k, ''), str) for k in columns):
                            invalid('工事計画の編集元を読み取れません。')
                        yield [row.get(k, '') for k in columns]
                table = select_rows(cable_rows(), columns, page, query)
            elif path.suffix.lower() == '.csv':
                text = io.TextIOWrapper(stream, encoding='utf-8-sig', newline='')
                try:
                    rows = csv_rows(text)
                    columns = next(rows, [])
                    if not columns or len(columns) > 256:
                        invalid('CSV の列数を確認してください。表示上限は 256 列です。')
                    if transform:
                        columns = [transform(v) for v in columns]
                        rows = ([transform(v) for v in row] for row in rows)
                    table = column_table(rows, columns, page, query, column, value, sort_column, descending) if column is not None or sort_column is not None else select_rows(rows, columns, page, query)
                finally:
                    text.detach()
            elif entry['path'] in [manifest['result_path'], *[r.get('result_path') for r in manifest.get('fabric_results', [])]] and path.name == 'health-result.json':
                positions = None
                if status.startswith('op.'):
                    from .exception_application import filter_positions
                    positions = filter_positions(jobs, token, ident, entry, status[3:])
                    status = ''
                rows = checks(stream, include_evidence=True)
                if transform:
                    rows = ([transform(v) for v in row] for row in rows)
                table = select_rows(rows, ['ホスト', 'Profile', 'チェック', '結果', '詳細', '根拠'], page, query, (host, profile, status), positions)
            else:
                invalid('表表示は正常性確認の結果 JSON と CSV に対応しています。')
    except (UnicodeError, csv.Error, ijson.JSONError, CatalogError) as exc:
        raise WebUIError('WEBUI_ARTIFACT_VIEW', '表を読み取れません。JSON／CSV の形式を確認してください。CSV の 1 レコードは 16 Mi 文字までです。原本は個別に取得できます。', 422) from exc
    return dict(**entry, table=table)


def text_view(jobs, token, ident, artifact_id, offset=0):
    _, _, _, entry, path = resolve(jobs, token, ident, artifact_id)
    if path.suffix.lower() == '.html':
        invalid('HTML はダウンロードして確認してください。')
    if offset > entry['size']:
        invalid('表示位置がファイルの末尾を超えています。')
    with verified(jobs, token, ident, path, entry) as stream:
        stream.seek(offset)
        chunk = stream.read(TEXT_BYTES)
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        text = decoder.decode(chunk, final=offset + len(chunk) == entry['size'])
        end = offset + len(chunk) - len(decoder.getstate()[0])
    return dict(**entry, text=text, offset=offset, end_offset=end, next_offset=end if end < entry['size'] else None, encoding_replaced='\ufffd' in text)


def summary(jobs, token, ident):
    from .offline_analysis import health_views
    payload, result, manifest, entry, path = resolve(jobs, token, ident)
    if payload['kind'] not in {'health-snapshot', 'managed-health'}:
        from .offline_analysis import artifacts
        return artifacts(jobs, token, ident)
    with verified(jobs, token, ident, path, entry):
        pass
    if payload.get('fabric_groups'):
        from .multi_fabric import views
        return dict(kind='health-snapshot', purpose=payload['purpose'], before=payload.get('before_ref'), observation=payload.get('observation'), data={}, files=manifest['files'], cli=manifest['cli'], cli_message=manifest.get('cli_unavailable_reason'), archive_available=payload.get('restoration', {}).get('archive_available'), contains_secrets=True,
                    health_views=None, fabric_results=views(manifest, payload['purpose']), archive_state=result.get('archive_state'), archive_error=result.get('archive_error'), source_bytes=result.get('source_bytes'), archive_bytes=result.get('size'))
    data = dict(result=result['assessment'], counts=result['counts'])
    if result.get('maintenance') is not None:
        data['maintenance'] = result['maintenance']
    return dict(kind='health-snapshot', input_source=payload.get('input_source', 'upload'), purpose=payload.get('purpose', 'inspection'), before=payload.get('before_ref'), observation=payload.get('observation'),
                managed_health=result.get('managed_health'), data=data, files=manifest['files'], cli=manifest['cli'], cli_message=manifest.get('cli_unavailable_reason'), archive_available=payload.get('restoration', {}).get('archive_available'), contains_secrets=True,
                archive_state=result.get('archive_state', 'ready'), archive_error=result.get('archive_error'), source_bytes=result.get('source_bytes'), archive_bytes=result.get('size'),
                health_views=health_views(manifest, payload.get('purpose', 'inspection')), paged=True)
