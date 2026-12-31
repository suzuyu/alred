"""Allow only reproduced Linux endpoint definitions and the packaged init script."""
import logging
from copy import deepcopy
from pathlib import Path, PurePosixPath
import re
import tempfile

import yaml

from .project import digest, fail
from .constants import DEFAULT_KIND_CLUSTER_NODE_SCRIPT_CONTENT, DEFAULT_KIND_NODE_BIND, DEFAULT_LINUX_NODE_BIND, DEFAULT_LINUX_NODE_EXEC
from .lab_endpoint_routes import static_routes, validate_addresses

SCRIPT = '.alred/linux/init-bond-singlevlan-route.sh'


# Only the previously shipped script is allowed when reviewing an older generation.
LEGACY_SCRIPT = '152e0a99c234da631a68d2a1d12b7c12d3dde8d3e30231dba490b70e1fb010b2'
CURRENT_SCRIPT = digest(DEFAULT_KIND_CLUSTER_NODE_SCRIPT_CONTENT.rstrip('\n') + '\n')


def verified_script(root, data):
    from .lab_project_diff import _config_bytes

    info = data['state']['files'].get(SCRIPT)
    if not info or info['sha256'] not in (CURRENT_SCRIPT, LEGACY_SCRIPT):
        fail('標準スクリプトの版を確認できません。追加構成を再生成してください。', 'PROJECT_LAB_GENERATION')
    raw = _config_bytes(dict(info, path=root / 'generated' / SCRIPT))
    return dict(text=raw.decode(), sha256=info['sha256'], legacy=info['sha256'] == LEGACY_SCRIPT)


def check_runtime_script(sha256, nodes, management=None):
    """Inspect the same standard bindings at bundle creation and before startup."""
    if not isinstance(nodes, dict) or any(not isinstance(n, dict) for n in nodes.values()):
        raise ValueError('起動前のノード定義を確認してください。')
    required = False
    for node in nodes.values():
        if node.get('kind') == 'k8s-kind' and 'extras' in node:
            raise ValueError('Containerlab 0.81 以降では extras を使用できません。kind の追加構成を再生成してください。')
        if node.get('kind') == 'ext-container':
            required = True
            if sha256 != CURRENT_SCRIPT or 'binds' in node:
                raise ValueError('kind の追加構成を再生成して転送してください。')
        if node.get('kind') != 'linux' or not (node.get('exec') or node.get('binds')):
            continue
        required = True
        env = node.get('env')
        if (node.get('binds') != [DEFAULT_LINUX_NODE_BIND] or node.get('exec') != [DEFAULT_LINUX_NODE_EXEC]
                or not isinstance(env, dict) or env.get('SET_DEFAULT_ROUTE', 'false') not in ('true', 'false')):
            raise ValueError('Linux の初期化設定を確認してください。')
        if sha256 == LEGACY_SCRIPT and not env.get('IP_CIDR'):
            raise ValueError('IPv6 単独の場合は追加構成を再生成して転送してください。')
        validate_addresses(env, replace=env.get('SET_DEFAULT_ROUTE') == 'true')
        fields = {k: env[k] for k in ('ROUTES4', 'ROUTES6') if k in env}
        if fields:
            if sha256 != CURRENT_SCRIPT or not all(isinstance(v, str) for v in fields.values()):
                raise ValueError('Linux の静的経路と初期化スクリプトを確認してください。')
            cidrs = {k: ' '.join(line.partition(' ')[0] for line in v.splitlines())
                     for k, v in fields.items()}
            if fields != static_routes({**env, **cidrs}, kind=False, management=management):
                raise ValueError('Linux の静的経路と Gateway を確認してください。')
    if required != bool(sha256) or (required and sha256 not in (LEGACY_SCRIPT, CURRENT_SCRIPT)):
        raise ValueError('初期化スクリプトと構成が一致しません。追加構成を再生成して転送してください。')


def execution_path(value):
    if value is None:
        return None
    if (not isinstance(value, str) or len(value) > 4096 or value == '/'
            or not re.fullmatch(r'/[A-Za-z0-9_./-]+', value)
            or any(part in {'', '.', '..'} for part in value.split('/')[1:])
            or str(PurePosixPath(value)) != value):
        fail('実行 directory は正規化済み絶対 POSIX path を指定してください。root・空要素・相対要素は使用できません。', 'PROJECT_PATH')
    return value


