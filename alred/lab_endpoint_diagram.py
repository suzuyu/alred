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
    roles = load_text((root / 'inputs/evidence' / fixed['source']['package_id'] / 'policy/roles.resolved.yaml').read_text())
    roles = dict(roles or {})
    roles.setdefault('server', dict(priority=100))
    inventory = {host: dict(device_type='nxos' if host in fixed['hosts'] else 'linux') for host in nodes}
    addresses = {host: attrs['ansible_host'] for host, attrs in fixed['hosts'].items()}
    role_map = {host: detect_node_role(host, roles) if host in fixed['hosts'] else 'server' for host in nodes}
    layout = build_topology_layout(links, roles, inventory, addresses,
        detect_node_role, get_role_priority, is_network_device_type, 'TD', True, False,
        'Lab 生成構成（稼働未確認）', extra_node_names=sorted(nodes), node_role_map=role_map)
    result['model'] = interactive_view(layout)
    read_generation(project, lab_id, generation_id)
    return result
