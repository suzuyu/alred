"""Read-only image fixation for a future explicit start; does not deploy or load."""
from copy import deepcopy
import hashlib
import json
import re
import time

import yaml

from .clab_environment import LocalProbeRunner, MAX_OUTPUT, ProbeError, DIGEST
from .clab_ssh_probe import SSHProbeRunner
from .evidence_yaml import load_manifest
from .lab_images import image
from .project import ProjectError

MAX_TOPOLOGY = 16 * 1024**2
MAX_REFERENCES = 128
NODE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}')
PROJECTION = ('{'+'"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}},'
              '"variant":{{json .Variant}}}')


def invalid(message):
    raise ProbeError(message)


def reference(value):
    if isinstance(value, str) and DIGEST.fullmatch(value):
        return value
    try:
        return image(value)
    except ProjectError as exc:
        raise ProbeError('起動前 Image は明示 TAG／digest／完全な Image ID を指定してください。') from exc


class FixedImages:
    """Transport mixin accepts only one validated image reference per inspect."""
    def configure(self, value):
        self.reference = reference(value)

    def expected(self, name):
        base = ('docker', '--host', self.endpoint)
        if name == 'image_daemon':
            return (*base, 'info', '--format', '{{json .ID}}')
        if name == 'image_inspect' and getattr(self, 'reference', None):
            return (*base, 'image', 'inspect', '--format', PROJECTION, self.reference)
        invalid('未対応の起動前 Image 照会です。')


class LocalImageRunner(FixedImages, LocalProbeRunner):
    pass


class SSHImageRunner(FixedImages, SSHProbeRunner):
    pass


