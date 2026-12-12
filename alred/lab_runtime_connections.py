"""Nonsecret, immutable SSH identity for a registered Lab runtime."""
from pathlib import Path
import re

from .collection_catalog import encoded, sha
from .project import fail
from .ssh_bastion import Session, BastionError, allowed, load, read_regular, relative
from .ssh_connection_purposes import session_for_purpose

FIELDS = {'schema_version', 'route_id', 'route_revision', 'profile_id', 'profile_revision',
          'definition_sha256', 'known_hosts_sha256', 'project', 'source_path', 'source_sha256'}


def invalid(message):
    fail(message, 'PROJECT_LAB_RUNTIME_UNCONFIRMED')


def validate_reference(value, project_id):
    if (not isinstance(value, dict) or set(value) != FIELDS
            or type(value.get('schema_version')) is not int or value['schema_version'] != 1
            or value.get('project') != project_id
            or any(type(value.get(k)) is not int or value[k] < 1 for k in ('route_revision', 'profile_revision'))
            or any(not isinstance(value.get(k), str) or not re.fullmatch('[a-f0-9]{64}', value[k])
                   for k in ('definition_sha256', 'source_sha256', 'known_hosts_sha256'))
            or any(not isinstance(value.get(k), str) or not value[k] for k in ('route_id', 'profile_id', 'source_path'))):
        invalid('稼働 binding の SSH 固定参照・Project identity の形式が不正です。')
    return value


def checked_reference(value, server, project_id, authorization_id):
    """Local validation only. No credential, Session construction or socket."""
    validate_reference(value, project_id)
    path = Path(value['source_path'])
    if str(path.absolute()) != value['source_path']:
        invalid('稼働 binding の SSH 定義 path は絶対 path を指定してください。')
    try:
        document, raw_hash = load(path)
        route = document['ssh_routes'][value['route_id']]
        profile = document['ssh_profiles'][value['profile_id']]
        trust_hash = sha(read_regular(path.parent / relative(profile['host_key_ref'])))
        expected = dict(schema_version=1, route_id=value['route_id'], route_revision=route['revision'],
                        profile_id=route['hops'][0], profile_revision=profile['revision'],
                        definition_sha256=sha(encoded(document)), known_hosts_sha256=trust_hash,
                        project=project_id, source_path=str(path), source_sha256=raw_hash)
        if (expected != value or server['transport'] != 'ssh' or server['ssh_profile'] != value['profile_id']
                or not route.get('enabled', True) or not {'server', 'bastion'} <= set(profile['purposes'])
                or not allowed(project_id, route['allowed_projects']) or not allowed(project_id, profile['allowed_projects'])):
            invalid('登録・SSH 経路・用途・定義・ホスト鍵が稼働 binding と一致しません。')
        from .clab_servers import authorize
        authorize(server, authorization_id, ssh_profiles={value['profile_id']: profile}, ssh_project_id=project_id)
    except (BastionError, KeyError) as exc:
        invalid('稼働 binding の SSH 定義・ホスト鍵を確認できません。固定参照と権限を確認してください。')
    return document


def from_session(session, record, server, current, authorization_id, *, check=lambda: None):
    """Require an actual server session and authorize every management endpoint."""
    project_id = current['project']['id']
    if (not isinstance(session, Session) or session.purpose != 'server' or session.project != project_id):
        invalid('登録実行サーバーの server 用途 Session が必要です。')
    try:
        with session_for_purpose(session, record, 'bastion', check=check) as (device_route, descriptor):
            reference = {k: descriptor[k] for k in FIELDS}
            checked_reference(reference, server, project_id, authorization_id)
            for row in current['rows']:
                device_route.authorize(row['ip'], 22)
    except BastionError as exc:
        # The normal executor will authenticate devices later; this only checks
        # the fixed route and never infers direct management reachability.
        invalid(str(exc))
    return reference
