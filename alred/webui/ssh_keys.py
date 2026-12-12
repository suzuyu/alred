"""Explicit SSH public-key discovery and administrator-approved first trust and key replacement."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
from types import SimpleNamespace

import paramiko
from paramiko.hostkeys import HostKeyEntry

from .config import WebUIError, atomic_private, private_directory, read_private
from .iam import roles_for
from .audit_usage import require_capacity
from .role_policy import permits
from ..runtime_locks import LockRoot, LockError

MAX_KEYS = 1024**2
TTL = 900


def error(message, code='WEBUI_SSH_KEY_CONFIRMATION', status=409):
    raise WebUIError(code, message, status)


def fingerprint(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


def endpoint(host, port):
    return host if port == 22 else f'[{host}]:{port}'


def known_bytes(store, path=None):
    path = path or store.state / 'ssh_known_hosts'
    return read_private(path, maximum=MAX_KEYS) if os.path.lexists(path) else b''


def parse_known(raw):
    known = paramiko.HostKeys()
    try:
        for line in raw.decode('utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            entry = HostKeyEntry.from_line(line)
            if not entry or not entry.key:
                raise ValueError('unsupported key')
            for name in entry.hostnames:
                previous = known.lookup(name)
                if previous and entry.key.get_name() in previous and previous[entry.key.get_name()] != entry.key:
                    raise ValueError('conflicting duplicate')
                known.add(name, entry.key.get_name(), entry.key)
    except (ValueError, UnicodeError, paramiko.SSHException) as exc:
        raise WebUIError('WEBUI_SSH_KNOWN_HOSTS', 'ssh_known_hosts の形式・重複鍵を確認してください。', 409) from exc
    return known


def selected_known(raw, rows, port):
    known, lines = parse_known(raw), []
    for row in sorted(rows, key=lambda r: r['hostname']):
        name = endpoint(row['ip'], port)
        entries = known.lookup(name)
        if not entries:
            error('未登録の機器があります。「対象全台の SSH 鍵を確認」から確認・登録してください。', 'WEBUI_SSH_KNOWN_HOSTS')
        for kind in sorted(entries):
            lines.append(f'{name} {kind} {entries[kind].get_base64()}\n')
    return ''.join(sorted(set(lines))).encode()


def resolve(inventory, jobs, token, project, body, *, approved_preview=None):
    visible = inventory.read(token, project, body.scope_id)
    if not visible.get('current') or visible.get('pending') or visible.get('identity_link'):
        error('公開済みの台帳を確認してください。')
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        bindings = inventory.bindings(db, project)
        scopes, grants = jobs.iam._graph(db, actor['user_id'])
        if scopes[body.scope_id]['kind'] == 'dci':
            error('DCI 固有の横断収集は未対応です。')
        from .device_access import require
        require(db, actor, project)
        rows = {r['hostname']: r for r in visible['rows']}
        targets = sorted(set(body.targets))
        if not targets or not set(targets) <= set(rows):
            error('対象機器は選択範囲の公開台帳から指定してください。')
        chosen = [rows[h] for h in targets]
        from ..fabric_collection import partition
        _, service = inventory.registered(db, project)
        from ..lab_access import require_project_device_access
        # Enrollment receives only an immutable server-created preview ID.
        # Revalidate its pinned route without requesting or reusing auth.
        route = (approved_preview.get('bastion') if approved_preview is not None
                 else getattr(body, 'bastion', None))
        expected = (approved_preview.get('lab_runtime') or {}).get('id') if approved_preview is not None else None
        groups = partition(chosen, visible['fabrics'])
        from .role_policy import require_multi_fabric
        require_multi_fabric(db, jobs.iam, actor['user_id'], project, groups, bindings)
        for group in groups:
            sid = bindings.get(('fabric', group['id']))
            if not sid or not permits(db, project, roles_for(scopes, grants, sid), 'collect'):
                error('対象機器の収集権限が必要です。', 'WEBUI_IAM_FORBIDDEN', 403)
        if any(r['device_type'] not in {'nxos', 'eos'} for r in chosen):
            error('選択範囲内の NX-OS／EOS を指定してください。')
        inspection = (approved_preview or {}).get("inspection") or getattr(body, "inspection", False)
        if inspection:
            from .inspection_maintenance import effective, history, now, target_ids
            ids = target_ids(service.inspect(), targets)
            skipped = effective(history(db, project), visible["current"], ids, now())["skipped"]
            chosen = [r for r in chosen if r["hostname"] not in skipped]
            if not chosen:
                error("全対象が計画停止中です。正常性確認対象を更新してください。")
        lab = require_project_device_access(service, hosts=chosen, ssh_port=body.ssh_port,
                                            route=route, expected_id=expected, probe=False)
        result=dict(actor=actor['user_id'], project=project, scope_id=body.scope_id,
                    current=visible['current'], rows=chosen, ssh_port=body.ssh_port, multi_fabric=len(groups) > 1,
                    host_scopes={r['hostname']: bindings[('fabric', r['fabric_ids'][0])] for r in chosen})
        if inspection:
            result.update(inspection=True, inspection_ids=ids, inspection_skipped=skipped)
        if lab: result['lab_runtime']=lab
    if lab and approved_preview is None:
        from .bastion_execution import verify_lab_context
        verify_lab_context(jobs.store, service, chosen, body.ssh_port, getattr(body, 'bastion', None), lab['id'])
    return result


def probe(ip, port, known, ssh_route=None):
    """Handshake only: no credentials, authentication, channels, or commands."""
    ipaddress.ip_address(ip)  # DNS lookup can block without the socket timeout.
    with (ssh_route.open(ip, port) if ssh_route is not None else socket.create_connection((ip, port), timeout=5)) as sock:
        with paramiko.Transport(sock) as transport:
            transport.banner_timeout = 5
            expected = known.lookup(endpoint(ip, port))
            if expected:
                first = list(expected.keys())[0]
                options = transport.get_security_options()
                if first in options.key_types:
                    options.key_types = (first, *[v for v in options.key_types if v != first])
            transport.start_client(timeout=5)
            return transport.get_remote_server_key()


def scan(inventory, jobs, token, project, body):
    fixed = resolve(inventory, jobs, token, project, body)
    with jobs.store.transaction() as db:
        _, service = inventory.registered(db, project)
        project_id = service.inspect()['project']['id']
    from .bastion_execution import connection
    with connection(jobs.store, project_id, getattr(body, 'bastion', None), fixed['rows'], body.ssh_port) as (route, record):
        return _scan(inventory, jobs, token, project, body, fixed, route, record)


def _scan(inventory, jobs, token, project, body, resolved, route, record):
    store = jobs.store
    from .bastion_execution import known_hosts_path, verify
    path = known_hosts_path(store, getattr(body, 'bastion', None))
    fixed = dict(resolved, bastion=record, known_path=str(path))
    require_capacity(store, additional_bytes=MAX_KEYS)
    try:
        lease = LockRoot(jobs.lock_path).acquire(['output:ssh-key-scan'], 'ssh-key-scan')
    except LockError as exc:
        raise WebUIError('WEBUI_SSH_KEY_BUSY', '他の SSH 鍵確認が実行中です。完了後に再実行してください。', 409) from exc
    with lease:
        raw = known_bytes(store, path)
        known = parse_known(raw)
        with store.transaction() as db:
            store.audit(db, fixed['actor'], 'ssh.keys.scan.start', 'success', json.dumps(fixed, ensure_ascii=False))
        def one(row):
            with store.transaction() as db:
                actor = jobs.access(db, token)
                from .device_access import require
                require(db, actor, project)
                scopes, grants = jobs.iam._graph(db, actor['user_id'])
                if not all(permits(db, project, roles_for(scopes, grants, fixed['host_scopes'][row['hostname']]), permission)
                           for permission in (['collect', 'collect_multi_fabric'] if fixed['multi_fabric'] else ['collect'])):
                    error('収集権限が変更されました。', 'WEBUI_IAM_FORBIDDEN', 403)
                if fixed.get("inspection"):
                    from .inspection_maintenance import effective, history, now
                    hosts = {row["hostname"]: fixed["inspection_ids"][row["hostname"]]}
                    if effective(history(db, project), fixed["current"], hosts, now())["skipped"]:
                        error("対象機器が計画停止に入りました。正常性確認対象を更新してください。")
            name = endpoint(row['ip'], body.ssh_port)
            result = dict(hostname=row['hostname'], ip=row['ip'], port=body.ssh_port,
                          status='failed', algorithm=None, fingerprint=None)
            expected = known.lookup(name)
            result['registered_fingerprints'] = [fingerprint(k) for k in expected.values()] if expected else []
            try:
                key = probe(row['ip'], body.ssh_port, known, **({'ssh_route': route} if route is not None else {}))
            except ValueError:
                result['message'] = '自動取得は IP アドレス指定に対応します。DNS 名は手動登録してください。'
                return result
            except (OSError, EOFError, paramiko.SSHException):
                result['message'] = 'SSH 鍵を取得できません。接続先・port・疎通・SSH 方式を確認してください。'
                return result
            result.update(algorithm=key.get_name(), fingerprint=fingerprint(key), public_key=key.get_base64(),
                          status=('match' if known.check(name, key) else 'changed') if expected else 'new')
            return result
        with ThreadPoolExecutor(max_workers=min(body.workers, 5)) as pool:
            items = list(pool.map(one, fixed['rows']))
        verify(record)
        if resolve(inventory, jobs, token, project, body) != resolved or known_bytes(store, path) != raw:
            error('台帳または登録鍵が変更されました。再確認してください。')
        root = store.state / 'ssh-key-previews'
        private_directory(root)
        # Bounded private candidates, never an arbitrary upload/path from a client.
        for path in root.glob('*.json'):
            if not path.is_symlink():
                saved = json.loads(read_private(path, maximum=MAX_KEYS))
                if saved['expires_at'] <= store.clock():
                    path.unlink()
        if len(list(root.iterdir())) >= 200:
            error('鍵確認候補が上限に達しました。期限切れ後に再確認してください。', status=429)
        ident = secrets.token_hex(16)
        value = dict(**fixed, known_sha256=hashlib.sha256(raw).hexdigest(), expires_at=store.clock() + TTL, items=items)
        with store.transaction() as db:
            jobs.access(db, token)
            store.audit(db, fixed['actor'], 'ssh.keys.scan.complete', 'success', json.dumps(value, ensure_ascii=False))
        require_capacity(store, additional_bytes=MAX_KEYS)
        atomic_private(root / (ident + '.json'), json.dumps(value).encode())
        return dict(id=ident, expires_at=value['expires_at'], **({'skipped': fixed['inspection_skipped']} if fixed.get('inspection') else {}), items=[{k: v for k, v in item.items() if k != 'public_key'} for item in items])


def replace_endpoints(raw, replacements):
    """Remove every old algorithm for selected endpoints, preserving other aliases."""
    parse_known(raw)
    lines = []
    for line in raw.decode('utf-8').splitlines(keepends=True):
        if not line.strip() or line.lstrip().startswith('#'):
            lines.append(line)
            continue
        names, tail = line.split(None, 1)
        remaining = []
        for name in names.split(','):
            matched = name in replacements
            if not matched and name.startswith('|1|'):
                matched = any(paramiko.HostKeys.hash_host(host, name) == name for host in replacements)
            if not matched:
                remaining.append(name)
        if len(remaining) == len(names.split(',')):
            lines.append(line)
        elif remaining:
            lines.append(','.join(remaining) + ' ' + tail)
    retained = ''.join(lines)
    if retained and not retained.endswith('\n'):
        retained += '\n'
    return (retained + ''.join(replacements[name] for name in sorted(replacements))).encode()


@contextmanager
def registration_guard(lease, store, path):
    """Release failed local approvals only when the trust file is unchanged/restored."""
    with lease:
        old = known_bytes(store, path)
        existed = path.exists()
        try:
            yield old
        except BaseException:
            if path.exists() == existed and known_bytes(store, path) == old:
                lease.release()
            raise


def approve(inventory, jobs, token, project, body, ip, *, replace=False):
    store = jobs.store
    action = 'ssh.keys.replace' if replace else 'ssh.keys.enroll'
    if replace:
        if not body.trust_replacement:
            error('対象・接続先・新しい鍵を確認し、更新を承認してください。', status=422)
        selections = {}
        for item in body.selections:
            selections.setdefault(item.preview, set()).add(item.hostname)
        previews = sorted(selections)
        if not previews or len(previews) > 50:
            error('確認 ID は 1〜50 件で指定してください。', status=422)
    else:
        if not body.trust_first_seen:
            error('初回取得した鍵を信頼することを確認してください。', status=422)
        previews = sorted(set(body.previews))
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, action)
        if failure:
            raise failure
    values = []
    selected_items = []
    for ident in previews:
        if not re.fullmatch('[a-f0-9]{32}', ident):
            error('確認 ID が不正です。')
        try:
            value = json.loads(read_private(store.state / 'ssh-key-previews' / (ident + '.json'), maximum=MAX_KEYS))
        except (OSError, ValueError) as exc:
            raise WebUIError('WEBUI_SSH_KEY_CONFIRMATION', '確認が失効しています。鍵を再取得してください。', 409) from exc
        if value['actor'] != actor['user_id'] or value['project'] != project or value['expires_at'] <= store.clock():
            error('確認が失効しています。鍵を再取得してください。')
        current = resolve(inventory, jobs, token, project, SimpleNamespace(scope_id=value['scope_id'], targets=list(value['inspection_ids']) if value.get('inspection') else [r['hostname'] for r in value['rows']], ssh_port=value['ssh_port']), approved_preview=value)
        if any(current[k] != value[k] for k in current):
            error('対象機器・台帳が変更されています。再確認してください。')
        if replace:
            items = {item['hostname']: item for item in value['items']}
            if not selections[ident] <= items.keys():
                error('更新対象は確認済みの変更鍵から選択してください。')
            chosen = [items[name] for name in sorted(selections[ident])]
            if any(item['status'] != 'changed' for item in chosen):
                error('更新対象は取得に成功した変更鍵だけを選択してください。')
            selected_items.extend(chosen)
        else:
            if any(item['status'] not in {'new', 'match'} for item in value['items']):
                error('鍵変更または接続失敗があります。一括登録できません。')
            selected_items.extend(item for item in value['items'] if item['status'] == 'new')
        from .bastion_execution import verify
        verify(value.get('bastion'))
        values.append(value)
    paths = {v.get('known_path', str(store.state / 'ssh_known_hosts')) for v in values}
    if len(paths) != 1:
        error('異なる踏み台経路の鍵確認をまとめて登録できません。')
    from pathlib import Path
    path = Path(next(iter(paths)))
    # Candidates are server-created immutable data; never accept a client path.
    if path != store.state / 'ssh_known_hosts' and path.parent != store.state / 'ssh-route-known-hosts':
        error('登録先を確認してください。')
    try:
        lease = LockRoot(jobs.lock_path).acquire(['output:ssh-known-hosts'], 'ssh-key-enroll')
    except LockError as exc:
        if exc.code != 'RUNTIME_LOCK_CONFLICT':
            raise
        raise WebUIError('WEBUI_SSH_KEY_BUSY', '鍵登録・更新の lock が残っています。実行中の処理を待つか、実行・ロック管理で状態を確認してください。', 409) from exc
    with registration_guard(lease, store, path) as old:
        if any(v['known_sha256'] != hashlib.sha256(old).hexdigest() for v in values):
            error('登録鍵が変更されています。全台を再確認してください。')
        additions = {}
        for item in selected_items:
            name = endpoint(item['ip'], item['port'])
            line = f"{name} {item['algorithm']} {item['public_key']}\n"
            if name in additions and additions[name] != line:
                error('同じ接続先の取得鍵が一致しません。')
            additions[name] = line
        if not additions:
            error('更新登録する変更鍵がありません。' if replace else '新規登録する鍵がありません。')
        new = (replace_endpoints(old, additions) if replace else
               old + (b'\n' if old and not old.endswith(b'\n') else b'') + ''.join(additions[k] for k in sorted(additions)).encode())
        if len(new) > MAX_KEYS:
            error('ssh_known_hosts の容量上限です。', status=413)
        parse_known(new)
        private_directory(path.parent)
        existed, written = path.exists(), False
        def operation(db, actor):
            nonlocal written
            if any(v['expires_at'] <= store.clock() for v in values):
                error('確認が失効しています。鍵を再取得してください。')
            _, service = inventory.registered(db, project)
            state = service.inspect()
            if state.get('pending') or any(v['current'] != state['current'] for v in values):
                error('公開台帳が変更されています。再確認してください。')
            from .device_access import require
            from ..lab_access import require_project_device_access
            require(db, actor, project)
            scopes, grants = jobs.iam._graph(db, actor['user_id'])
            for value in values:
                if value.get("inspection"):
                    from .inspection_maintenance import effective, history, now, target_ids
                    targets = target_ids(state, value["inspection_ids"])
                    if effective(history(db, project), state["current"], targets, now())["skipped"] != value["inspection_skipped"]:
                        error("停止中の機器があります。対象を更新して鍵を再確認してください。")
                verify(value.get('bastion'))
                lab = require_project_device_access(service, hosts=value['rows'], ssh_port=value['ssh_port'],
                                                    route=value.get('bastion'),
                                                    expected_id=(value.get('lab_runtime') or {}).get('id'), probe=False)
                if lab != value.get('lab_runtime'):
                    error('稼働 binding が変更されました。再確認してください。')
                for scope in value['host_scopes'].values():
                    if not all(permits(db, project, roles_for(scopes, grants, scope), permission)
                               for permission in (['collect', 'collect_multi_fabric'] if value['multi_fabric'] else ['collect'])):
                        error('収集権限が変更されました。', 'WEBUI_IAM_FORBIDDEN', 403)
            if known_bytes(store, path) != old:
                error('登録鍵が変更されています。再確認してください。')
            require_capacity(store, additional_bytes=len(new))
            written = True
            atomic_private(path, new)
            summary = [{k: v for k, v in item.items() if k != 'public_key'} for item in selected_items]
            result = dict(updated=len(additions)) if replace else dict(registered=len(additions))
            return result, dict(project=project, trust='replacement' if replace else 'first_seen',
                                route_id=(values[0].get('bastion') or {}).get('record', {}).get('route_id'), items=summary)
        try:
            result = store._admin_mutation(token, body.current_password, body.reason, ip, action, operation)
        except BaseException as exc:
            try:
                if written and known_bytes(store, path) == new:
                    if existed:
                        atomic_private(path, old)
                    else:
                        path.unlink()
            except OSError as restore_exc:
                raise WebUIError('WEBUI_SSH_KNOWN_HOSTS', '鍵ファイルの復元に失敗しました。実行・ロック管理と保存先の状態を確認して復旧してください。', 409) from restore_exc
            if isinstance(exc, OSError):
                raise WebUIError('WEBUI_SSH_KNOWN_HOSTS', '鍵ファイルを更新できません。保存先・空き容量・権限を確認して再実行してください。', 409) from exc
            raise
        return result