def verified_nodes(project, lab_id, generation_id, state, topology):
    """Verify generated Linux and kind nodes for both display and transfer."""
    from . import cli
    from .lab_endpoint_baseline import resolve
    from .lab_endpoint_candidates import catalog
    from .lab_endpoint_csv import prepare, read_csv
    from .lab_images import profile
    import json

    nodes = topology['topology']['nodes']
    if set(nodes) == set(state['hosts']):
        return {}, []
    intent = state['state'].get('endpoint_intent')
    if not isinstance(intent, dict):
        fail('追加 node の固定定義がありません。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    resolve(project, lab_id, generation_id, state)
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    legacy = state['state']['files'].get(SCRIPT, {}).get('sha256') == LEGACY_SCRIPT
    linux_csv = (root / 'inputs/clab_linux_server.csv').read_text()
    kind_csv = (root / 'inputs/clab_kind_cluster.csv').read_text()
    kind_rows = read_csv(kind_csv, kind=True)
    if intent['csv'] != dict(linux=linux_csv, kind=kind_csv):
        fail('追加 CSV と固定定義が一致しません。', 'PROJECT_LAB_GENERATION')
    prepared = prepare(catalog(project, lab_id, generation_id), read_csv(linux_csv), kind_rows)
    if prepared['csv'] != intent['csv']:
        fail('追加 CSV と固定定義が一致しません。', 'PROJECT_LAB_GENERATION')
    expected = {}
    added = cli.apply_linux_csv_overlay(expected, str(root / 'inputs/clab_linux_server.csv'), logging.getLogger(__name__))
    linux_nodes = set(added)
    if kind_rows:
        added |= cli.apply_kind_cluster_csv_overlay(expected, str(root / 'inputs/clab_kind_cluster.csv'), logging.getLogger(__name__), legacy_preview=legacy)
        # Reconstruct the exact former renderer for read-only review. Script
        # revisions and the Containerlab extras migration are independent.
        clusters = {row['cluster'] for row in kind_rows}
        if any(isinstance(nodes.get(name), dict) and 'extras' in nodes[name] for name in clusters):
            for node in expected['topology']['nodes'].values():
                if node['kind'] == 'k8s-kind':
                    deploy = {key: node.pop(key) for key in ('kubeconfig', 'wait')}
                    node['extras'] = {'k8s_kind': {'deploy': deploy}}
                elif node['kind'] == 'ext-container':
                    node['binds'] = [DEFAULT_KIND_NODE_BIND]
    images = profile(json.dumps(intent['image_profile']), linux_nodes, {r['cluster'] for r in kind_rows})
    for name, attrs in images['topology']['nodes'].items():
        expected['topology']['nodes'][name].update(attrs)
    from .lab_kind_options import rename
    renamed = rename(expected["topology"],kind_rows,intent.get("kind_plan"))
    added = {renamed.get(k,k) for k in added}
    if set(nodes) != set(state['hosts']) | added or any(nodes[name] != expected['topology']['nodes'][name] for name in added):
        fail('追加 node が標準 generator と一致しません。任意 bind／exec は bundle に含められません。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    return expected['topology']['nodes'], kind_rows


def linux(project, lab_id, generation_id, state, topology, *, execution_directory=None, kind_profile=None):
    from . import cli

    nodes, kind_rows = verified_nodes(project, lab_id, generation_id, state, topology)
    if not nodes:
        return {}, {}
    if kind_rows and execution_directory is None:
        fail('kind を含む bundle は --execution-directory で実行先の絶対 path を固定してください。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    script = root / 'generated' / SCRIPT
    try:
        check_runtime_script(verified_script(root, state)['sha256'], nodes, topology.get('mgmt'))
    except ValueError as exc:
        fail(str(exc), 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    dependencies = {SCRIPT: script}
    if kind_rows:
        # Reuse the CLI renderer to reject arbitrary mounts/patches. Only the
        # verified standard hostPath is rebound in archive bytes, never in source.
        with tempfile.TemporaryDirectory(prefix='alred-kind-bundle-') as temporary:
            paths = cli.generate_kind_cluster_config_files(str(root / 'inputs/clab_kind_cluster.csv'), logging.getLogger(__name__), base_dir=Path(temporary))
            for path in paths:
                name = path.relative_to(temporary).as_posix()
                wanted = yaml.safe_load(path.read_text())
                for node in wanted['nodes']:
                    node['extraMounts'][0]['hostPath'] = str(root / 'generated/.alred/linux')
                if yaml.safe_load((root / 'generated' / name).read_text()) != wanted:
                    fail('kind startup Config が標準 generator と一致しません。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
                bound = deepcopy(wanted)
                for node in bound['nodes']:
                    node['extraMounts'][0]['hostPath'] = execution_directory + '/.alred/linux'
                if kind_profile:
                    from .lab_kind_options import mount_mirrors
                    mount_mirrors(kind_profile, bound, dependencies, execution_directory)
                dependencies[name] = yaml.safe_dump(bound, sort_keys=False).encode()
    return nodes, dependencies
