"""Administrator-approved first trust for saved SSH endpoints; no SSH authentication."""
import json
import secrets
from pathlib import Path

import paramiko

from .config import WebUIError, atomic_private, private_directory, read_private
from .definition_editor import regular, digest, source_lock, parse, validate
from .audit_usage import require_capacity
from .ssh_keys import probe, endpoint, fingerprint, parse_known
from ..ssh_bastion import relative


def fail(message):
    raise WebUIError('WEBUI_SSH_BASTION_KEY', message, 409)


def saved(definitions, token, revision, profile, *, source=None):
    if source is None:
        source = next(s for s in definitions.sources(token) if s['kind'] == 'ssh_bastion')
    path = Path(source['path'])
    raw = regular(path)
    if raw is None or digest(raw) != revision:
        fail('SSH 定義を保存し直すか再読込して、ホスト鍵を再確認してください。')
    doc = parse(raw)
    validate('ssh_bastion', doc)
    if profile not in doc['ssh_profiles']:
        fail('保存済み SSH 接続先を選択してください。')
    record = doc['ssh_profiles'][profile]
    key_path = path.parent / relative(record['host_key_ref'])
    old = regular(key_path)
    known = parse_known(old or b'')
    return source, record, key_path, old, known


def scan(definitions, token, body):
    definitions.admin(token)
    with source_lock(definitions.store, definitions.store.state / 'bastion-key-scan'):
        return _scan(definitions, token, body)


def _scan(definitions, token, body):
    store = definitions.store
    source, profile, path, old, known = saved(definitions, token, body.revision, body.profile)
    with store.transaction() as db:
        actor, error = store._administrator(db, token, 'ssh.bastion.keys.scan')
        if error:
            raise error
        actor_id = actor['user_id']
        store.audit(db, actor_id, 'ssh.bastion.keys.scan', 'start', body.profile)
    require_capacity(store, additional_bytes=65536)
    # Reuse the bounded handshake-only probe. No login/password/key authentication.
    try:
        key = probe(profile['host'], profile['port'], known)
    except ValueError:
        fail('自動確認は IP アドレス指定に対応します。DNS 名の接続先は検証済み known_hosts を管理者が配置してください。')
    except (OSError, EOFError, paramiko.SSHException) as exc:
        raise WebUIError('WEBUI_SSH_BASTION_KEY', 'SSH ホスト鍵を取得できません。接続先・port・疎通を確認してください。', 409) from exc
    current = saved(definitions, token, body.revision, body.profile)
    if current[3] != old:
        fail('登録鍵が変更されました。再確認してください。')
    name = endpoint(profile['host'], profile['port'])
    expected = known.lookup(name)
    state = ('match' if known.check(name, key) else 'changed') if expected else 'new'
    value = dict(actor=actor_id, revision=body.revision, profile=body.profile,
                 old_sha256=digest(old), expires_at=store.clock() + 900,
                 endpoint=name, fingerprint=fingerprint(key), status=state,
                 line=f'{name} {key.get_name()} {key.get_base64()}\n')
    root = store.state / 'bastion-key-previews'
    with source_lock(store, Path(source['path'])):
        private_directory(root)
        for file in root.glob('*.json'):
            previous = json.loads(read_private(file, maximum=65536))
            if previous['expires_at'] <= store.clock():
                file.unlink()
        if len(list(root.iterdir())) >= 200:
            fail('ホスト鍵確認が上限に達しました。期限切れ後に再実行してください。')
        ident = secrets.token_hex(16)
        atomic_private(root / (ident + '.json'), json.dumps(value).encode())
    definitions.admin(token)
    with store.transaction() as db:
        store.audit(db, actor_id, 'ssh.bastion.keys.scan', state, json.dumps({k: v for k, v in value.items() if k != 'line'}))
    return dict(id=ident, endpoint=name, fingerprint=value['fingerprint'], status=state,
                expires_at=value['expires_at'], registered_fingerprints=[fingerprint(k) for k in expected.values()] if expected else [])


def enroll(definitions, token, body, ip):
    store = definitions.store
    definitions.admin(token)
    try:
        value = json.loads(read_private(store.state / 'bastion-key-previews' / (body.preview + '.json'), maximum=65536))
    except (OSError, ValueError) as exc:
        raise WebUIError('WEBUI_SSH_BASTION_KEY', '確認が失効しています。ホスト鍵を再取得してください。', 409) from exc
    if value['status'] != 'new' or body.fingerprint != value['fingerprint']:
        fail('初回取得の鍵だけ登録できます。表示された fingerprint を別経路で確認してください。変更鍵は自動登録しません。')
    source, _, path, _, _ = saved(definitions, token, value['revision'], value['profile'])
    with source_lock(store, Path(source['path'])), source_lock(store, path):
        _, _, _, old, _ = saved(definitions, token, value['revision'], value['profile'])
        if digest(old) != value['old_sha256']:
            fail('登録鍵が変更されています。ホスト鍵を再確認してください。')
        new = (old or b'') + (b'\n' if old and not old.endswith(b'\n') else b'') + value['line'].encode()
        if len(new) > 65536:
            fail('既知ホスト鍵ファイルは 64 KiB 以下にしてください。')
        parse_known(new)
        written = False
        def operation(db, actor):
            nonlocal written
            if actor['user_id'] != value['actor'] or store.clock() >= value['expires_at']:
                fail('確認が失効しています。ホスト鍵を再取得してください。')
            if saved(definitions, token, value['revision'], value['profile'], source=source)[3] != old:
                fail('登録鍵が変更されています。ホスト鍵を再確認してください。')
            require_capacity(store, path=path.parent, additional_bytes=len(new) * 2)
            atomic_private(path, new)
            written = True
            return dict(registered=1), dict(profile=value['profile'], fingerprint=value['fingerprint'], trust='first_seen')
        try:
            return store._admin_mutation(token, body.current_password, body.reason, ip, 'ssh.bastion.keys.enroll', operation)
        except BaseException:
            if written and regular(path) == new:
                if old is None:
                    path.unlink()
                else:
                    atomic_private(path, old)
            raise
