"""Resource grouping of the canonical VNI CSV; never parse or reevaluate Config."""
import io
import csv
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from ..collection_catalog import CatalogError
from ..report_tables import csv_rows
from ..report_export import safe_cell
from .artifact_views import resolve, verified, authorize, compact_row, invalid, PAGE_ROWS
from .audit_usage import require_capacity
from .offline_analysis import health_views
from .jobs import missing


PROJECTION_CHECK_BYTES = 16 * 1024**2

def canonical_views(manifest, payload):
    if payload.get('fabric_groups'):
        from .multi_fabric import views
        return [v.get('health_views') for v in views(manifest, payload['purpose'])]
    return [health_views(manifest, payload.get('purpose', 'inspection'))]


def _projection(reader, token, ident, artifact, *, page=0, query='', host='', status='', resource=None, canonical=False):
    payload, _, manifest, entry, path = resolve(reader, token, ident, artifact)
    allowed = {v['vni']['csv']['id'] for v in canonical_views(manifest, payload) if v and v['vni'].get('csv')}
    if artifact not in allowed:
        missing()
    require_capacity(reader.store, additional_bytes=entry['size'] * 3 + 16 * 1024**2)
    with tempfile.TemporaryDirectory(prefix='alred-vni-resources-') as folder:
        database = Path(folder)/'resources.sqlite3'
        require_capacity(reader.store,path=Path(folder),additional_bytes=entry['size']*3+16*1024**2)
        with closing(sqlite3.connect(database)) as db:
            os.chmod(database,0o600)
            db.executescript('''CREATE TABLE resources(id INTEGER PRIMARY KEY, key TEXT UNIQUE, type TEXT, vni INTEGER, vrf TEXT, status TEXT, matched INTEGER);
CREATE TABLE devices(resource INTEGER, host TEXT, PRIMARY KEY(resource,host));
CREATE TABLE rows(id INTEGER PRIMARY KEY, resource INTEGER, cells TEXT, clipped INTEGER, host TEXT);
CREATE INDEX resource_rows ON rows(resource,id);''')
            with verified(reader, token, ident, path, entry) as stream:
                text=io.TextIOWrapper(stream,encoding='utf-8-sig',newline='')
                try:
                    rows=csv_rows(text);columns=next(rows,[])
                    required=['resource_type','l2vni','l3vni','vrf','device','status']
                    if len(columns)>256 or not all(name in columns for name in required) or len(set(columns))!=len(columns):
                        invalid('Canonical VNI CSV の列を確認してください。')
                    index={name:columns.index(name) for name in required}
                    tick=time.monotonic();pending_bytes=0;query=query.casefold()
                    for ordinal,row in enumerate(rows):
                        if len(row)!=len(columns): invalid('VNI CSV の列数が一致しません。')
                        typ=row[index['resource_type']]
                        number=row[index['l2vni' if typ=='L2VNI' else 'l3vni']]
                        current_status=row[index['status']]
                        if (typ not in {'L2VNI','L3VNI'} or len(number)>8 or not number.isascii() or not number.isdecimal() or not 1<=int(number)<=16777215
                                or current_status not in {'CONSISTENT','DEVICE_VARIANT','CONFLICT','UNKNOWN'}):
                            invalid('VNI CSV の resource type・VNI・Status を確認してください。')
                        vrf=row[index['vrf']];device=row[index['device']]
                        key=json.dumps([typ,int(number),vrf],ensure_ascii=True)
                        safe=[safe_cell(cell) for cell in row]
                        matched=bool((not query or any(query in cell.casefold() for cell in safe))
                                     and (not host or safe[index['device']]==host)
                                     and (not status or current_status==status))
                        cells,clipped=compact_row(safe)
                        row_json=json.dumps(cells)
                        pending_bytes+=len(key)+len(row_json)+len(device.encode('utf-8'))
                        if pending_bytes>=PROJECTION_CHECK_BYTES or time.monotonic()-tick>=1:
                            authorize(reader,token,ident)
                            require_capacity(reader.store,additional_bytes=entry['size']*3+16*1024**2)
                            require_capacity(reader.store,path=Path(folder),additional_bytes=entry['size']*3+16*1024**2)
                            tick=time.monotonic();pending_bytes=0
                        old=db.execute('SELECT id,status FROM resources WHERE key=?',(key,)).fetchone()
                        if old:
                            resource_id,previous_status=old
                            if previous_status!=current_status: invalid('同じ VNI resource の Status が一致しません。原本を確認してください。')
                            if matched: db.execute('UPDATE resources SET matched=1 WHERE id=?',(resource_id,))
                        else:
                            resource_id=db.execute('INSERT INTO resources(key,type,vni,vrf,status,matched) VALUES(?,?,?,?,?,?)',
                                (key,typ,int(number),compact_row([safe[index['vrf']]])[0][0],current_status,int(matched))).lastrowid
                        db.execute('INSERT OR IGNORE INTO devices VALUES(?,?)',(resource_id,device))
                        db.execute('INSERT INTO rows VALUES(?,?,?,?,?)',(ordinal,resource_id,row_json,int(clipped),device))
                finally:
                    text.detach()
                total=db.execute('SELECT count(*) FROM resources').fetchone()[0]
                summary=dict(db.execute('SELECT status,count(*) FROM resources GROUP BY status').fetchall())
                def item(value):
                    rid,typ,vni,vrf,current_status=value
                    count=db.execute('SELECT count(*) FROM devices WHERE resource=?',(rid,)).fetchone()[0]
                    return dict(index=rid-1,resource_type=typ,vni=vni,vrf=vrf,status=current_status,device_count=count)
                if resource is None:
                    matched=db.execute('SELECT count(*) FROM resources WHERE matched=1').fetchone()[0]
                    selected=db.execute('SELECT id,type,vni,vrf,status FROM resources WHERE matched=1 ORDER BY id LIMIT ? OFFSET ?',
                                        (PAGE_ROWS,page*PAGE_ROWS)).fetchall()
                    result=dict(resources=[item(v) for v in selected],summary=summary,total=total,matched=matched,
                                page=page,page_size=PAGE_ROWS,has_next=(page+1)*PAGE_ROWS<matched)
                else:
                    value=db.execute('SELECT id,type,vni,vrf,status FROM resources WHERE id=?',(resource+1,)).fetchone()
                    if value is None: missing()
                    count=db.execute('SELECT count(*) FROM rows WHERE resource=?',(resource+1,)).fetchone()[0]
                    selected=db.execute('SELECT cells,clipped,host FROM rows WHERE resource=? ORDER BY id LIMIT ? OFFSET ?',
                                        (resource+1,PAGE_ROWS,page*PAGE_ROWS)).fetchall()
                    headers,clipped=compact_row(columns)
                    result=dict(resource=item(value),table=dict(columns=headers,rows=[json.loads(v[0]) for v in selected],
                                total=count,matched=count,page=page,page_size=PAGE_ROWS,has_next=(page+1)*PAGE_ROWS<count,
                                cells_truncated=clipped or any(v[1] for v in selected),paged=True))
                    if canonical:
                        from .vni_canonical import detail
                        view=next(v for v in canonical_views(manifest,payload) if v and (v.get('vni',{}).get('csv') or {}).get('id')==artifact)
                        raw_key=json.loads(db.execute('SELECT key FROM resources WHERE id=?',(resource+1,)).fetchone()[0])
                        hosts={v[0] for v in db.execute('SELECT host FROM devices WHERE resource=?',(resource+1,)).fetchall()}
                        page_hosts=list(dict.fromkeys(v[2] for v in selected))
                        result['canonical']=detail(reader,token,ident,manifest,entry,view,raw_key,value[4],hosts,page_hosts)
            return dict(**entry,**result)


def projection(reader, token, ident, artifact, **options):
    try:
        return _projection(reader, token, ident, artifact, **options)
    except (UnicodeError,csv.Error,CatalogError):
        invalid('VNI CSV を読み取れません。原本と resource の列を確認してください。')
