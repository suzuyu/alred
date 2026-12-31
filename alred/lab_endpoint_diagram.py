"""Generated Lab view using the same placement as draw.io, with no runtime claims."""
from .lab_project_diff import read_generation
from .project import load_text, fail
from .render import build_topology_layout
from .topology import detect_node_role, get_role_priority, is_network_device_type
from .topology_view import interactive_view


def diagram(project, lab_id, generation_id, *, hosts=None, neighbors=False):
    fixed = read_generation(project, lab_id, generation_id)
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    topology = load_text((root / 'generated/topology.clab.yaml').read_text())
    nodes = topology['topology']['nodes']
    links = [dict(endpoints=[v['src_node'] + ':' + v['src_if'], v['dst_node'] + ':' + v['dst_if']])
             for v in fixed['links']]
    if hosts is not None and (not isinstance(hosts, list) or not hosts or len(hosts) > 500
            or any(not isinstance(v, str) or v not in nodes for v in hosts) or len(set(hosts)) != len(hosts)):
        fail('描画ホストは固定世代から重複なく 1～500 台を選択してください。', 'PROJECT_LAB_DIAGRAM_SCOPE')
    if type(neighbors) is not bool or (neighbors and hosts is None):
        fail('隣接機器の追加には描画ホストを指定してください。', 'PROJECT_LAB_DIAGRAM_SCOPE')
    selected = set(nodes if hosts is None else hosts)
    if neighbors:
        seeds = set(selected)
        for link in fixed['links']:
            if link['src_node'] in seeds or link['dst_node'] in seeds:
                selected.update((link['src_node'], link['dst_node']))
    total_nodes, total_links = len(nodes), len(links)
    nodes = {name: attrs for name, attrs in nodes.items() if name in selected}
    links = [v for v in links if all(e.split(':', 1)[0] in nodes for e in v['endpoints'])]
    result = dict(lab_id=lab_id, generation_id=generation_id, runtime_verified=False,
                  source='generated/topology.clab.yaml + generated/links_confirmed.csv',
                  node_count=len(nodes), link_count=len(links), model=None,
                  total_nodes=total_nodes, total_links=total_links,
                  omitted_nodes=total_nodes-len(nodes), omitted_links=total_links-len(links),
                  available_hosts=sorted(topology['topology']['nodes']),
                  selected_hosts=sorted(hosts or []), include_neighbors=neighbors)
    if len(nodes) > 500 or len(links) > 1000:
        result['message'] = '詳細図の目安 500 nodes／1,000 links を超えています。描画ホストを絞り込むか、ポート一覧・CSV から操作してください。'
        return result
    policy = root / 'inputs/evidence' / fixed['source']['package_id'] / 'policy'
    addresses = {host: attrs['ansible_host'] for host, attrs in fixed['hosts'].items()}
    _, result['model'] = lab_layout(policy, nodes, links, addresses)
    read_generation(project, lab_id, generation_id)
    return result


def lab_layout(policy, nodes, links, addresses=None):
    from .topology import detect_node_site
    from .parsing import normalize_hostname
    import yaml
    def definition(axis):
        return yaml.safe_load((policy / (axis + '.resolved.yaml')).read_text()) or {}
    from .lab_groups import lab_role_rules, read_groups
    roles = lab_role_rules(definition('roles'))
    sites = definition('sites').get('site_detection') or {}
    mappings = definition('mappings') if (policy / 'mappings.resolved.yaml').is_file() else {}
    groups = read_groups(policy.parent)
    for entry in groups.values():
        if entry['role']:
            roles.setdefault(entry['role'], {})['priority'] = entry['role_priority']
        if entry['site']:
            sites.setdefault(entry['site'], {})['priority'] = entry['site_priority']
    roles.setdefault('server', dict(priority=100))
    inventory = {}
    for host in sorted(nodes):
        network = addresses is None or host in addresses
        entry = groups.get(host, {}) if network else {}
        eos = isinstance(nodes, dict) and isinstance(nodes[host], dict) and nodes[host].get('kind') == 'arista_ceos'
        inventory[host] = dict(hostname=host, fabric_ids=entry.get('fabric_ids', []), device_type=('eos' if eos else 'nxos') if network else 'linux',
            site=entry.get("site") or detect_node_site(normalize_hostname(host, mappings), sites),
            role=entry.get("role") or detect_node_role(host, roles) if network else 'server')
    rows = [{k: row[k] for k in ('hostname', 'role', 'site', 'fabric_ids')} for row in inventory.values()]
    if len(nodes) > 500 or len(links) > 1000:
        return rows, None
    site_map = {r['hostname']:r['site'] for r in rows if r['site']}
    layout = build_topology_layout(links, roles, inventory, addresses or {},
        detect_node_role, get_role_priority, is_network_device_type, 'TD', True, False,
        '取込済み資料' if addresses is None else 'Lab 生成構成（稼働未確認）',
        extra_node_names=sorted(nodes), node_role_map={r['hostname']:r['role'] for r in rows},
        sites=sites, group_by_site=bool(site_map), node_site_map=site_map)
    return rows, interactive_view(layout)
