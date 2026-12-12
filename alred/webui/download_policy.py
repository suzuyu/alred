"""Shared, administrator-editable download policy; the YAML is authoritative."""
import hashlib
import os
from ..runtime_locks import LockError
import yaml
from .config import WebUIError, atomic_private, read_private

DEFAULT = dict(schema_version=1, warning_bytes=1024**3, max_archive_bytes=None, max_artifact_bytes=None)


def validate(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT) or type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise WebUIError('WEBUI_DOWNLOAD_POLICY', 'ダウンロード設定の項目と schema_version を確認してください。', 422)
    for name in ('warning_bytes', 'max_archive_bytes', 'max_artifact_bytes'):
        number = value[name]
        if number is None and name != 'warning_bytes':
            continue
        if type(number) is not int or not 1 <= number <= 2**53 - 1:
            raise WebUIError('WEBUI_DOWNLOAD_POLICY', '容量は正の整数 bytes、上限なしは null にしてください。', 422)
    return value


def read(state):
    path = state / 'download-policy.yaml'
    if not os.path.lexists(path):
        return {**DEFAULT, 'revision': 'default', 'path': str(path), 'state': str(state)}
    raw = read_private(path, maximum=65536)
    try:
        from ..runtime_config import UniqueLoader
        if any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(raw)):
            raise ValueError('alias')
        value = validate(yaml.load(raw, Loader=UniqueLoader))
    except (ValueError, yaml.YAMLError, LockError) as exc:
        raise WebUIError('WEBUI_DOWNLOAD_POLICY', 'ダウンロード設定を読み取れません。', 422) from exc
    return {**value, 'revision': hashlib.sha256(raw).hexdigest(), 'path': str(path), 'state': str(state)}


def view(store, token):
    with store.transaction() as db:
        _, failure = store._administrator(db, token, 'download.policy.read')
        if failure:
            raise failure
    return read(store.state)


def save(store, token, body, ip):
    from ..runtime_locks import LockRoot
    with store.transaction() as db:
        _, failure = store._administrator(db, token, "download.policy.update")
        if failure:
            raise failure
    value = validate(body.policy)
    path = store.state / 'download-policy.yaml'
    raw = yaml.safe_dump(value, sort_keys=False).encode()
    with LockRoot(store.state / 'runtime-locks').acquire(['output:download-policy'], 'download-policy'):
        old = read(store.state)
        if old['revision'] != body.revision:
            raise WebUIError('WEBUI_CONFLICT', '設定が変更されています。再読込してください。', 409)
        previous = read_private(path, maximum=65536) if path.exists() else None
        written = False
        def operation(db, actor):
            nonlocal written
            atomic_private(path, raw)
            written = True
            return read(store.state), {'before': {k: old[k] for k in DEFAULT}, 'after': value}
        try:
            return store._admin_mutation(token, body.current_password, body.reason, ip, 'download.policy.update', operation)
        except BaseException:
            if written and path.exists() and read_private(path, maximum=65536) == raw:
                if previous is None:
                    path.unlink()
                else:
                    atomic_private(path, previous)
            raise
