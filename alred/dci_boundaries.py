"""Explicit provider references; never inventory, credential or physical proof."""
import hashlib
import re
from copy import deepcopy

from .project import fields, key, title, fail, encoded


def token(value, what):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_.\-/]{1,128}',value):
        fail(f'DCI {what} は空白・制御文字・colon を含まない 1～128 文字にしてください。')
    return value


def resolve(value, members, managed):
    fields(value,{'provider','service_id','display_name','pe_references','circuits'})
    provider=key(value.get('provider'));service=key(value.get('service_id'))
    pes=value.get('pe_references');circuits=value.get('circuits')
    if not isinstance(pes,dict) or not 1 <= len(pes) <= 256 or not isinstance(circuits,dict) or len(circuits)>512:
        fail('DCI transport は PE 参照 1～256 件、回線 512 件以下の mapping にしてください。')
    references={};names=set()
    for ident,pe in sorted(pes.items()):
        key(ident);fields(pe,{'hostname','display_name','site'})
        host=token(pe.get('hostname'),'PE hostname')
        if host.casefold() in managed or host.casefold() in names:
            fail('PE の hostname は管理機器や同じ transport の別参照と重複させないでください。')
        names.add(host.casefold())
        references[ident]=dict(hostname=host,display_name=title(pe.get('display_name',host)),site=key(pe.get('site')))
    lines={};ports=set()
    for ident,line in sorted(circuits.items()):
        key(ident);fields(line,{'local_hostname','local_interface','pe_reference','remote_interface'})
        host=token(line.get('local_hostname'),'local hostname');port=token(line.get('local_interface'),'local interface')
        if host not in members or line.get('pe_reference') not in references:
            fail('DCI 回線の local は当該 domain の BGW／RS、対向は既存 PE 参照にしてください。')
        # One physical local port cannot represent two independent circuits.
        from .physical_cables import port as normalized_port
        identity=(host,normalized_port(port))
        if identity in ports: fail('同じ local interface を複数の DCI 回線へ割り当てられません。')
        ports.add(identity)
        lines[ident]=dict(local_hostname=host,local_interface=port,pe_reference=line['pe_reference'],
                         remote_interface=token(line['remote_interface'],'remote interface') if line.get('remote_interface') is not None else None)
    return dict(provider=provider,service_id=service,display_name=title(value.get('display_name',service)),
                pe_references=references,circuits=lines)


def augment(context, domains, observations, mappings, *, selected_hosts=None):
    """Add only fully selected domains to physical shared renderer input."""
    from .parsing import normalize_hostname
    from .physical_cables import port
    result=deepcopy(context);inventory=result['normalized_inventory_map']
    allowed=set(inventory);nodes={};links=[]
    def host(value): return normalize_hostname(value,mappings)
    selected=set(selected_hosts) if selected_hosts is not None else allowed
    domains=[d for d in domains if d.get('transport') and set(d['members']) <= selected and {host(h) for h in d['members']} <= allowed]
    if not domains: return result
    managed_priority=min((int(v.get('priority',99)) for v in result['roles'].values() if isinstance(v,dict)),default=10)
    result['roles']['alred-dci-cloud']=dict(priority=min(0,managed_priority-2))
    result['roles']['alred-dci-pe']=dict(priority=min(5,managed_priority-1))
    def node(domain,kind,ident,label):
        ident='_alred_dci_'+hashlib.sha256(encoded([domain['id'],domain['transport']['provider'],domain['transport']['service_id'],kind,ident]).encode()).hexdigest()[:32]
        if ident in allowed: fail('DCI 外部参照 identity が管理機器と衝突しています。')
        deps=sorted(domain['members'])
        nodes[ident]=dict(kind=kind,label=label,domain_id=domain['id'],authorization_hosts=deps,
                         display_hosts=sorted({host(h) for h in deps}),managed=False)
        inventory[ident]=dict(device_type='unknown',_boundary_reference=nodes[ident])
        result['node_role_map'][ident]='alred-dci-'+('cloud' if kind=='cloud' else 'pe')
        return ident
    def link(left,li,right,ri,label,state,kind,deps):
        links.append(dict(endpoints=[left+':'+li,right+':'+ri],label=label,diagnostic_state=state,
                          boundary_reference=dict(kind=kind,authorization_hosts=deps)))
    for domain in domains:
        if not domain.get('transport') or not {host(h) for h in domain['members']} <= allowed: continue
        # Portable pseudonyms need not match the original hostname rules.
        # Declared roles only fill unclassified nodes; configured priority and
        # explicit inventory classification remain authoritative for drawing.
        for field, role in (('bgws', 'border-gateway'), ('rs', 'route-server')):
            if role not in result['roles']:
                continue
            for name in domain.get(field, []):
                normalized = host(name)
                current = result['node_role_map'].get(normalized)
                if not current or current.casefold() in {'other', 'default', 'unknown'}:
                    result['node_role_map'][normalized] = role
        spec=domain['transport'];deps=sorted(host(h) for h in domain['members'])
        cloud=node(domain,'cloud','closed',spec['display_name']+'\n事業者管理の閉域（所属参照）')
        result['node_site_map'][cloud]='DCI (管理対象外)'
        result['sites']=deepcopy(result.get('sites') or {})
        result['sites']['DCI (管理対象外)']=dict(priority=-1)
        peids={ident:node(domain,'pe',ident,pe['display_name']+'\n'+pe['hostname']+'\n管理対象外') for ident,pe in spec['pe_references'].items()}
        for ident,pid in peids.items(): result['node_site_map'][pid]=spec['pe_references'][ident]['site']
        for ident,pid in peids.items():
            link(pid,'',cloud,'','閉域所属（物理線ではありません）','','membership',deps)
        connected=set()
        for ident,line in spec['circuits'].items():
            local=host(line['local_hostname']);pe=spec['pe_references'][line['pe_reference']]
            claims=[r for r in observations if host(r['src_node'])==local and port(r['src_if'])==port(line['local_interface'])]
            if host(pe['hostname']) in allowed:
                fail('mapping 適用後の PE hostname が管理機器と衝突しています。境界参照の定義を確認してください。')
            conflicting=[r for r in claims if host(r['dst_node'])!=host(pe['hostname']) or
                         line['remote_interface'] and r.get('dst_if') and port(r['dst_if'])!=port(line['remote_interface'])]
            state='conflict' if conflicting else 'warning' if claims else 'unknown'
            reason='CONFLICT: 登録と対向観測が不一致' if conflicting else 'candidate: 自機側の観測のみ' if claims else 'UNKNOWN: 登録のみ・観測なし'
            if conflicting:
                details=sorted({r['dst_node']+':'+(r.get('dst_if') or 'UNKNOWN') for r in conflicting})
                reason+='\n登録: '+pe['hostname']+':'+(line['remote_interface'] or 'UNKNOWN')+'\n観測: '+', '.join(details[:8])
                if len(details)>8: reason+=f'（ほか {len(details)-8} 件）'
            link(local,line['local_interface'],peids[line['pe_reference']],line['remote_interface'] or 'UNKNOWN',
                 ident+'\n'+reason,state,'circuit',deps)
            connected.add(local)
        for rs in domain['rs']:
            if host(rs) not in connected:
                link(host(rs),'',cloud,'','DCI 所属・接続先未確認','unknown','membership',deps)
    result['rendered_candidate_links'].extend(links)
    result['extra_node_names']=sorted(set(result['extra_node_names'])|nodes.keys())
    result['boundary_references']=nodes
    return result
