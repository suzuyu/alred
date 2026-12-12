"""Conservative Config-derived observation facts. No I/O or device access."""
import hashlib
import json

from ..evpn_diagram import build_evpn_control_plane_model
from ..overlay_service import build_overlay_service_model

RULE_VERSION = 'nxos-overlay-observation-v3'


def derive(configs, diagnostics=None):
    """Caller supplies verified Configs from one Fabric only."""
    model = build_evpn_control_plane_model(configs)['spec']
    nodes = model['nodes']
    facts = {}
    diagnostics = diagnostics if diagnostics is not None else {}
    def note(host, code, cause, action):
        diagnostics.setdefault(host, []).append(dict(code=code, cause=cause, action=action))
    manual = '構成に必要な対向 VTEP を手動追加してください。自動選択のために機器設定を変更する必要はありません。'
    for host in configs:
        node = nodes.get(host, {})
        if not node.get('vtep_addresses'):
            note(host, 'VTEP_ADDRESS_UNRESOLVED', 'Config から NVE source-interface の VTEP アドレスを解析できないため、冗長 peer・別 origin の自動判定もできません。', '保存済み Config の interface nve と参照先 loopback を確認してください。' + manual)
            continue
        shared = node.get('vpc_shared_vtep_addresses', [])
        peers = []
        if node.get('vpc_domain'):
            peers = [h for h, n in nodes.items() if h != host
                     and n.get('vpc_domain') == node['vpc_domain']
                     and shared and n.get('vpc_shared_vtep_addresses') == shared]
            if len(peers) == 1:
                origin = 'vpc:' + ','.join(sorted([host, *peers]))
            else:
                origin, peers = None, None
        else:
            # Duplicate standalone addresses are not independent origins.
            if any(set(node['vtep_addresses']) & set(n.get('vtep_addresses', []))
                   for h, n in nodes.items() if h != host):
                origin = None
            else:
                origin = 'vtep:' + host
        rr = sorted({s['rr_node'] for s in model['sessions']
                     if s.get('client_node') == host and s.get('relationship') == 'rr-client'
                     and s.get('resolution_status') == 'confirmed' and s.get('state') != 'conflict'})
        services = []
        rt_services = []
        service_model = build_overlay_service_model({host: configs[host]})['spec']
        if not any(service.get('l3vni') for service in service_model['services']):
            note(host, 'L3VNI_UNRESOLVED', 'Config から L3VNI を取得できません。L2VNI のみの構成も現在の自動選択の対象外です。', '保存済み Config の VRF と VNI の対応を確認してください。' + manual)
        for service in service_model['services']:
            observations = [o for o in service.get('route_target_observations', []) if o['scope'] == 'evpn']
            if not service.get('l3vni'):
                continue
            if service.get('conflicts'):
                note(host, 'SERVICE_CONFLICT', 'Config の VRF／VNI 情報に parser が競合を検出しました。', '保存済み Config の VRF／VNI 記述と解析結果を確認してください。' + manual)
                continue
            if not observations:
                note(host, 'EVPN_RT_MISSING', 'L3VNI はありますが、VRF の EVPN Route Target を解析できません。', 'VRF address-family 内の route-target ... evpn を確認してください。' + manual)
                continue
            if any(not o.get('resolved_value') for o in observations):
                note(host, 'EVPN_RT_UNRESOLVED', 'EVPN Route Target の値を解決できません。auto の場合は BGP AS と L3VNI の解析が必要です。', '保存済み Config の BGP AS・L3VNI・RT を確認してください。' + manual)
                continue
            by_af = {}
            for o in observations:
                af = by_af.setdefault(o['address_family'], {'import': set(), 'export': set()})
                directions = ('import', 'export') if o['direction'] == 'both' else (o['direction'],)
                for direction in directions:
                    af[direction].add(o['resolved_value'])
            for af, values in by_af.items():
                rt_services.append(dict(af=af, import_rts=sorted(values['import']), export_rts=sorted(values['export'])))
            key = [service['l3vni'], {af: sorted(v['import']) for af, v in by_af.items()}]
            services.append('rt-' + hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24])
        # Incomplete facts must not look like explicitly reviewed empty relations.
        facts[host] = dict(origin=origin, services=sorted(services), peers=peers, route_reflectors=rr, rt_services=rt_services)
    return facts
