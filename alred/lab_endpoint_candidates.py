"""Conservative server attachment candidates from a fixed generated Lab only."""
import hashlib
import ipaddress
import os
import stat

from .allocation_vpc import virtual_peers_match
from .lab_ports import parse
from .lab_project_diff import read_generation
from .project import fail

MAX_CONFIG = 16 * 1024**2


def public_catalog(context):
    return dict(lab_id=context['lab_id'], generation_id=context['generation_id'], runtime_verified=False, image_defaults=context.get('image_defaults', {}), endpoint_intent=context.get('endpoint_intent'),
        hosts={name: {key: observation[key] for key in ('status', 'errors', 'ports', 'source_sha256')}
               for name, observation in context['hosts'].items()})


def catalog(project, lab_id, generation_id):
    generation = read_generation(project, lab_id, generation_id)
    from .lab_endpoint_baseline import resolve
    _, baseline = resolve(project, lab_id, generation_id, generation)
    hosts = {}
    for name, entry in generation['configs'].items():
        if entry['size'] > MAX_CONFIG:
            hosts[name] = dict(status='UNKNOWN', errors=['Config が候補解析の上限 16 MiB を超えています。'], ports={}, source_sha256=entry['sha256'])
            continue
        fd = os.open(entry['path'], os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                fail('候補の Config が通常 file ではありません。', 'PROJECT_LAB_GENERATION')
            raw = stream.read(MAX_CONFIG + 1)
        if len(raw) != entry['size'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
            fail('候補の読込中に Config が変更されました。', 'PROJECT_LAB_GENERATION')
        hosts[name] = parse(raw.decode('utf-8'))
    read_generation(project, lab_id, generation_id)
    from .lab_images import defaults
    from .project import load_text
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    topology = load_text((root / 'generated/topology.clab.yaml').read_text())
    images = defaults(topology)
    from .lab_sizing import from_layout
    from .lab_composition_platforms import EOS,eos_cost
    layout=topology["topology"]
    eos={h:eos_cost(layout["nodes"][h]) for h in hosts if layout["nodes"][h].get("kind")==EOS}
    allocation = from_layout(layout, hosts.keys()-eos.keys())
    if eos:
        allocation["ceos"]=eos
        for h in eos:
            hosts[h]=dict(status="UNKNOWN",errors=["cEOS は模擬専用です。"],ports={},source_sha256=generation["configs"][h]["sha256"])
    if read_generation(project, lab_id, generation_id)['state'] != generation['state']:
        fail('読込中に生成結果が変更されました。', 'PROJECT_LAB_GENERATION')
    return dict(schema_version=1, lab_id=lab_id, generation_id=generation_id,
                management=topology.get('mgmt', {}), hosts=hosts, allocation=allocation, links=baseline['links'], runtime_verified=False, image_defaults=images,
                endpoint_intent=generation['state'].get('endpoint_intent'))


def _gateway(observation, vlan):
    if errors := observation.get('svi_errors', {}).get(str(vlan)):
        return None, ' / '.join(errors)
    item = observation['overlay']['svis'].get(str(vlan))
    if not item:
        return None, 'SVI がなく L2-only のため、初期の IP／Gateway 自動設定は未対応です。'
    if not item.get('admin_enabled') or not item.get('anycast_gateway'):
        return None, '有効な anycast Gateway を確認できません。HSRP 等の Gateway 選択は未対応です。'
    result = dict(vrf=item.get('vrf', 'default'), ipv4=[], ipv6=[],
                  l2vni=observation['overlay']['vlans'].get(str(vlan), {}).get('vni'))
    if result['vrf'] != 'default' and result['vrf'] not in observation['overlay']['vrfs']:
        return None, 'SVI の所属 VRF の定義がありません。'
    result['l3vni'] = observation['overlay']['vrfs'].get(result['vrf'], {}).get('l3vni')
    try:
        for key, family in (('ipv4_addresses', 4), ('ipv6_addresses', 6)):
            for token in item.get(key, []):
                value = ipaddress.ip_interface(token)
                if value.version != family:
                    raise ValueError()
                result['ipv' + str(family)].append(str(value))
        result['ipv4'].sort()
        result['ipv6'].sort()
        if not result['ipv4'] and not result['ipv6']:
            raise ValueError()
    except ValueError:
        return None, 'Gateway の address／prefix を確認できません。'
    return result, None


def _routed_neighbors(host, observation, links):
    neighbors = set()
    for link in links:
        for side, other in (('src', 'dst'), ('dst', 'src')):
            if link[side + '_node'] != host:
                continue
            port = observation['ports'].get(link[side + '_if'])
            if (port and port['status'] == 'PARSED' and port['observed_admin'] != 'disabled'
                    and port['effective'].get('switchport') is False
                    and not port['effective'].get('port_channel')):
                neighbors.add(link[other + '_node'])
    return neighbors


def peer_error(context, left_host, right_host):
    """Validate peer evidence independently of the availability of member ports."""
    left, right = (context['hosts'][host] for host in (left_host, right_host))
    virtual = 'virtual_peer' in left or 'virtual_peer' in right
    if virtual:
        if not virtual_peers_match(left.get('virtual_peer'), right.get('virtual_peer')):
            return '両 Leaf の virtual peer-link、loopback、peer-keepalive の対向設定と NX-OS 10.6(x) の構成を確認してください。'
        if not (_routed_neighbors(left_host, left, context['links'])
                & _routed_neighbors(right_host, right, context['links'])):
            return 'virtual peer-link を使う両 Leaf から共通の Spine への L3 結線を生成範囲に含めてください。'
        return None
    for link in context['links']:
        ends = [(link['src_node'], link['src_if']), (link['dst_node'], link['dst_if'])]
        if {host for host, _ in ends} == {left_host, right_host}:
            peer_ports = [context['hosts'][host]['ports'].get(interface, {}) for host, interface in ends]
            if all(p.get('status') == 'PARSED' and p.get('observed_admin') != 'disabled'
                         and p.get('effective', {}).get('vpc_peer_link', False) for p in peer_ports):
                return None
    return '生成元の confirmed 結線から、両端が vPC peer-link の接続を確認できません。'


def pair_candidates(context, left_host, left_port, right_host, right_port):
    """A confirmed peer-link, matching vPC/domain and free endpoints are required.

    No caller-provided `peer_confirmed` flag or user assertion can bypass evidence.
    """
    result = dict(generation_id=context['generation_id'], status='BLOCKED', reasons=[], vlans=[],
                  attachments=[dict(host=left_host, interface=left_port), dict(host=right_host, interface=right_port)])
    left, right = context['hosts'].get(left_host), context['hosts'].get(right_host)
    if left_host == right_host or not left or not right or any(v['status'] != 'PARSED' for v in (left, right)):
        result['reasons'].append('異なる 2 台の完全な Lab Config を選択してください。')
        return result
    virtual = 'virtual_peer' in left or 'virtual_peer' in right
    issue = peer_error(context, left_host, right_host)
    if issue:
        result['reasons'].append(issue)
        return result
    ports = [left['ports'].get(left_port), right['ports'].get(right_port)]
    for host, port in zip((left_host, right_host), ports):
        if not port or port['status'] != 'PARSED':
            result['reasons'].append(host + ': 物理ポートの設定を解析できません。')
            continue
        effective = port['effective']
        if (not port['interface'].startswith('Ethernet') or effective.get('mode') != 'trunk'
                or effective.get('switchport') is False or effective.get('lacp_mode') not in {'active', 'passive'}
                or not effective.get('vpc_id') or effective.get('vpc_peer_link')
                or ('allowed_vlans' not in effective and not (virtual and effective.get('port_channel')))
                or port['observed_admin'] == 'disabled'):
            result['reasons'].append(host + ': Trunk／LACP／vPC の有効ポートと許可 VLAN を確認してください。access・orphan は未対応です。')
    if result['reasons']:
        return result
    a, b = [p['effective'] for p in ports]
    if not left.get('vpc_domain') or left['vpc_domain'] != right.get('vpc_domain') or a['vpc_id'] != b['vpc_id']:
        result['reasons'].append('vPC domain／vPC ID が一致しません。')
    occupied = {(link[side + '_node'], link[side + '_if'])
                for link in context['links'] for side in ('src', 'dst')}
    if (left_host, left_port) in occupied or (right_host, right_port) in occupied:
        result['reasons'].append('選択ポートは Lab の既存結線で使用されています。')
    if result['reasons']:
        return result
    # Only the verified 10.6 fabric pair above can omit the trunk list.
    allowed = set(a.get('allowed_vlans', left['vlans'])) & set(b.get('allowed_vlans', right['vlans']))
    for vlan in sorted(set(left['vlans']) | set(right['vlans'])):
        reasons = []
        if vlan not in allowed:
            reasons.append('両 Leaf の定義済み／allowed VLAN に含まれていません。')
        if 3968 <= vlan <= 4047:
            reasons.append('予約 VLAN 範囲です。')
        if vlan in {a.get('native_vlan'), b.get('native_vlan')}:
            reasons.append('native VLAN は今回の tagged 初期化方式で選択できません。')
        if any(v.get('vlan_states', {}).get(str(vlan)) == 'suspended' for v in (left, right)):
            reasons.append('VLAN が suspend／shutdown です。')
        ga, ea = _gateway(left, vlan)
        gb, eb = _gateway(right, vlan)
        reasons.extend(dict.fromkeys(e for e in (ea, eb) if e))
        if ga and gb and ga != gb:
            reasons.append('両 Leaf の VRF／Gateway が一致しません。')
        result['vlans'].append(dict(vlan=vlan, selectable=not reasons, reasons=reasons, gateway=ga if ga == gb else None))
    result['status'] = 'AVAILABLE' if any(v['selectable'] for v in result['vlans']) else 'BLOCKED'
    return result
