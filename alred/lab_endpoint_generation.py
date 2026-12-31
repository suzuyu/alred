"""Append validated endpoint intentions as a new immutable, offline Lab generation."""
from copy import deepcopy
import csv
import hashlib
import io
import ipaddress
import json
import logging
import secrets
import time

import yaml

from .lab_endpoint_candidates import catalog
from .lab_endpoint_csv import prepare, read_csv
from .lab_project_diff import read_generation
from .lab_project_sources import _copy, _files
from .project import ProjectError, encoded, fail


def _overlap(topology, rows):
    """Management networks must never double as a simulated tenant attachment."""
    networks = []
    for value in topology.get('mgmt', {}).values():
        if isinstance(value, str) and '/' in value:
            try:
                networks.append(ipaddress.ip_network(value, strict=False))
            except ValueError:
                continue
    for row in rows:
        for field in ('IP_CIDR', 'IPV6_CIDR'):
            if row.get(field):
                address = ipaddress.ip_interface(row[field])
                if any(address.version == network.version and address.network.overlaps(network) for network in networks):
                    fail('追加 segment と Lab 管理 subnet が重複しています。', 'PROJECT_LAB_ADDRESS')


def create(project, lab_id, generation_id, linux_csv='', kind_cluster_csv='', *, kind_plan=None, image_profile='', replace_endpoints=False, actor='cli', check=lambda: None):
    """Copy a verified baseline and append without changing any original file.

    Replacement rebuilds the complete desired endpoint set from its original network
    basis. It requires explicit consent and never mutates the previous generation.
    """
    from . import cli
    from .parsing import write_links_csv
    parent = read_generation(project, lab_id, generation_id)
    from .lab_endpoint_baseline import resolve
    base_id, baseline = resolve(project, lab_id, generation_id, parent)
    source_root = project.path(f'labs/{lab_id}/generations/{base_id}')
    selected_root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    if parent['state'].get('endpoint_intent') and not replace_endpoints:
        fail('追加済み世代では全追加定義の置換確認が必要です。--replace-endpoints を指定するか、元の基準世代から生成してください。', 'PROJECT_LAB_ENDPOINT_REPLACE_REQUIRED')
    context = catalog(project, lab_id, generation_id)
    prepared = prepare(context, read_csv(linux_csv), read_csv(kind_cluster_csv, kind=True))
    rows = {kind: list(csv.DictReader(io.StringIO(prepared['csv'][kind]))) for kind in ('linux', 'kind')}
    if not rows['linux'] and not rows['kind'] and not (replace_endpoints and parent['state'].get('endpoint_intent')):
        fail('追加する Linux または kind の行を指定してください。', 'PROJECT_LAB_ENDPOINT_INPUT')
    topology = yaml.safe_load((source_root / 'generated/topology.clab.yaml').read_text())
    if not isinstance(topology, dict) or set(topology.get('topology', {}).get('nodes', {})) != set(parent['hosts']):
        fail('固定した機器だけの基準 topology を指定してください。', 'PROJECT_LAB_GENERATION')
    from .lab_images import profile as validate_images
    images = validate_images(image_profile, [r['hostname'] for r in rows['linux']], {r['cluster'] for r in rows['kind']})
    _overlap(topology, rows['linux'] + rows['kind'])
    # Refuse unknown external resource injection from manually edited profile data.
    from .lab_composition_platforms import verify_network
    verify_network(source_root,baseline,topology["topology"])
    ident = secrets.token_hex(16)
    relative = f'labs/{lab_id}/generations/{ident}'
    root = project.path(relative)
    parent_hash = hashlib.sha256(encoded(parent['state']).encode()).hexdigest()
    intent = dict(schema_version=1, parent_generation_id=generation_id, parent_sha256=parent_hash,
                  base_generation_id=base_id, base_sha256=hashlib.sha256(encoded(baseline['state']).encode()).hexdigest(),
                  config_hashes=prepared['config_hashes'], csv=prepared['csv'], image_profile=images, runtime_verified=False)
    if kind_plan and rows['kind']:
        intent['kind_plan'] = kind_plan
    with project.locked() as db:
        meta = project.meta(db)
        if meta.get('backend') != 'containerlab' or meta['environment'].lower() != 'lab':
            fail('Containerlab の Lab Project を指定してください。', 'PROJECT_LAB_BACKEND')
        # Recheck the files under the writer lock; no nested Project lock acquisition.
        if (_files(source_root / 'inputs') != baseline['source']['files']
                or _files(source_root / 'generated') != baseline['state']['files']
                or json.loads((source_root / 'generation.json').read_text()) != baseline['state']
                or _files(selected_root / 'generated') != parent['state']['files']
                or json.loads((selected_root / 'generation.json').read_text()) != parent['state']):
            fail('追加確認後に基準世代が変更されました。', 'PROJECT_LAB_GENERATION')
        project.capacity(sum(v['size'] for v in baseline['source']['files'].values())
                         + sum(v['size'] for v in baseline['state']['files'].values()) + 32 * 1024**2)
        root.mkdir(parents=True, mode=0o700, exist_ok=False)
        source = dict(deepcopy(baseline['source']), generation_id=ident, status='PREPARING', created_at=time.time(), files={})
        state = dict(schema_version=1, generation_id=ident, status='RUNNING', created_at=time.time(), files={})
        project.write(relative + '/source.json', encoded(source))
        project.write(relative + '/generation.json', encoded(state))
        try:
            for category, expected in (('inputs', baseline['source']['files']), ('generated', baseline['state']['files'])):
                for name, info in expected.items():
                    check()
                    _copy(project, source_root / category / name, root / category / name, info['size'], check)
                if _files(root / category) != expected or _files(source_root / category) != expected:
                    fail('世代コピー中に入力が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
            project.write(relative + '/inputs/endpoint-intent.json', encoded(intent))
            project.write(relative + '/inputs/lab-image-profile.yaml', yaml.safe_dump(images))
            output = root / 'generated'
            for kind, filename in (('linux', 'clab_linux_server.csv'), ('kind', 'clab_kind_cluster.csv')):
                project.write(relative + '/inputs/' + filename, prepared['csv'][kind])
            logger = logging.getLogger(__name__)
            linux_path = str(root / 'inputs/clab_linux_server.csv') if rows['linux'] else None
            kind_path = str(root / 'inputs/clab_kind_cluster.csv') if rows['kind'] else None
            added = cli.apply_linux_csv_overlay(topology, linux_path, logger)
            added |= cli.apply_kind_cluster_csv_overlay(topology, kind_path, logger)
            for section, values in images['topology'].items():
                for name, attrs in values.items():
                    topology['topology'].setdefault(section, {}).setdefault(name, {}).update(attrs)
            from .lab_kind_options import rename
            renamed = rename(topology['topology'], rows['kind'], kind_plan)
            added = {renamed.get(k,k) for k in added}
            cli.generate_kind_cluster_config_files(kind_path, logger, base_dir=output)
            script = cli.generate_kind_cluster_support_script(kind_path or linux_path, logger, base_dir=output)
            if set(topology['topology']['nodes']) != set(parent['hosts']) | added:
                fail('追加 node と生成 topology が一致しません。', 'PROJECT_LAB_GENERATION')
            project.write(relative + '/generated/topology.clab.yaml', cli.dump_endpoint_topology(topology))
            links = deepcopy(baseline['links'])
            for kind, values in rows.items():
                for row in values:
                    node = row['hostname'] if kind == 'linux' else row['cluster'] + '-' + row['hostname']
                    node = renamed.get(node,node)
                    for side in (1, 2):
                        links.append(dict(src_node=row[f'LEAF{side}'], src_if=row[f'LEAF{side}_IF'],
                            dst_node=node, dst_if=f'eth{side}', protocol='lab-intent', confidence='high',
                            evidence='inputs/endpoint-intent.json', warning='Lab 追加定義。稼働未検証。'))
            write_links_csv(links, str(output / 'links_confirmed.csv'))
            # Helpers are shared with the CLI. Normalize permissions before publication.
            for path in output.rglob('*'):
                path.chmod(0o700 if path.is_dir() or path == script else 0o600)
            check()
            if _files(source_root / 'generated') != baseline['state']['files']:
                fail('生成中に基準成果物が変更されました。', 'PROJECT_LAB_GENERATION')
            source.update(status='READY', files=_files(root / 'inputs'))
            state.update(status='TOPOLOGY_READY', source_sha256=hashlib.sha256(encoded(source).encode()).hexdigest(),
                files=_files(output), endpoint_intent=intent, runtime_ready=False,
                runtime_binding_required=bool(rows['kind']), excluded_external_links=parent['state'].get('excluded_external_links', 0))
            project.write(relative + '/source.json', encoded(source))
            project.write(relative + '/generation.json', encoded(state))
            for action in ('lab.source.freeze', 'lab.config.generate', 'lab.topology.generate', 'lab.endpoints.generate'):
                db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, action, ident))
            db.commit()
        except BaseException:
            source.update(status='FAILED', files={})
            state.update(status='FAILED', files={})
            try:
                project.write(relative + '/source.json', encoded(source))
                project.write(relative + '/generation.json', encoded(state))
            except (OSError, ProjectError):
                pass
            raise
    return dict(generation_id=ident, parent_generation_id=generation_id, status='TOPOLOGY_READY',
                added_nodes=sorted(added), runtime_ready=False, runtime_binding_required=bool(rows['kind']))
