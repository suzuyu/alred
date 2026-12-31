"""Administrator-approved first trust for saved SSH endpoints; no authentication on the target."""
import json
import secrets
from pathlib import Path
from typing import NamedTuple

import paramiko

from .config import WebUIError, atomic_private, private_directory, read_private
from .definition_editor import regular, digest, source_lock, parse, validate
from .audit_usage import require_capacity
from .ssh_keys import probe, endpoint, fingerprint, parse_known
from ..project import ProjectError
from ..ssh_bastion import relative, allowed, load, server_gateway, host_key_state, BastionError


def fail(message):
    raise WebUIError('WEBUI_SSH_BASTION_KEY', message, 409)


class SavedEndpoint(NamedTuple):
    source: dict
    profile: dict
    path: Path
    old: bytes | None
    known: paramiko.HostKeys
    server_only: bool


def server_only(record, profiles):
    # A server enrollment must not grant first trust to a bastion alias.
    if not record["enabled"] or record["purposes"] != ["server"]:
        return False
    return not any(
        "bastion" in other["purposes"]
        and other["host"] == record["host"] and other["port"] == record["port"]
        and relative(other["host_key_ref"]) == relative(record["host_key_ref"])
        for other in profiles.values()
    )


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
    return SavedEndpoint(source, record, key_path, old, known, server_only(record, doc["ssh_profiles"]))


def server_status(definitions, token, profile):
    definitions.admin(token)
    path = definitions.store.state / "ssh-bastion-profiles.yaml"
    try:
        document, revision = load(path)
        record = document["ssh_profiles"].get(profile)
        if not record or "server" not in record["purposes"]:
            fail("保存済みの実行サーバー用 SSH 接続先を確認してください。")
        known, _, identity = host_key_state(path.parent, record, purpose="server")
    except BastionError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
    return dict(revision=revision, endpoint=identity, via="server_via" in record,
                registered=bool(known.lookup(identity)))


def scan(definitions, token, body):
    definitions.admin(token)
    with source_lock(definitions.store, definitions.store.state / 'bastion-key-scan'):
        return _scan(definitions, token, body)


def via_probe(definitions, token, body, source, profile, known):
    """Only use a previously authorized jump route. Never dial the target directly."""
    path = Path(source["path"])
    document, revision = load(path)
    if revision != body.revision or not body.via_project:
        fail("踏み台経由のホスト鍵確認には保存済みの設定と利用 Project が必要です。")
    with definitions.store.transaction() as db:
        _, project = definitions.inventory.registered(db, body.via_project)
        state = project.inspect()
        definitions.inventory.require_identity(db, body.via_project, state)
    ident = state["project"]["id"]
    if not (profile["enabled"] and allowed(ident, profile["allowed_projects"]) and any(
        r["hops"] == [body.profile] and r.get("enabled", True)
        and allowed("web", r["allowed_origins"]) and allowed(ident, r["allowed_projects"])
        for r in document["ssh_routes"].values()
    )):
        fail("この Project では実行サーバーの経路を使用できません。")

    def check():
        definitions.admin(token)
        if digest(regular(path)) != revision:
            fail("SSH 定義が変更されました。再確認してください。")

    with server_gateway(document, profile, path.parent, project=ident, origin="web",
                        check=check, timeout=5) as gateway:
        return probe(profile["host"], profile["port"], known, gateway)


def _scan(definitions, token, body):
    store = definitions.store
    initial = saved(definitions, token, body.revision, body.profile)
    source, profile, old, known = initial.source, initial.profile, initial.old, initial.known
    with store.transaction() as db:
        actor, error = store._administrator(db, token, 'ssh.bastion.keys.scan')
        if error:
            raise error
        actor_id = actor['user_id']
        store.audit(db, actor_id, 'ssh.bastion.keys.scan', 'start', body.profile)
    require_capacity(store, additional_bytes=65536)
    # Only the optional gateway authenticates. The target receives no credentials.
    try:
        if 'server_via' in profile:
            key = via_probe(definitions, token, body, source, profile, known)
        elif getattr(body, 'via_project', None) is not None:
            fail('接続先の経路が変わりました。再読込してください。')
        else:
            key = probe(profile['host'], profile['port'], known)
    except BastionError as exc:
        fail(str(exc))
    except ProjectError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
    except ValueError:
        fail('自動確認は IP アドレス指定に対応します。DNS 名の接続先は検証済み known_hosts を管理者が配置してください。')
    except (OSError, EOFError, paramiko.SSHException) as exc:
        raise WebUIError('WEBUI_SSH_BASTION_KEY', 'SSH ホスト鍵を取得できません。接続先・port・疎通を確認してください。', 409) from exc
    current = saved(definitions, token, body.revision, body.profile)
    if current.old != old:
        fail('登録鍵が変更されました。再確認してください。')
    name = endpoint(profile['host'], profile['port'])
    expected = known.lookup(name)
    state = ('match' if known.check(name, key) else 'changed') if expected else 'new'
    value = dict(actor=actor_id, revision=body.revision, profile=body.profile,
                 old_sha256=digest(old), expires_at=store.clock() + 900,
                 endpoint=name, fingerprint=fingerprint(key), status=state,
                 key_type=key.get_name(), tofu_allowed=state == "new" and initial.server_only,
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
                key_type=value['key_type'], tofu_allowed=value['tofu_allowed'],
                expires_at=value['expires_at'], registered_fingerprints=[fingerprint(k) for k in expected.values()] if expected else [])


def enroll(definitions, token, body, ip):
    store = definitions.store
    definitions.admin(token)
    try:
        value = json.loads(read_private(store.state / 'bastion-key-previews' / (body.preview + '.json'), maximum=65536))
    except (OSError, ValueError) as exc:
        raise WebUIError('WEBUI_SSH_BASTION_KEY', '確認が失効しています。ホスト鍵を再取得してください。', 409) from exc
    if value['status'] != 'new' or body.fingerprint != value['fingerprint']:
        fail('初回取得の鍵と指紋を確認してください。登録済みの鍵は上書きできません。')
    initial = saved(definitions, token, value['revision'], value['profile'])
    source, path = initial.source, initial.path
    with source_lock(store, Path(source['path'])), source_lock(store, path):
        current = saved(definitions, token, value['revision'], value['profile'])
        if body.trust_first_seen and not (value.get("tofu_allowed") and current.server_only):
            fail("初回の鍵を信頼する方式は未登録の実行サーバー専用です。指紋を別経路で確認してください。")
        old = current.old
        if digest(old) != value['old_sha256'] or current.known.lookup(value["endpoint"]):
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
            if saved(definitions, token, value['revision'], value['profile'], source=source).old != old:
                fail('登録鍵が変更されています。ホスト鍵を再確認してください。')
            require_capacity(store, path=path.parent, additional_bytes=len(new) * 2)
            atomic_private(path, new)
            written = True
            return dict(registered=1), dict(
                profile=value['profile'], fingerprint=value['fingerprint'], trust='first_seen',
                verification='tofu' if body.trust_first_seen else 'fingerprint',
            )
        try:
            return store._admin_mutation(token, body.current_password, body.reason, ip, 'ssh.bastion.keys.enroll', operation)
        except BaseException:
            if written and regular(path) == new:
                if old is None:
                    path.unlink()
                else:
                    atomic_private(path, old)
            raise
