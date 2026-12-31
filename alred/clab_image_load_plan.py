"""Pure image installation planning; never transfers, loads or grants execution."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import re

from .clab_environment import DIGEST, MAX_IMAGES, TAG, repository
from .clab_image_archive import matches_id
from .clab_servers import ServerError
from .lab_image_preflight import architecture
from .clab_environment import ProbeError


INSPECTION_FIELDS = {'schema_version','archive_sha256','archive_bytes','content_bytes','members','verified',
                     'trusted_source','runtime_ready','format','repository','tag','reference',
                     'image_config_digest','platform','layers'}
CAPACITY_FIELDS = ('status','additional_bytes','total_bytes','available_bytes','available_percent',
                   'inode_available_percent','hold_reserve_bytes','shortfall_bytes')


def fail(message, code='CLAB_IMAGE_LOAD_PLAN'):
    raise ServerError(message,code)


def encoded(value):
    try:
        return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    except (TypeError,ValueError,RecursionError) as exc:
        raise ServerError('計画入力は有限の JSON 値にしてください。','CLAB_IMAGE_LOAD_PLAN') from exc


def stamp(value):
    if not isinstance(value,str): fail('新規 probe の完了日時を確認してください。')
    try: result = datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError: fail('新規 probe の完了日時を確認してください。')
    if result.tzinfo is None: fail('probe の日時には timezone が必要です。')
    return result


def inspect_metadata(value):
    if (not isinstance(value,dict) or set(value) - {'manifest_digest'} != INSPECTION_FIELDS
            or ('manifest_digest' in value and (not isinstance(value['manifest_digest'], str)
                or not DIGEST.fullmatch(value['manifest_digest'])))
            or type(value.get('schema_version')) is not int or value['schema_version']!=1
            or value.get('verified') is not True or value.get('runtime_ready') is not False
            or type(value.get('trusted_source')) is not bool or value.get('format')!='docker-save-v1'
            or any(type(value.get(key)) is not int or not 0 < value[key] <= 1024**4 for key in ('archive_bytes','content_bytes','members'))
            or not 1<=value['members']<=4096 or type(value.get('layers')) is not int or not 0<=value['layers']<=1024
            or not isinstance(value.get('archive_sha256'),str) or not re.fullmatch('[a-f0-9]{64}',value['archive_sha256'])
            or not isinstance(value.get('image_config_digest'),str) or not DIGEST.fullmatch(value['image_config_digest'])
            or not isinstance(value.get('repository'),str) or not isinstance(value.get('tag'),str) or not TAG.fullmatch(value['tag'])
            or value.get('reference')!=value['repository']+':'+value['tag']):
        fail('単一 TAG の検査済み archive metadata を指定してください。')
    try: repo = repository(value['repository'])
    except ProbeError as exc: raise ServerError(str(exc),'CLAB_IMAGE_LOAD_PLAN') from exc
    platform = value.get('platform')
    if not isinstance(platform,str) or not re.fullmatch('linux/[a-z0-9_]{1,32}(/[A-Za-z0-9_.-]{1,32})?',platform):
        fail('archive の Linux platform を確認してください。')
    return repo


def validate_snapshot(snapshot, now, maximum_age_seconds):
    if (not isinstance(snapshot,dict) or snapshot.get('state')!='CONFIRMED'
            or snapshot.get('image_inventory_complete') is not True or snapshot.get('os')!='linux'
            or not isinstance(snapshot.get('daemon_id'),str) or not 1<=len(snapshot['daemon_id'])<=512
            or any(ord(c)<33 for c in snapshot['daemon_id'])
            or not isinstance(snapshot.get('server_id'),str) or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,63}',snapshot['server_id'])
            or type(snapshot.get('revision')) is not int or snapshot['revision']<1
            or not isinstance(snapshot.get('endpoint'),str) or not re.fullmatch(r'unix:///[A-Za-z0-9_./-]+',snapshot['endpoint'])
            or '..' in snapshot['endpoint'].removeprefix('unix://').split('/')
            or not isinstance(snapshot.get('images'),list) or len(snapshot['images'])>MAX_IMAGES
            or not isinstance(now,datetime) or now.tzinfo is None
            or type(maximum_age_seconds) not in (int,float) or not 0<maximum_age_seconds<=3600):
        fail('完全な新規 probe と登録 server／revision／Unix socket を指定してください。')
    age = (now-stamp(snapshot.get('completed_at'))).total_seconds()
    if not 0<=age<=maximum_age_seconds: fail('probe が期限切れまたは未来日時です。実行サーバーを再確認してください。','CLAB_IMAGE_LOAD_STALE')
    try: return architecture(snapshot.get('architecture'))
    except ProbeError as exc: raise ServerError(str(exc),'CLAB_IMAGE_LOAD_PLAN') from exc


def inventory(snapshot):
    refs = {}
    for item in snapshot['images']:
        if (not isinstance(item,dict) or set(item)!= {'repository','tag','image_id','repo_digests'}
                or not isinstance(item.get('tag'),str) or not TAG.fullmatch(item['tag'])
                or not isinstance(item.get('image_id'),str) or not DIGEST.fullmatch(item['image_id'])
                or not isinstance(item.get('repo_digests'),list) or len(item['repo_digests'])>MAX_IMAGES
                or any(not isinstance(v,str) or not DIGEST.fullmatch(v) for v in item['repo_digests'])):
            fail('probe の Image 一覧に不完全な ID／未対応形式があります。')
        try: repo = repository(item.get('repository'))
        except ProbeError as exc: raise ServerError(str(exc),'CLAB_IMAGE_LOAD_PLAN') from exc
        key = repo+':'+item['tag']
        if key in refs: fail('probe の正規化した TAG が重複しています。再確認してください。')
        refs[key] = item['image_id']
    return refs


def capacity_record(value, additional):
    if (not isinstance(value,dict) or any(k not in value for k in CAPACITY_FIELDS)
            or type(value['additional_bytes']) is not int or value['additional_bytes']!=additional
            or value['status'] not in {'ok','warning','unknown','hold','critical','read_only'}):
        fail('容量結果が今回の追加容量と一致しません。','CLAB_IMAGE_LOAD_CAPACITY')
    for key in ('available_percent','inode_available_percent'):
        value_percent = value[key]
        if value_percent is not None and (type(value_percent) not in (int,float) or not math.isfinite(value_percent) or not 0<=value_percent<=100):
            fail('容量結果の割合を確認できません。','CLAB_IMAGE_LOAD_CAPACITY')
    # A successful label never replaces the shared reserve decision.
    if value['status'] in {'ok','warning'}:
        for key in ('total_bytes','available_bytes','hold_reserve_bytes','shortfall_bytes'):
            if type(value[key]) is not int or value[key]<0:
                fail('容量結果の byte 数を確認できません。','CLAB_IMAGE_LOAD_CAPACITY')
        if (value['total_bytes']<=0 or value['available_bytes']>value['total_bytes']
                or value['available_bytes']-additional<=value['hold_reserve_bytes'] or value['shortfall_bytes']!=0):
            fail('保護空き容量を確保できない結果です。','CLAB_IMAGE_LOAD_CAPACITY')
    return {key:deepcopy(value[key]) for key in CAPACITY_FIELDS}


def plan(inspection, snapshot, *, capacity, revalidate, check=lambda:None,
         filesystem_relation='unknown', content_multiplier=2, maximum_age_seconds=300,
         now=lambda:datetime.now(timezone.utc)):
    """Caller verifies immutable archive, permissions and actual storage identity.

    capacity(role, additional_bytes) uses the common capacity policy on the
    corresponding filesystem. Unknown filesystem identity is conservative.
    A READY plan is not an authorization; load needs its own journal and lease.
    """
    if (not callable(revalidate) or not callable(capacity)
            or filesystem_relation not in {'same','different','unknown'}
            or type(content_multiplier) is not int or not 1<=content_multiplier<=10):
        fail('再認可・容量確認・filesystem 関係・見積り倍率を確認してください。')
    original_inspection, original_snapshot = deepcopy(inspection),deepcopy(snapshot)
    check(); revalidate(); check()
    repo = inspect_metadata(inspection)
    arch = validate_snapshot(snapshot,now(),maximum_age_seconds)
    refs = inventory(snapshot)
    canonical_reference = repo+':'+inspection['tag']
    existing = refs.get(canonical_reference)
    state = 'ALREADY_PRESENT' if matches_id(inspection, existing) else 'BLOCKED_TAG_COLLISION' if existing else 'READY'
    blockers = []
    if state=='BLOCKED_TAG_COLLISION': blockers.append('同一 TAG が異なる Image ID を参照しています。別 TAG の archive を作成してください。上書きしません。')
    try: compatible = architecture(inspection['platform'].split('/')[1])==arch
    except ProbeError: compatible = False
    if not compatible:
        state='BLOCKED_PLATFORM';blockers.append('archive とサーバーの architecture が一致しません。対応する platform の archive を選択してください。')
    estimates = None
    if state=='READY':
        staging = inspection['archive_bytes']; docker = inspection['content_bytes']*content_multiplier
        requests = {role: (staging+docker if filesystem_relation!='different' else v) for role,v in [('staging',staging),('docker',docker)]}
        capacities = {}
        for role,additional in requests.items():
            check(); revalidate(); check()
            capacities[role] = capacity_record(capacity(role,additional),additional)
            check()
        estimates = dict(staging_bytes=staging,docker_bytes=docker,content_multiplier=content_multiplier,
                         filesystem_relation=filesystem_relation,upper_bound_guaranteed=False,capacity=capacities)
        if any(v['status'] not in {'ok','warning'} for v in capacities.values()):
            state='BLOCKED_CAPACITY';blockers.append('追加容量と保護空き容量を確保できません。保存先・inode・容量 policy を確認してください。')
    check();revalidate();check()
    validate_snapshot(snapshot,now(),maximum_age_seconds)
    if inspection!=original_inspection or snapshot!=original_snapshot:
        fail('確認中に archive metadata または probe が変更されています。再確認してください。','CLAB_IMAGE_LOAD_CHANGED')
    value = dict(schema_version=1,phase='IMAGE_LOAD_PLAN',state=state,runtime_ready=False,execution_authorized=False,
                 load_required=state=='READY',blockers=blockers,
                 server=dict(id=snapshot['server_id'],revision=snapshot['revision'],daemon_id=snapshot['daemon_id'],
                             docker_endpoint=snapshot['endpoint'],probe_completed_at=snapshot['completed_at'],
                             probe_sha256=hashlib.sha256(encoded(snapshot)).hexdigest()),
                 artifact=dict(archive_sha256=inspection['archive_sha256'],archive_bytes=inspection['archive_bytes'],
                               reference=inspection['reference'],canonical_reference=canonical_reference,
                               image_id=inspection['image_config_digest'],platform=inspection['platform']),
                 existing_image_id=existing,estimate=estimates)
    if 'manifest_digest' in inspection:
        value['artifact']['manifest_digest'] = inspection['manifest_digest']
    value['confirmation'] = hashlib.sha256(encoded(value)).hexdigest()
    return value
