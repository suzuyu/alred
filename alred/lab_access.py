"""Keep an offline Lab Project from being mistaken for a running instance."""
from pathlib import Path
import hashlib
from .project import Project, require_operational


def _route(route, record, binding, project_id, *, probe):
    from .lab_runtime_bindings import invalid
    from .lab_runtime_connections import FIELDS
    from .ssh_bastion import Session
    expected = binding['record']['ssh_connection']
    if isinstance(route, Session):
        if route.purpose != 'bastion' or route.project != project_id:
            invalid('機器操作には固定 Project の bastion 用途 Session を指定してください。')
        if not isinstance(record, dict) or any(record.get(k) != expected[k] for k in FIELDS):
            invalid('実際の踏み台 Session と稼働 binding の固定参照が一致しません。')
        if route.description() != {k: v for k, v in record.items() if k not in {'source_path', 'source_sha256'}}:
            invalid('踏み台 Session と確認済み descriptor が一致しません。')
        return route.route_id
    if probe:
        invalid('外部稼働先の照合には実際の踏み台 Session と今回の認証が必要です。')
    if isinstance(route, dict):
        current = route.get('record')
        if not isinstance(current, dict) or any(current.get(k) != expected[k] for k in FIELDS):
            invalid('固定した機器経路と稼働 binding が一致しません。')
        return current['route_id']
    # A validated Web selection has not loaded its credential yet. The actual
    # session is checked outside the DB before accepting execution.
    if getattr(route, 'route_id', None) != expected['route_id']:
        invalid('稼働 binding の SSH 踏み台経路を明示選択してください。直接接続へ切り替えません。')
    return route.route_id


def require_project_device_access(project, *, hosts=None, ssh_port=22, route=None,
                                  route_record=None, expected_id=None, probe=True):
    with project.locked(readonly=True) as db:
        metadata = project.meta(db)
    require_operational(metadata)
    if metadata.get('backend') != 'containerlab': return None
    from .lab_runtime_bindings import checked, verify, invalid
    if not isinstance(hosts,(list,tuple)) or not hosts:
        invalid('Containerlab の機器操作には照合済み稼働 binding と対象機器の接続先が必要です。台帳生成だけでは操作できません。')
    if type(ssh_port) is not int or ssh_port != 22:
        invalid('Lab binding は NX-OS の SSH port 22 に対応しています。別 port は使用できません。')
    binding,current=checked(project,expected_id=expected_id)
    record=binding['record']; names=set()
    if record['schema_version'] == 1:
        if route is not None or route_record is not None:
            invalid('direct の稼働 binding に別の SSH 経路は使用できません。')
        route_id = 'direct'
    else:
        route_id = _route(route, route_record, binding, current['project']['id'], probe=probe)
    for host in hosts:
        options=host.get('_ssh_options') or {}
        if (host.get('hostname') in names or host.get('device_type')!='nxos'
                or host.get('hostname') not in record['device_endpoints']
                or record['device_endpoints'].get(host.get('hostname'))!=host.get('ip')
                or options.get('port',22)!=22 or options.get('sock') is not None or options.get('ssh_config_file')):
            invalid('対象 hostname・NX-OS platform・管理 IP・SSH 接続方式が公開した稼働先と一致しません。')
        names.add(host['hostname'])
        if record['schema_version'] == 2 and probe:
            route.authorize(host['ip'], ssh_port)
    if probe:
        if record['schema_version'] == 1:
            verify(project,expected_id=binding['id'])
        else:
            from .ssh_connection_purposes import session_for_purpose
            with session_for_purpose(route, route_record, 'server') as (server, descriptor):
                verify(project, expected_id=binding['id'], session=server, session_record=descriptor, check=route.check)
    return dict(id=binding['id'],project_id=current['project']['id'],project_root=str(project.root),
                inventory_revision=current['current'],runtime_identity_sha256=record['runtime_identity_sha256'],
                route_id=route_id,ssh_port=22,lock_root=str(Path(record['request']['store']).parent/'runtime-locks'))


def reservation_context(project, hosts):
    """A reservation fixes resources; it does not choose or authenticate a route."""
    with project.locked(readonly=True) as db:
        meta = project.meta(db)
        require_operational(meta)
        if meta.get('backend') != 'containerlab': return None
    from .lab_runtime_bindings import checked
    binding, _ = checked(project)
    record = binding['record']
    route = dict(record=record['ssh_connection']) if record['schema_version'] == 2 else None
    return require_project_device_access(project, hosts=hosts, route=route, expected_id=binding['id'], probe=False)


def runtime_config(context, hosts):
    """Use the same stable device resources in CLI, Web and reservations."""
    from .runtime_config import RuntimeConfig
    devices={r['hostname']:dict(resource_id=context['project_id']+'-'+(r['hostname'] if len(r['hostname'])<=160 else hashlib.sha256(r['hostname'].encode()).hexdigest()),
                               addresses=(r['ip'],)) for r in hosts}
    return RuntimeConfig(None,context['id'],Path(context['lock_root']),devices)


def require_working_directory_access(cwd=None, **options):
    """CLI standalone usage stays unchanged; recognize explicit Project workspaces."""
    location = Path.cwd() if cwd is None else Path(cwd).resolve()
    for root in (location, *location.parents):
        if (root / '.alred/project.sqlite3').exists():
            return require_project_device_access(Project(root),**options)
    return None
