"""Freeze only missing Package commands from an authorized, older catalog source."""
from copy import deepcopy
from pathlib import Path
import yaml

from .collection_catalog import encoded, sha, timestamp
from .evidence_catalog import prepare as catalog_prepare, load_plan, validate, materialize
from .log_command_index import load as load_index


def fail(message):
    from .collection_catalog import CatalogError
    raise CatalogError('TOPOLOGY_CATALOG_INPUT',message)


def ensure_current(service):
    from .project import ProjectError
    try:
        with service.project.locked(readonly=True) as db:
            metadata=service.project.meta(db)
            state=db.execute('SELECT current,pending FROM state WHERE id=1').fetchone()
            if not state or state['pending'] or state['current']!=service.state['current'] or metadata!=service.state['project']:
                fail('補完元 Project の公開台帳が変更されています。入力を再確認してください。')
    except ProjectError as exc:
        fail('補完元 Project を確認できません。'+str(exc))


def prepare(service,collection,rows,source_snapshot=None):
    ensure_current(service)
    cutoff=timestamp(collection['metadata']['completed_at'])
    plan=load_plan(service,source_snapshot) if source_snapshot else catalog_prepare(service,rows=rows,at_or_before=cutoff)
    if plan['rows']!=rows or plan['snapshot']['at_or_before']!=cutoff:
        fail('Package 補完の対象・基準時刻と固定 snapshot が一致しません。')
    plan=deepcopy(plan)
    by_device={service.device(r['hostname']):r['hostname'] for r in rows}
    for entry in plan['snapshot']['entries']:
        host=by_device[entry['device_id']]
        commands=collection['spec']['hosts'].get(host,{}).get('commands',{})
        present={cid for cid,c in commands.items() if c.get('status')=='success'}
        unnecessary=entry['kind']=='config' and 'running_config' in present
        if entry['record_id'] and entry['kind']=='log':
            record=service.catalog.load(entry['record_id'])
            index=load_index(service.catalog,record)
            if index is None: fail('補完ログの command 境界がありません。再登録してください。')
            needed={c['id'] for c in index['commands'] if c['status']=='success' and c['id']!='running_config'}-present
            unnecessary=not needed
        if unnecessary: entry.update(record_id=None,collected_at=None)
    plan['snapshot']['id']=sha(encoded({k:v for k,v in plan['snapshot'].items() if k!='id'}))
    plan['id']=sha(encoded({k:v for k,v in plan.items() if k!='id'}))
    validate(service,plan)
    ensure_current(service)
    return plan


def source_bytes(service,plan):
    return sum(service.catalog.load(e['record_id'])['object']['size'] for e in plan['snapshot']['entries'] if e['record_id'])


def merge(service,plan,collection,folder,check=lambda:None):
    ensure_current(service)
    validate(service,plan)
    result=deepcopy(collection)
    rows={r['hostname']:r for r in plan['rows']}
    result['spec']['hosts']={h:v for h,v in result['spec']['hosts'].items() if h in rows}
    provenance=[]
    if any(e['record_id'] for e in plan['snapshot']['entries']):
        root=Path(folder)/'supplement'
        manifest,_=materialize(service,plan,root,check=check)
        additional=yaml.safe_load(manifest.read_text())
        for host,value in additional['spec']['hosts'].items():
            base=result['spec']['hosts'].setdefault(host,dict(commands={},address=value['address'],platform=value['platform'],status='failed'))
            for cid,command in value['commands'].items():
                if base['commands'].get(cid,{}).get('status')=='success': continue
                record=next(e for e in plan['snapshot']['entries'] if e['device_id']==service.device(host) and e['kind']==('config' if cid=='running_config' else 'log'))
                adopted=dict(command,file='supplement/'+command['file'])
                base['commands'][cid]=adopted
                provenance.append(dict(hostname=host,command=cid,origin='supplement',record_id=record['record_id'],
                                       collected_at=command['collected_at'],sha256=command['sha256'],path=adopted['file'],size=(Path(folder)/adopted['file']).stat().st_size))
    for host,row in rows.items():
        value=result['spec']['hosts'].setdefault(host,dict(commands={},address=row['ip'],platform=row['device_type'],status='failed'))
        value['status']='success' if any(c.get('status')=='success' for c in value['commands'].values()) else 'failed'
    if provenance:
        result['metadata']['started_at']=min([result['metadata']['started_at'],*[e['collected_at'] for e in provenance]])
    from .schema import validate_document
    validate_document(result,kind='CollectionManifest')
    check()
    ensure_current(service)
    return result,provenance
