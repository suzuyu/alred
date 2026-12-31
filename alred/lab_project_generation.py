"""Offline Lab configuration preparation using existing CLI/domain handlers.

Call from a CLI process or dedicated Web worker, never the HTTP server thread.
All input/output locations are explicit; no cwd changes or device connections.
"""
import csv
import io
import ipaddress
import hashlib
import time

import yaml

from .lab_project_sources import _files, verify_source
from .lab_transform import load_lab_transform_parameters
from .project import encoded, fail, parse_inventory


FIELDS = ('source_hostname', 'target_hostname', 'source_mgmt_ip', 'target_mgmt_ip')


def plan_node_map(hosts, subnet, previous=()):
    """Preserve existing allocations; never infer deletion from partial evidence."""
    try:
        network = ipaddress.ip_network(subnet, strict=True)
        if network.version != 4 or network.prefixlen > 30:
            raise ValueError()
        source = {name: ipaddress.ip_address(attrs['ansible_host']) for name, attrs in hosts.items()}
        if not source or any(ip.version != 4 or ip in network for ip in source.values()):
            raise ValueError()
        old = {row['source_hostname']: dict(row) for row in previous}
        if len(old) != len(previous) or set(old) - set(source):
            raise ValueError()
        used = {network.network_address, network.broadcast_address, network.network_address + 1}
        for name, row in old.items():
            address = ipaddress.ip_address(row['target_mgmt_ip'])
            if row['target_hostname'] != name or address not in network or address in used:
                raise ValueError()
            used.add(address)
        result = []
        candidate = int(network.network_address) + 2
        for name in sorted(source):
            if name in old:
                target = old[name]['target_mgmt_ip']
            else:
                while ipaddress.ip_address(candidate) in used:
                    candidate += 1
                address = ipaddress.ip_address(candidate)
                if address not in network or address == network.broadcast_address:
                    raise ValueError()
                used.add(address)
                target = str(address)
            result.append(dict(zip(FIELDS, (name, name, str(source[name]), target))))
        return result
    except (KeyError, TypeError, ValueError):
        fail('Lab 管理 subnet と機器一覧を確認してください。元 IP との重複、容量不足、既存割当の移動・欠落は自動処理できません。', 'PROJECT_LAB_ADDRESS')


# Advance on incompatible changes in the generated topology or startup files.
RENDER_REVISION = 1


