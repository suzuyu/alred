"""Allow only reproduced Linux endpoint definitions and the packaged init script."""
import logging
from copy import deepcopy
from pathlib import Path, PurePosixPath
import re
import tempfile

import yaml

from .project import fail

SCRIPT = '.alred/linux/init-bond-singlevlan-route.sh'


def execution_path(value):
    if value is None:
        return None
    if (not isinstance(value, str) or len(value) > 4096 or value == '/'
            or not re.fullmatch(r'/[A-Za-z0-9_./-]+', value)
            or any(part in {'', '.', '..'} for part in value.split('/')[1:])
            or str(PurePosixPath(value)) != value):
        fail('実行 directory は正規化済み絶対 POSIX path を指定してください。root・空要素・相対要素は使用できません。', 'PROJECT_PATH')
    return value


def linux(project, lab_id, generation_id, state, topology, *, execution_directory=None):
    from . import cli
    from .lab_endpoint_baseline import resolve
    from .lab_endpoint_candidates import catalog
    from .lab_endpoint_csv import prepare, read_csv
    from .lab_images import profile
    from .constants import DEFAULT_KIND_CLUSTER_NODE_SCRIPT_CONTENT
    import json

    nodes = topology['topology']['nodes']
    if set(nodes) == set(state['hosts']):
        return {}, {}
    intent = state['state'].get('endpoint_intent')
    if not isinstance(intent, dict):
        fail('追加 node の固定定義がありません。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    resolve(project, lab_id, generation_id, state)
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    linux_csv = (root / 'inputs/clab_linux_server.csv').read_text()
    kind_csv = (root / 'inputs/clab_kind_cluster.csv').read_text()
    kind_rows = read_csv(kind_csv, kind=True)
    if intent['csv'] != dict(linux=linux_csv, kind=kind_csv):
        fail('追加 CSV と固定定義が一致しません。', 'PROJECT_LAB_GENERATION')
    if kind_rows and execution_directory is None:
        fail('kind を含む bundle は --execution-directory で実行先の絶対 path を固定してください。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    prepared = prepare(catalog(project, lab_id, generation_id), read_csv(linux_csv), kind_rows)
    if prepared['csv'] != intent['csv']:
        fail('追加 CSV と固定定義が一致しません。', 'PROJECT_LAB_GENERATION')
    expected = {}
    added = cli.apply_linux_csv_overlay(expected, str(root / 'inputs/clab_linux_server.csv'), logging.getLogger(__name__))
    linux_nodes = set(added)
    if kind_rows:
        added |= cli.apply_kind_cluster_csv_overlay(expected, str(root / 'inputs/clab_kind_cluster.csv'), logging.getLogger(__name__))
    images = profile(json.dumps(intent['image_profile']), linux_nodes, {r['cluster'] for r in kind_rows})
    for name, attrs in images['topology']['nodes'].items():
        expected['topology']['nodes'][name].update(attrs)
    if set(nodes) != set(state['hosts']) | added or any(nodes[name] != expected['topology']['nodes'][name] for name in added):
        fail('追加 node が標準 generator と一致しません。任意 bind／exec は bundle に含められません。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    script = root / 'generated' / SCRIPT
    if script.read_text() != DEFAULT_KIND_CLUSTER_NODE_SCRIPT_CONTENT.rstrip('\n') + '\n':
        fail('標準 script の版が一致しません。現在の alred で追加世代を再生成してください。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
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
                dependencies[name] = yaml.safe_dump(bound, sort_keys=False).encode()
    return expected['topology']['nodes'], dependencies