def parsed(text):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                invalid('Image 応答の JSON key が重複しています。')
            value[key] = item
        return value
    try:
        return json.loads(text, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProbeError('起動前 Image 応答の JSON 形式を確認してください。') from exc


def read(run, name):
    result = run(name, run.expected(name))
    if (not isinstance(result, dict) or type(result.get('returncode')) is not int
            or result['returncode'] != 0 or not isinstance(result.get('stdout'), str)
            or len(result['stdout'].encode()) > MAX_OUTPUT):
        invalid('起動前 Image を確認できません。導入・pull・起動は行いません。')
    return parsed(result['stdout'])


def architecture(value):
    if isinstance(value, str):
        if value in {'amd64', 'x86_64'}:
            return 'amd64'
        if value in {'arm64', 'aarch64'}:
            return 'arm64'
    invalid('起動前 Image の architecture が未対応です。')


def resolved(run, value, snapshot, reader):
    run.configure(value)
    result = reader('image_inspect')
    if (not isinstance(result, dict) or set(result) != {'id', 'os', 'architecture', 'variant'}
            or not isinstance(result['id'], str) or not DIGEST.fullmatch(result['id'])
            or result['os'] != 'linux' or not isinstance(result['variant'], str)
            or len(result['variant']) > 32 or not re.fullmatch(r'[A-Za-z0-9_.-]*', result['variant'])):
        invalid('Image の完全な ID／platform を確認できません。')
    if architecture(result['architecture']) != architecture(snapshot.get('architecture')):
        invalid('Image と登録サーバーの architecture が一致しません。')
    if DIGEST.fullmatch(value) and result['id'] != value:
        invalid('指定した Image ID と inspect の ID が一致しません。')
    return result


def effective(topology):
    layout = topology.get('topology')
    if not isinstance(layout, dict):
        invalid('固定 topology の定義を確認してください。')
    defaults = layout.get('defaults', {})
    kinds, groups, nodes = (layout.get(key, {}) for key in ('kinds', 'groups', 'nodes'))
    if (any(not isinstance(value, dict) for value in (defaults, kinds, groups, nodes))
            or not 1 <= len(nodes) <= 10000):
        invalid('固定 topology の node／継承設定／件数を確認してください。')
    selected = {}
    for name, node in nodes.items():
        if not isinstance(name, str) or not NODE.fullmatch(name) or not isinstance(node, dict):
            invalid('固定 topology の node 名・属性が不正です。')
        group = node.get('group')
        # The legacy generator uses group as a drawing label without an
        # inheritance definition. Containerlab allows that freeform label.
        if group is not None and (not isinstance(group, str) or not group or len(group)>256
                                  or any(ord(c)<32 for c in group)):
            invalid('node の group は制御文字のない文字列にしてください。')
        group_attrs = groups.get(group, {})
        if not isinstance(group_attrs, dict):
            invalid('node の group 属性は mapping にしてください。')
        kind = node.get('kind', group_attrs.get('kind', defaults.get('kind')))
        if not isinstance(kind, str) or kind not in {'cisco_n9kv', 'linux'}:
            invalid('この kind は Image 固定の起動前確認に未対応です。起動は行いません。')
        kind_attrs = kinds.get(kind, {})
        if not isinstance(kind_attrs, dict):
            invalid('node の kind 属性は mapping にしてください。')
        attributes = {**defaults, **kind_attrs, **group_attrs, **node}
        selected[name] = dict(kind=kind, reference=reference(attributes.get('image')))
    if len({item['reference'] for item in selected.values()}) > MAX_REFERENCES:
        invalid('起動前 Image の参照数が 128 件を超えています。')
    return selected


def freeze(source, snapshot, run, *, revalidate, check=lambda: None,
           maximum_seconds=120, monotonic=time.monotonic):
    """Caller supplies verified bundle bytes and a fresh authorized probe snapshot.

    No files are written. A fixed ID alone neither establishes IAM nor authorizes
    a deployment. The adapter must pin and revalidate bundle and server identity.
    """
    endpoint = snapshot.get('endpoint') if isinstance(snapshot, dict) else None
    if (not isinstance(source, bytes) or not 1 <= len(source) <= MAX_TOPOLOGY
            or not isinstance(snapshot, dict) or snapshot.get('state') != 'CONFIRMED'
            or snapshot.get('image_inventory_complete') is not True
            or snapshot.get('os') != 'linux' or not isinstance(snapshot.get('daemon_id'), str)
            or not snapshot['daemon_id'] or len(snapshot['daemon_id']) > 512
            or any(ord(c) < 33 for c in snapshot['daemon_id'])
            or not isinstance(snapshot.get('server_id'), str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', snapshot['server_id'])
            or type(snapshot.get('revision')) is not int or snapshot['revision'] < 1
            or not isinstance(endpoint, str) or not re.fullmatch(r'unix:///[A-Za-z0-9_./-]+', endpoint)
            or '..' in endpoint.removeprefix('unix://').split('/')
            or endpoint != getattr(run, 'endpoint', None)
            or not callable(revalidate) or type(maximum_seconds) not in (int, float)
            or not 0 < maximum_seconds <= 120):
        invalid('新規環境確認・固定 topology・再認可処理を指定してください。')
    architecture(snapshot.get('architecture'))
    try:
        original = load_manifest(source)
    except (ValueError, UnicodeError, RecursionError, yaml.YAMLError) as exc:
        raise ProbeError('起動前 topology の YAML・重複 key・alias を確認してください。') from exc
    if not isinstance(original.get('name'), str) or not re.fullmatch(r'alred-[a-f0-9]{24}', original['name']):
        invalid('転送時に固定された runtime 名を指定してください。')
    selected = effective(original)
    deadline = monotonic() + maximum_seconds
    def checkpoint():
        check()
        if monotonic() >= deadline:
            invalid('起動前 Image 確認が timeout しました。起動は行いません。')
    def checked_read(name):
        checkpoint()
        timeout = getattr(run, 'timeout', None)
        if timeout is not None:
            if type(timeout) not in (int, float) or not 0 < timeout <= 120:
                invalid('起動前 Image runner の timeout が不正です。')
            remaining = deadline - monotonic()
            if remaining <= 0:
                invalid('起動前 Image 確認が timeout しました。起動は行いません。')
            run.timeout = min(timeout, remaining)
        try:
            result = read(run, name)
            checkpoint()
            return result
        finally:
            if timeout is not None:
                run.timeout = timeout
    revalidate(); checkpoint()
    if checked_read('image_daemon') != snapshot['daemon_id']:
        invalid('環境確認後に Docker daemon が変更されています。再確認してください。')
    fixed = {}
    for value in sorted({item['reference'] for item in selected.values()}):
        checkpoint()
        fixed[value] = resolved(run, value, snapshot, checked_read)
        checkpoint()
    for value in sorted(fixed):
        checkpoint()
        if resolved(run, value, snapshot, checked_read) != fixed[value]:
            invalid('確認中に Image の内容・platform が変更されています。再確認してください。')
        checkpoint()
    if checked_read('image_daemon') != snapshot['daemon_id']:
        invalid('確認中に Docker daemon が変更されています。再確認してください。')
    revalidate(); checkpoint()
    derived = deepcopy(original)
    for name, item in selected.items():
        node = derived['topology']['nodes'][name]
        node['image'] = fixed[item['reference']]['id']
        node['image-pull-policy'] = 'Never'
    try:
        output = yaml.safe_dump(derived, sort_keys=True, allow_unicode=True).encode()
    except (ValueError, TypeError, RecursionError, yaml.YAMLError) as exc:
        raise ProbeError('派生 topology を決定的に生成できません。') from exc
    if len(output) > MAX_TOPOLOGY:
        invalid('派生 topology が 16 MiB を超えています。')
    checkpoint()
    record = dict(schema_version=1, state='IMAGES_FIXED', runtime_ready=False,
                  execution_authorized=False, source_topology_sha256=hashlib.sha256(source).hexdigest(),
                  derived_topology_sha256=hashlib.sha256(output).hexdigest(),
                  server_id=snapshot['server_id'], server_revision=snapshot['revision'],
                  docker_endpoint=endpoint, daemon_id=snapshot['daemon_id'], images=fixed, nodes=selected)
    return dict(record=record, topology=output)
