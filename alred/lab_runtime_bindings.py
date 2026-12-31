"""Explicit immutable local/SSH runtime bindings, independent of CLI/Web execution.

This service does not enable a device executor. Each executor must pin and call
verify before its existing connection guard may accept a Lab Project.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import time
from types import SimpleNamespace

from .project import encoded, fail
from .webui.config import read_private, private_directory, WebUIError

REQUEST_FIELDS = {'store', 'server_id', 'server_revision', 'workspace_id', 'lab_id',
                  'generation_id', 'instance_id', 'transfer_id'}
RECORD_FIELDS = {'schema_version', 'kind', 'project_id', 'inventory_revision', 'lab',
                 'request', 'route_id', 'device_endpoints', 'observation', 'runtime_identity_sha256'}
MAX_RECORD = 16 * 1024**2


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def invalid(message):
    fail(message, 'PROJECT_LAB_RUNTIME_UNCONFIRMED')


def state(project):
    value = project.inspect()
    if (value['project'].get('backend') != 'containerlab' or not value['current']
            or value['pending'] or value['drift'] or not value.get('lab') or not value['rows']):
        invalid('整合した公開済み Lab 台帳を指定してください。未公開・公開途中・手編集の台帳は稼働先へ結び付けられません。')
    return value


def request(value, project, current):
    if (not isinstance(value, dict) or set(value) != REQUEST_FIELDS
            or type(value['server_revision']) is not int or value['server_revision'] < 1
            or any(not isinstance(value[k], str) or not value[k] for k in REQUEST_FIELDS - {'server_revision'})
            or value['lab_id'] != current['lab']['lab_id']
            or value['generation_id'] != current['lab']['generation_id']):
        invalid('稼働 binding の要求と公開済み Lab の生成世代が一致しません。')
    store = Path(value['store']).absolute()
    if str(store) != value['store'] or store.resolve() != store:
        invalid('登録 store は symlink のない絶対 path を指定してください。')
    return SimpleNamespace(**value, directory=str(project.root), inspect_runtime=True, _binding_check=True,
                           prepare_execution=True, reconcile_completed=False,
                           inspect_incomplete=False, unlock_incomplete=False)


def observe(project, value, current, observer, check, *, session=None, session_record=None):
    args = request(value, project, current)
    from .lab_transfer_service import registration, transfer
    server, authorization_id = registration(value['store'], value['server_id'], project, current['project']['id'], session=session)
    if server['revision'] != value['server_revision']:
        invalid('稼働 binding の登録サーバー revision が変更されています。')
    if server['transport'] == 'ssh':
        from .lab_runtime_connections import from_session
        from_session(session, session_record, server, current, authorization_id, check=check)
        result = (observer or transfer)(args, session=session, check=check)
    else:
        if session_record is not None:
            invalid('local 稼働 binding に SSH 固定参照は指定できません。')
        result = (observer or transfer)(args, check=check)
    from .lab_runtime_probe import encoded as runtime_encoded
    identity = dict(context=result.get('context'), daemon_id=result.get('daemon_id'), runtime_name=result.get('runtime_name'),
                    nodes=[{k: v for k, v in n.items() if k not in {'state', 'health', 'connection_verified'}}
                           for n in sorted(result.get('nodes', []), key=lambda n: n['hostname'])])
    observed_hash = hashlib.sha256(runtime_encoded(identity)).hexdigest()
    context = result.get('context', {})
    if (result.get('phase') != 'RUNTIME_OBSERVED' or result.get('schema_version') != 1
            or result.get('state') != 'RUNNING_MATCHED_UNBOUND' or result.get('missing_nodes')
            or result.get('identity_sha256') != observed_hash
            or context.get('project_id') != current['project']['id']
            or any(context.get(k) != value[k] for k in REQUEST_FIELDS - {'store'})
            or context.get('docker_endpoint') != server['docker_endpoint']):
        invalid('稼働 node・登録先・完了転送の固定 identity を確認できません。再照会してください。')
    by_name = {n['hostname']: n for n in result['nodes']}
    from .lab_project_diff import read_generation
    from .lab_composition_platforms import verify_network
    from .project import load_text
    fixed=read_generation(project,args.lab_id,args.generation_id)
    if "composition.json" in fixed["source"]["files"]:
        root=project.path(f"labs/{args.lab_id}/generations/{args.generation_id}")
        layout=load_text((root/"generated/topology.clab.yaml").read_text())["topology"]
        verify_network(root,fixed,layout)
        expected={h for h,n in layout["nodes"].items() if n["kind"] in ("cisco_n9kv","linux","arista_ceos")}
        if result.get("managed") and result.get("kind_network"):
            from .lab_kind_runtime import members
            guests=members(layout["nodes"])
            if any(by_name.get(h,{}).get("kind")!="ext-container" or by_name[h].get("state")!="running" for h in guests):
                invalid("kind メンバーの稼働を確認してください。")
            expected.update(guests)
        if set(by_name)!=expected or len(by_name)!=len(result["nodes"]):
            invalid("稼働 node と生成世代の予定集合が異なります。")
        for host in fixed["hosts"]:
            wanted=layout["nodes"][host]
            seen=by_name[host]
            reference=wanted.get("image") or layout["kinds"][wanted["kind"]]["image"]
            if (seen.get("kind")!=wanted["kind"] or seen.get("image")!=reference or seen.get("state")!="running"
                    or seen.get("health")=="unhealthy" or seen.get("management_ip")!=wanted["mgmt-ipv4"]
                    or seen.get("management_ip_matches") is not True):
                invalid("模擬機器を含む固定世代の機種・Image・稼働状態・管理 IP が一致しません。")
    for row in current['rows']:
        node = by_name.get(row['hostname'])
        if (row['device_type'] != 'nxos' or not node or node.get('kind') != 'cisco_n9kv'
                or node.get('management_ip') != row['ip'] or node.get('management_ip_matches') is not True
                or node.get('state') != 'running' or node.get('health') == 'unhealthy'):
            invalid('公開台帳の NX-OS hostname・固定管理 IP と稼働 node が一致しません。停止・不健康・不明の機器は有効化できません。')
    return result


def prepare(project, value, *, observer=None, check=lambda: None, session=None, session_record=None):
    """Generate a reviewable binding from a fresh trusted observation, never JSON upload."""
    current = state(project)
    observation = observe(project, value, current, observer, check, session=session, session_record=session_record)
    checked = state(project)
    if checked != current:
        invalid('稼働照会中に Project が変わりました。再計画してください。')
    record = dict(schema_version=1, kind='LabRuntimeBinding', project_id=current['project']['id'],
                  inventory_revision=current['current'], lab=current['lab'], request=deepcopy(value), route_id='direct',
                  device_endpoints={r['hostname']: r['ip'] for r in current['rows']}, observation=observation,
                  runtime_identity_sha256=observation['identity_sha256'])
    if session is not None:
        from .lab_transfer_service import registration
        from .lab_runtime_connections import from_session
        server, authorization_id = registration(value['store'], value['server_id'], project, current['project']['id'], session=session)
        record.update(schema_version=2, route_id=session.route_id,
                      ssh_connection=from_session(session, session_record, server, current, authorization_id, check=check))
    registration_binding(project, record)
    prior = active(project)
    if prior and ({k: v for k, v in prior['record'].items() if k != 'observation'}
                  == {k: v for k, v in record.items() if k != 'observation'}):
        record = prior['record']
    raw = encoded(record).encode()
    if len(raw) > MAX_RECORD:
        invalid('稼働 binding の記録上限 16 MiB を超えています。')
    return dict(id=digest(record), record=record, active=False, connection_verified=False)


def _record(value, ident):
    if not isinstance(value, dict) or type(value.get('schema_version')) is not int:
        invalid('稼働 binding の不変記録・hash・schema が一致しません。')
    version = value['schema_version']
    fields = RECORD_FIELDS | ({'ssh_connection'} if version == 2 else set())
    if (version not in {1, 2} or set(value) != fields or value.get('kind') != 'LabRuntimeBinding'
            or version == 1 and value.get('route_id') != 'direct'
            or not isinstance(ident, str) or not re.fullmatch('[a-f0-9]{64}', ident)
            or digest(value) != ident):
        invalid('稼働 binding の不変記録・hash・schema が一致しません。')
    if version == 2:
        from .lab_runtime_connections import validate_reference
        reference = validate_reference(value['ssh_connection'], value['project_id'])
        if value['route_id'] != reference['route_id']:
            invalid('稼働 binding の機器経路と SSH 固定参照が一致しません。')
    return value


def active(project):
    path = project.path('.alred/lab-runtime/current.json')
    if not path.exists() and not path.is_symlink():
        return None
    try:
        pointer = json.loads(read_private(path, maximum=1024, single_link=True))
        if (not isinstance(pointer, dict) or set(pointer) != {'schema_version', 'id'}
                or type(pointer['schema_version']) is not int or pointer['schema_version'] != 1
                or not isinstance(pointer['id'], str) or not re.fullmatch('[a-f0-9]{64}', pointer['id'])):
            invalid('稼働 binding pointer の形式が不正です。')
        record = json.loads(read_private(project.path('.alred/lab-runtime/bindings/'+pointer['id']+'.json'), maximum=MAX_RECORD, single_link=True))
    except (OSError, ValueError, WebUIError) as exc:
        # A known ProjectError remains actionable; storage errors get the same closed guard.
        from .project import ProjectError
        if isinstance(exc, ProjectError):
            raise
        invalid('稼働 binding を読み取れません。管理者が固定記録と保存権限を確認してください。')
    return dict(id=pointer['id'], record=_record(record, pointer['id']))


def registration_binding(project, record):
    """Revalidate the private registry and fixed trust without network access."""
    from .lab_transfer_service import registration_metadata
    from .clab_servers import ServerError
    import sqlite3
    try:
        server,authorization_id=registration_metadata(record['request']['store'],record['request']['server_id'],project,record['project_id'])
        if record['schema_version'] == 2:
            from .lab_runtime_connections import checked_reference
            checked_reference(record['ssh_connection'], server, record['project_id'], authorization_id)
        elif server['transport'] != 'local':
            invalid('direct の稼働 binding に SSH サーバーは使用できません。')
    except (ServerError,OSError,sqlite3.Error) as exc:
        from .project import ProjectError
        raise ProjectError('PROJECT_LAB_RUNTIME_UNCONFIRMED','稼働 binding の実行サーバー登録を確認できません。store・権限・有効状態を確認してください。') from exc
    if server['revision']!=record['request']['server_revision']:
        invalid('稼働 binding の登録サーバーが変更・停止されています。再確認してください。')
    return server, authorization_id


def checked(project, *, expected_id=None):
    """Read immutable identity and current publication; no external command."""
    binding = active(project)
    if not binding or expected_id is not None and binding['id'] != expected_id:
        invalid('照合済みの稼働 binding がないか変更されています。Lab の稼働先を明示確認してください。')
    current = state(project); record = binding['record']
    if (record['project_id'] != current['project']['id'] or record['inventory_revision'] != current['current']
            or record['lab'] != current['lab']
            or record['device_endpoints'] != {r['hostname']: r['ip'] for r in current['rows']}):
        invalid('稼働 binding と現在の公開台帳・生成世代が一致しません。既存稼働先へ自動適用しません。')
    request(record['request'], project, current)
    registration_binding(project, record)
    return binding,current


def verify(project, *, expected_id=None, observer=None, check=lambda: None, session=None, session_record=None):
    binding,current=checked(project,expected_id=expected_id)
    record=binding['record']
    observation = observe(project, record['request'], current, observer, check, session=session, session_record=session_record)
    if record['schema_version'] == 2:
        from .lab_transfer_service import registration
        from .lab_runtime_connections import from_session
        server, authorization_id = registration(record['request']['store'], record['request']['server_id'], project, current['project']['id'], session=session)
        if from_session(session, session_record, server, current, authorization_id, check=check) != record['ssh_connection']:
            invalid('実際の SSH session と固定稼働経路が一致しません。')
    if observation['identity_sha256'] != record['runtime_identity_sha256']:
        invalid('Docker daemon・Container・Image・network identity が変更されています。同じ IP でも再作成された機器を自動採用しません。')
    registration_binding(project, record)
    if active(project) != binding or state(project) != current:
        invalid('稼働確認中に binding または公開台帳が変更されています。')
    return dict(binding, observation=observation, active=True, connection_verified=False)


def publish(project, draft, *, acknowledge=False, actor='cli', observer=None, check=lambda: None, session=None, session_record=None):
    """Explicit first activation only; no replace, deploy or implicit adoption."""
    if acknowledge is not True or not isinstance(draft, dict) or set(draft) != {'id','record','active','connection_verified'}:
        invalid('実行先・世代・node 対応を確認し、稼働 binding 公開を明示承認してください。')
    if not isinstance(actor, str) or not 1 <= len(actor) <= 256 or any(ord(c) < 32 for c in actor):
        invalid('稼働 binding の実施者を指定してください。')
    record = _record(draft['record'], draft['id'])
    if draft['active'] is not False or draft['connection_verified'] is not False:
        invalid('未公開の稼働 binding 計画を指定してください。')
    current = state(project)
    if (current['project']['id'] != record['project_id'] or current['current'] != record['inventory_revision']
            or current['lab'] != record['lab'] or record['device_endpoints'] != {r['hostname']:r['ip'] for r in current['rows']}):
        invalid('確認後に公開台帳・生成世代が変わりました。再計画してください。')
    observed = observe(project, record['request'], current, observer, check, session=session, session_record=session_record)
    if record['schema_version'] == 2:
        from .lab_transfer_service import registration
        from .lab_runtime_connections import from_session
        server, authorization_id = registration(record['request']['store'], record['request']['server_id'], project, current['project']['id'], session=session)
        if from_session(session, session_record, server, current, authorization_id, check=check) != record['ssh_connection']:
            invalid('公開する稼働経路と実際の SSH session が一致しません。')
    if observed['identity_sha256'] != record['runtime_identity_sha256']:
        invalid('確認後に稼働 identity が変わりました。再計画してください。')
    with project.locked() as db:
        from .project_readback import readback
        with readback(project, db):
            check()
        meta = project.meta(db)
        row = db.execute('SELECT current,pending FROM state WHERE id=1').fetchone()
        if meta['id'] != record['project_id'] or row['current'] != record['inventory_revision'] or row['pending']:
            invalid('公開直前に Project が変更されています。')
        registration_binding(project, record)
        prior = active(project)
        if prior and prior['id'] != draft['id']:
            invalid('異なる稼働 binding の置換は未対応です。実行中の旧機器への自動切替を防止しています。')
        if not prior:
            project.capacity(MAX_RECORD + 65536)
            private_directory(project.path('.alred/lab-runtime/bindings'))
            path = '.alred/lab-runtime/bindings/'+draft['id']+'.json'
            target = project.path(path)
            if target.exists() or target.is_symlink():
                existing = json.loads(read_private(target, maximum=MAX_RECORD, single_link=True))
                if existing != record:
                    invalid('途中の不変 binding 記録が変更されています。')
            else:
                project.write(path, encoded(record))
            db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'lab.runtime.bind.intent', draft['id']))
            db.commit()
            with readback(project, db):
                check()
            registration_binding(project, record)
            project.write('.alred/lab-runtime/current.json', encoded(dict(schema_version=1,id=draft['id'])))
    return dict(id=draft['id'], active=True, runtime_ready=False, connection_verified=False, reused=bool(prior))
