"""Transactional server registry shared by CLI and Web adapters.

The owner supplies an authorized SQLite transaction. This module never connects,
commits, resolves credentials, or treats an environment probe as deploy approval.
"""
from copy import deepcopy
import json
from pathlib import PurePosixPath
import re
import sqlite3


class ServerError(ValueError):
    def __init__(self, message, code='CLAB_SERVER_INVALID'):
        self.code = code
        super().__init__(message)


def _id(value):
    return isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', value) is not None


def _actor(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and not any(ord(c) < 32 for c in value)


def _path(value):
    return (isinstance(value, str) and 1 < len(value) <= 1024
            and value.startswith('/') and not value.startswith('//')
            and not any(ord(c) < 32 for c in value) and '\\' not in value
            and '..' not in value.split('/') and str(PurePosixPath(value)) == value)


CPU_RATIOS = ("1", "1.25", "1.5", "2", "2.5", "3", "4")


def cpu_policy(server):
    return server.get("cpu_policy", {"ratio": "2", "revision": 0})


def validate(value):
    fields = {'name', 'transport', 'ssh_profile', 'runtime_root', 'docker_endpoint',
              'allowed_projects', 'enabled'}
    if not isinstance(value, dict) or set(value) - {'allow_create_root', 'operator_setup', 'kind_profiles', 'cpu_policy'} != fields or type(value.get('allow_create_root',False)) is not bool:
        raise ServerError('実行サーバーの登録項目を確認してください。')
    if (not isinstance(value['name'], str) or not 1 <= len(value['name'].strip()) <= 128
            or any(ord(c) < 32 for c in value['name'])
            or value['transport'] not in ('local', 'ssh') or type(value['enabled']) is not bool
            or not _path(value['runtime_root'])):
        raise ServerError('実行サーバー名・接続方式・実行 root を確認してください。')
    endpoint = value['docker_endpoint']
    if not isinstance(endpoint, str) or not endpoint.startswith('unix://') or not _path(endpoint[7:]):
        raise ServerError('Docker は実行サーバーの絶対 Unix socket を指定してください。')
    if ((value['transport'] == 'local' and value['ssh_profile'] is not None)
            or (value['transport'] == 'ssh' and not _id(value['ssh_profile']))):
        raise ServerError('SSH 接続では共通 profile を指定し、local では未指定にしてください。')
    if 'operator_setup' in value:
        from .clab_operator import valid_policy
        if value['transport'] != 'ssh' or not valid_policy(value['operator_setup']):
            raise ServerError('SSH 専用ユーザー名と自動設定の許可項目を確認してください。')
    projects = value['allowed_projects']
    if (not isinstance(projects, list) or not projects or len(projects) > 1000
            or any(not _id(p) and p != '*' for p in projects)
            or len(set(projects)) != len(projects) or ('*' in projects and projects != ['*'])):
        raise ServerError('利用可能 Project の ID または全 Project を指定してください。')
    policy = cpu_policy(value)
    if (not isinstance(policy, dict) or set(policy) != {"revision", "ratio"}
            or type(policy["revision"]) is not int or policy["revision"] < 0
            or policy["ratio"] not in CPU_RATIOS):
        raise ServerError("CPU オーバーコミット許容倍率と設定の版を確認してください。")
    if "kind_profiles" in value:
        from .lab_kind_options import validate_profiles
        validate_profiles(value["kind_profiles"])
    return deepcopy(value)


def initialize(db):
    # No executescript: it may implicitly commit the caller's transaction.
    for statement in (
        'CREATE TABLE IF NOT EXISTS clab_servers(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, config TEXT NOT NULL)',
        'CREATE TABLE IF NOT EXISTS clab_probes(id INTEGER PRIMARY KEY AUTOINCREMENT, server_id TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL)',
        'CREATE INDEX IF NOT EXISTS clab_probes_server ON clab_probes(server_id,id)',
        'CREATE TABLE IF NOT EXISTS clab_server_events(id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, server_id TEXT NOT NULL, revision INTEGER NOT NULL, at TEXT NOT NULL)',
    ):
        db.execute(statement)


def _transaction(db):
    if not db.in_transaction:
        raise ServerError('サーバー管理には呼出元の transaction が必要です。')


def get(db, server_id, *, include_cpu=False):
    row = db.execute('SELECT revision,config FROM clab_servers WHERE id=?', (server_id,)).fetchone()
    if row is None:
        raise ServerError('登録済み実行サーバーがありません。', 'CLAB_SERVER_NOT_FOUND')
    server = dict(id=server_id, revision=row[0], **validate(json.loads(row[1])))
    # Placement, SSH identity, network reservations and probe snapshots stay stable.
    if not include_cpu:
        server.pop("cpu_policy", None)
    return server


def save(db, server_id, config, *, expected_revision, actor, at):
    _transaction(db)
    value = validate(config)
    if (not isinstance(server_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', server_id)
            or type(expected_revision) is not int or expected_revision < 0 or not _actor(actor)):
        raise ServerError('server ID・期待 revision・実施者を確認してください。')
    old = db.execute('SELECT revision FROM clab_servers WHERE id=?', (server_id,)).fetchone()
    if (old[0] if old else 0) != expected_revision:
        raise ServerError('登録が更新されています。内容を再確認してください。', 'CLAB_SERVER_CONFLICT')
    if old is None and db.execute("SELECT count(*) FROM clab_servers").fetchone()[0] >= 1000:
        raise ServerError("実行サーバーの登録上限（1000 件）です。", "CLAB_SERVER_LIMIT")
    existing = get(db, server_id, include_cpu=True) if old else {}
    current = cpu_policy(existing)
    requested = value.pop("cpu_policy", current)
    if requested["revision"] != current["revision"]:
        raise ServerError("CPU 許容倍率が変更されました。一覧を更新してください。", "CLAB_SERVER_CONFLICT")
    cpu_changed = requested["ratio"] != current["ratio"]
    stored = {k: v for k, v in existing.items() if k not in {"id", "revision", "cpu_policy"}}
    defaults = dict(kind_profiles=[], allow_create_root=False)
    same = bool(old) and {**defaults, **stored} == {**defaults, **value}
    if same:
        # Preserve the exact stored representation used by old transfer receipts.
        value = stored
    if cpu_changed or "cpu_policy" in existing:
        value["cpu_policy"] = dict(ratio=requested["ratio"], revision=current["revision"] + int(cpu_changed))
    if same and not cpu_changed:
        db.execute('INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)',
                   (actor, 'server.unchanged', server_id, expected_revision, at))
        return get(db, server_id)
    revision = expected_revision + int(not same)
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if old:
        updated = db.execute('UPDATE clab_servers SET revision=?,config=? WHERE id=? AND revision=?',
                             (revision, raw, server_id, expected_revision))
        if updated.rowcount != 1:
            raise ServerError('登録が更新されています。', 'CLAB_SERVER_CONFLICT')
    else:
        try:
            db.execute('INSERT INTO clab_servers VALUES (?,?,?)', (server_id, revision, raw))
        except sqlite3.IntegrityError as exc:
            raise ServerError('登録が更新されています。', 'CLAB_SERVER_CONFLICT') from exc
    db.execute('INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)',
               (actor, 'server.update' if old else 'server.create', server_id, revision, at))
    if cpu_changed:
        policy = value["cpu_policy"]
        db.execute('INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)',
                   (actor, f"server.cpu.{policy['revision']}.{policy['ratio']}", server_id, revision, at))
    return get(db, server_id)


def authorize(server, project_id, *, ssh_profiles=None, ssh_project_id=None):
    if not server['enabled'] or (project_id not in server['allowed_projects'] and '*' not in server['allowed_projects']):
        raise ServerError('この Project から実行サーバーを利用できません。', 'CLAB_SERVER_DENIED')
    if server['transport'] == 'ssh':
        ssh_project = project_id if ssh_project_id is None else ssh_project_id
        if not isinstance(ssh_project,str) or not ssh_project:
            raise ServerError('SSH の Project identity が不正です。', 'CLAB_SERVER_DENIED')
        profile = (ssh_profiles or {}).get(server['ssh_profile'])
        if (not profile or not profile.get('enabled') or 'server' not in profile.get('purposes', [])
                or not (ssh_project in profile.get('allowed_projects', []) or '*' in profile.get('allowed_projects', []))):
            raise ServerError('共通 SSH profile の server 用途・Project 許可を確認してください。', 'CLAB_SERVER_DENIED')
    return deepcopy(server)


def begin_probe(db, server_id, *, revision, actor, at):
    _transaction(db)
    server = get(db, server_id)
    if not server['enabled'] or server['revision'] != revision or not _actor(actor):
        raise ServerError('実行サーバーの登録が変更・無効化されています。', 'CLAB_SERVER_CONFLICT')
    ident = db.execute('INSERT INTO clab_probes(server_id,revision,state,created_at) VALUES (?,?,?,?)',
                       (server_id, revision, 'RUNNING', at)).lastrowid
    db.execute('INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)',
               (actor, 'probe.begin', server_id, revision, at))
    return ident


def finish_probe(db, probe_id, result, *, actor, at):
    """Accept only trusted common probe output, never a browser supplied snapshot."""
    _transaction(db)
    row = db.execute('SELECT server_id,revision,state FROM clab_probes WHERE id=?', (probe_id,)).fetchone()
    if not row or row[2] != 'RUNNING' or not _actor(actor):
        raise ServerError('確認結果は未完了の確認に一度だけ保存できます。', 'CLAB_SERVER_CONFLICT')
    if (not isinstance(result, dict) or result.get('server_id') != row[0]
            or result.get('revision') != row[1] or result.get('schema_version') != 1
            or result.get('state') not in ('CONFIRMED', 'INCOMPLETE') or result.get('runtime_ready') is not False):
        raise ServerError('環境確認結果の実行先・revision・形式が一致しません。')
    raw = json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False)
    if len(raw.encode()) > 8 * 1024**2:
        raise ServerError('環境確認結果が保存上限を超えています。')
    db.execute('UPDATE clab_probes SET state=?,result=? WHERE id=?', (result['state'], raw, probe_id))
    db.execute('INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)',
               (actor, 'probe.complete', row[0], row[1], at))


def view(db, server_id, *, include_cpu=False):
    server = get(db, server_id, include_cpu=include_cpu)
    def item(row):
        return None if row is None else dict(id=row[0], revision=row[1], state=row[2],
                                            result=json.loads(row[3]) if row[3] else None)
    latest = item(db.execute('SELECT id,revision,state,result FROM clab_probes WHERE server_id=? ORDER BY id DESC LIMIT 1', (server_id,)).fetchone())
    success = item(db.execute("SELECT id,revision,state,result FROM clab_probes WHERE server_id=? AND state='CONFIRMED' ORDER BY id DESC LIMIT 1", (server_id,)).fetchone())
    current = bool(server['enabled'] and latest and latest['revision'] == server['revision'] and latest['state'] == 'CONFIRMED')
    return dict(server=server, latest=latest, last_success=success, environment_confirmed=current,
                runtime_ready=False)