def render_configs(project, lab_id, generation_id, *, previous_mapping=(), check=lambda: None):
    from . import cli
    from .portable_evidence import resolve_imported_digital_twin
    root, source = verify_source(project, lab_id, generation_id, for_render=True)
    parameters = root / 'inputs/lab-parameters.yaml'
    spec, _ = load_lab_transform_parameters(parameters)
    subnet = spec.get('management', {}).get('ipv4_subnet')
    from .lab_management import topology_management
    external = spec['management'].get('external') if subnet else None
    if external:
        try:
            topology_management(spec['management'])
        except (ValueError, KeyError, TypeError):
            fail('外部管理網の定義と固定 IP を確認してください。', 'PROJECT_LAB_ADDRESS')
    if not subnet:
        fail('Lab 専用 management.ipv4_subnet を変換定義に指定してください。', 'PROJECT_LAB_ADDRESS')
    imported = root / 'inputs/evidence' / source['package_id']
    design = {}
    inventory_path, config_files, _ = resolve_imported_digital_twin(imported,
        acknowledge_sensitive_config=source['config_content'] == 'verbatim')
    hosts = parse_inventory(inventory_path.read_text(), 'hosts-yaml')
    if 'lab-design.json' in source['files']:
        from .lab_sizing import validate
        design = validate(yaml.safe_load((root / 'inputs/lab-design.json').read_text()), hosts)
        network = ipaddress.ip_network(subnet, strict=False)
        if any((attrs['ansible_host'] in external['assignments'].values() if external else ipaddress.ip_address(attrs['ansible_host']) in network) for attrs in hosts.values()):
            fail('元資料の管理 IP と重複しています。', 'PROJECT_LAB_ADDRESS')
        hosts = {name: hosts[name] for name in design['hosts']}
    if external:
        fixed = external['assignments']
        if (not set(hosts) <= set(fixed) or any(h['ansible_host'] in fixed.values() for h in hosts.values())
                or any(fixed.get(r['source_hostname']) != r['target_mgmt_ip'] for r in previous_mapping)):
            fail('外部管理 IP が元資料または既存予約と競合しています。', 'PROJECT_LAB_ADDRESS')
        mapping = [dict(zip(FIELDS, (h, h, hosts[h]['ansible_host'], fixed[h]))) for h in sorted(hosts)]
    else:
        mapping = plan_node_map(hosts, subnet, previous_mapping)
    relative = root.relative_to(project.root).as_posix()
    output = root / 'generated'
    with project.locked() as db:
        meta = project.meta(db)
        if meta['id'] != source['project_id']:
            fail('生成元 Project が一致しません。', 'PROJECT_LAB_BACKEND')
        if output.exists():
            fail('この generation は変換を開始済みです。新しい入力固定から再実行してください。', 'PROJECT_LAB_GENERATION_EXISTS')
        project.capacity(sum(item['size'] for item in source['files'].values()) * 3)
        output.mkdir(mode=0o700)
        state = dict(schema_version=1, render_revision=RENDER_REVISION, generation_id=generation_id, source_sha256=hashlib.sha256(encoded(source).encode()).hexdigest(),
            status='RUNNING', created_at=time.time(), files={})
        project.write(relative + '/generation.json', encoded(state))
        try:
            check()
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(mapping)
            project.write(relative + '/generated/node-map.csv', text.getvalue())
            project.write(relative + '/generated/clab-env.yaml', yaml.safe_dump({'mgmt': topology_management(spec['management'])}))
            argv = ['clab-transform-config', '--evidence-import', str(imported), '--lab-parameters', str(parameters),
                '--node-map', str(output / 'node-map.csv'), '--clab-env', str(output / 'clab-env.yaml'),
                '--output-dir', str(output / 'startup-config'), '--output-hosts', str(output / 'hosts.lab.yaml'),
                '--manifest-output', str(output / 'lab-transform-manifest.yaml'), '--log-file', str(root / 'transform.log')]
            if source['config_content'] == 'verbatim':
                argv += ['--acknowledge-sensitive-config']
            args = cli.build_parser().parse_args(argv)
            def no_plan_secret(reference):
                fail('Lab の計画段階では credential 参照を解決しません。credential の起動時適用 adapter は未対応です。', 'PROJECT_LAB_SECRET_BINDING_REQUIRED')
            args._lab_target_hosts = sorted(hosts)
            if "reproduction" in design:
                from .lab_reproduction import plan
                composition = (yaml.safe_load((root / "inputs/composition.json").read_text())
                               if "composition.json" in source["files"] else None)
                args._lab_l3vni = plan({h: p.read_text() for h, p in config_files.items()},
                                        hosts, design["reproduction"], composition)
                state["reproduction"] = args._lab_l3vni
                state["reproduction_purpose"] = design["reproduction"]["purpose"]
            args._lab_credential_resolver = no_plan_secret
            args.func(args)
            check()
            # Every source host must have exactly one generated Config.
            transformed = yaml.safe_load((output / 'hosts.lab.yaml').read_text())['all']['hosts']
            manifest = yaml.safe_load((output / 'lab-transform-manifest.yaml').read_text())
            if set(transformed) != set(hosts) or {d['hostname'] for d in manifest['spec']['devices']} != set(hosts):
                fail('変換済み Config と台帳の機器集合が一致しません。', 'PROJECT_LAB_GENERATION')
            if any(transformed[row['target_hostname']]['ansible_host'] != row['target_mgmt_ip'] for row in mapping):
                fail('変換済み台帳が固定した管理 IP と一致しません。', 'PROJECT_LAB_GENERATION')
            if _files(root / 'inputs') != source['files']:
                fail('変換中に固定入力が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
            state.update(status='CONFIG_READY', files=_files(output))
            project.write(relative + '/generation.json', encoded(state))
            db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), 'lab-generator', 'lab.config.generate', generation_id))
            db.commit()
        except BaseException:
            state.update(status='FAILED', files={})
            from .project import ProjectError
            try:
                project.write(relative + '/generation.json', encoded(state))
            except (OSError, ProjectError):
                pass
            raise
    return state


def render_topology(project, lab_id, generation_id, *, check=lambda: None):
    """Render the fixed topology, retaining external links as excluded context."""
    from . import cli
    from .parsing import read_links_csv, write_links_csv
    root, source = verify_source(project, lab_id, generation_id, for_render=True)
    relative = root.relative_to(project.root).as_posix()
    output = root / 'generated'
    profile_path = root / 'inputs/clab-lab-profile.yaml'
    if not profile_path.is_file():
        fail('Image を指定した clab-lab-profile が必要です。', 'PROJECT_LAB_PROFILE')
    profile = yaml.safe_load(profile_path.read_text())
    try:
        image = profile.get('topology', {}).get('kinds', {}).get('cisco_n9kv', {}).get('image')
        profile_subnet = profile.get('mgmt', {}).get('ipv4-subnet')
    except (AttributeError, TypeError) as exc:
        from .project import ProjectError
        raise ProjectError('PROJECT_LAB_PROFILE', 'profile の topology／kinds／mgmt は mapping にしてください。') from exc
    if not isinstance(image, str) or not image.strip() or any(c.isspace() for c in image):
        fail('topology.kinds.cisco_n9kv.image を指定してください。', 'PROJECT_LAB_PROFILE')
    from .lab_images import image as validate_image, defaults as image_defaults
    validate_image(image)
    image_defaults(profile)
    parameters, _ = load_lab_transform_parameters(root / 'inputs/lab-parameters.yaml')
    subnet = parameters['management']['ipv4_subnet']
    if profile_subnet is not None and profile_subnet != subnet:
        fail('profile と変換定義の管理 subnet が一致しません。', 'PROJECT_LAB_PROFILE')
    with project.locked() as db:
        meta = project.meta(db)
        import json
        state = json.loads((root / 'generation.json').read_text())
        if (meta['id'] != source['project_id'] or state.get('generation_id') != generation_id
            or state.get('status') != 'CONFIG_READY'
            or db.execute('SELECT 1 FROM audit WHERE action=? AND plan_id=?', ('lab.config.generate', generation_id)).fetchone() is None
            or state.get('files') != _files(output)
            or state.get('source_sha256') != hashlib.sha256(encoded(source).encode()).hexdigest()):
            fail('固定した Config 生成結果を確認してください。', 'PROJECT_LAB_GENERATION')
        hosts = parse_inventory((output / 'hosts.lab.yaml').read_text(), 'hosts-yaml')
        imported = root / 'inputs/evidence' / source['package_id']
        records = read_links_csv(str(imported / 'canonical/links_confirmed.csv'))
        links = [r for r in records if r['src_node'] in hosts and r['dst_node'] in hosts]
        state.update(status='TOPOLOGY_RUNNING')
        project.write(relative + '/generation.json', encoded(state))
        try:
            check()
            project.capacity(sum(info['size'] for info in state['files'].values()) * 2 + 65536)
            write_links_csv(links, str(output / 'links_confirmed.csv'))
            nodes = {name: {'kind': 'cisco_n9kv', 'mgmt-ipv4': attrs['ansible_host'],
                'startup-config': f'startup-config/{name}_run.txt'} for name, attrs in hosts.items()}
            from .lab_management import topology_management
            management = parameters['management']
            overlay = dict(mgmt=topology_management(management), topology=dict(nodes=nodes))
            project.write(relative + '/generated/lab-nodes.yaml', yaml.safe_dump(overlay))
            argv = ['generate-clab', '--name', lab_id, '--input', str(output / 'links_confirmed.csv'),
                '--hosts', str(output / 'hosts.lab.yaml'), '--clab-merge', str(profile_path),
                '--clab-lab-profile', str(output / 'lab-nodes.yaml'), '--output', str(output / 'topology.clab.yaml'),
                '--log-file', str(root / 'topology.log')]
            for option in ('mappings', 'roles', 'sites'):
                argv += ['--' + option, str(imported / 'policy' / (option + '.resolved.yaml'))]
            args = cli.build_parser().parse_args(argv)
            args._explicit_inputs = True
            args.func(args)
            check()
            topology = yaml.safe_load((output / 'topology.clab.yaml').read_text())
            if 'external' in management:
                topology['mgmt'] = overlay['mgmt']
                topology['topology']['kinds']['cisco_n9kv'].setdefault('env', {})['CLAB_MGMT_PASSTHROUGH'] = 'true'
                project.write(relative + '/generated/topology.clab.yaml', yaml.safe_dump(topology, sort_keys=False))
            if set(topology['topology']['nodes']) != set(hosts):
                fail('profile に追加の node があります。サーバー追加定義を別途指定してください。', 'PROJECT_LAB_PROFILE')
            if 'lab-design.json' in source['files']:
                from .lab_sizing import apply, validate
                design = validate(yaml.safe_load((root / 'inputs/lab-design.json').read_text()), hosts)
                marker = design.get("reproduction", {}).get("profile_sha256")
                if marker:
                    state["image_assessment"] = dict(image=image, stamp=marker)
                apply(topology['topology'], design)
                project.write(relative + '/generated/topology.clab.yaml', yaml.safe_dump(topology, sort_keys=False))
            for name, node in topology['topology']['nodes'].items():
                if node.get('startup-config') != f'startup-config/{name}_run.txt' or node.get('mgmt-ipv4') != hosts[name]['ansible_host']:
                    fail('生成 topology の Config／管理 IP が固定台帳と一致しません。', 'PROJECT_LAB_GENERATION')
            if 'composition.json' in source['files']:
                from .lab_composition_render import render
                render(project, root, source, topology, hosts, records)
            if 'lab-design.json' in source['files'] and 'n9kv_startup' in design:
                from .lab_startup import FIELD, schedule
                layout = topology['topology']
                if any(FIELD in node for node in layout['nodes'].values()):
                    fail('既存の startup-delay と段階起動を同時に指定できません。', 'PROJECT_LAB_PROFILE')
                for name, seconds in schedule(layout['nodes'], design['n9kv_startup']).items():
                    layout['nodes'][name][FIELD] = seconds
                if 'delivery' not in design:
                    project.write(relative + '/generated/topology.clab.yaml', cli.dump_endpoint_topology(topology))
            from .lab_delivery import finalize
            finalize(project, root, source, topology, management)
            if _files(root / 'inputs') != source['files']:
                fail('生成中に固定入力が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
            if 'external' in management:
                actual = {h: n.get('mgmt-ipv4') for h, n in topology['topology']['nodes'].items()}
                if actual != management['external']['assignments']:
                    fail('機器と管理 IP の予約が一致しません。', 'PROJECT_LAB_ADDRESS')
            state.update(status='TOPOLOGY_READY', files=_files(output), excluded_external_links=len(records)-len(links))
            project.write(relative + '/generation.json', encoded(state))
            db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), 'lab-generator', 'lab.topology.generate', generation_id))
            db.commit()
        except BaseException:
            state.update(status='FAILED', files={})
            from .project import ProjectError
            try:
                project.write(relative + '/generation.json', encoded(state))
            except (OSError, ProjectError):
                pass
            raise
    return state
