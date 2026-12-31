"""Bounded read-only runtime observations; never deploy or adopt endpoints."""
from datetime import datetime,timezone
import hashlib
import ipaddress
import json
import re

from .clab_environment import LocalProbeRunner,MAX_OUTPUT,ProbeError
from .clab_ssh_probe import SSHProbeRunner

ID=re.compile(r'[a-f0-9]{64}')
PROJECTION=('{'+'"id":{{json .Id}},"name":{{json .Name}},"image_id":{{json .Image}},'
            '"image":{{json .Config.Image}},"lab":{{json (index .Config.Labels "containerlab")}},'
            '"node":{{json (index .Config.Labels "clab-node-name")}},'
            '"topology":{{json (index .Config.Labels "clab-topo-file")}},'
            '"kind":{{json (index .Config.Labels "clab-node-kind")}},'
            '"state":{{json .State.Status}},"running":{{json .State.Running}},'
            '"started_at":{{json .State.StartedAt}},'
            '"health":{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},'
            '"networks":{{json .NetworkSettings.Networks}}}')


def invalid(message):
    raise ProbeError(message)


def encoded(value): return json.dumps(value,sort_keys=True,separators=(',',':')).encode()


class FixedRuntime:
    def __init__(self,*args,runtime_name,**kwargs):
        if not isinstance(runtime_name,str) or not re.fullmatch(r'alred-[a-f0-9]{24}',runtime_name):
            invalid('固定された runtime 名が必要です。')
        self.runtime_name=runtime_name;self.ids=()
        super().__init__(*args,**kwargs)

    def configure(self,ids):
        if (not isinstance(ids,(list,tuple)) or not 1<=len(ids)<=64 or len(ids)!=len(set(ids))
                or any(not isinstance(v,str) or not ID.fullmatch(v) for v in ids)):
            invalid('照会対象は 64 台以内の完全な container ID にしてください。')
        self.ids=tuple(ids)

    def expected(self,name):
        base=('docker','--host',self.endpoint)
        if name=='runtime_info': return (*base,'info','--format','{{json .ID}}')
        if name=='runtime_list':
            return (*base,'container','ls','--all','--no-trunc','--filter','label=containerlab='+self.runtime_name,'--format','{{json .ID}}')
        if name=='runtime_nodes' and self.ids:
            return (*base,'container','inspect','--format',PROJECTION,*self.ids)
        invalid('未対応の runtime 照会です。')


class LocalRuntimeRunner(FixedRuntime,LocalProbeRunner): pass
class SSHRuntimeRunner(FixedRuntime,SSHProbeRunner): pass


def response(run,name):
    reply=run(name,run.expected(name))
    if (not isinstance(reply,dict) or type(reply.get('returncode')) is not int or reply['returncode']!=0
            or not isinstance(reply.get('stdout'),str) or len(reply['stdout'].encode())>MAX_OUTPUT):
        invalid('稼働状態の応答を確認できません。起動や再実行は行いません。')
    return reply['stdout']


def parsed(text):
    try: return json.loads(text)
    except (ValueError,TypeError,RecursionError): invalid('稼働状態の JSON 形式を確認できません。')


def daemon(run):
    value=parsed(response(run,'runtime_info'))
    if not isinstance(value,str) or not 1<=len(value)<=512 or any(ord(c)<33 for c in value):
        invalid('Docker daemon ID を確認できません。')
    return value


def ids(run):
    lines=response(run,'runtime_list').splitlines()
    if len(lines)>10000: invalid('稼働状態の node 件数が上限を超えています。')
    values=[parsed(v) for v in lines if v.strip()]
    if (len(values)!=len(set(v for v in values if isinstance(v,str)))
            or any(not isinstance(v,str) or not ID.fullmatch(v) for v in values)):
        invalid('重複または不完全な container ID があります。')
    return sorted(values)


def observed(row,expected,name,topology_path,pinned=None):
    fields={'id','name','image_id','image','lab','node','topology','kind','state','running','health','networks'}
    if not isinstance(row,dict) or set(row)!=fields: invalid('稼働 node の応答形式が未対応です。')
    if (not isinstance(row['id'],str) or not ID.fullmatch(row['id'])
            or not isinstance(row['image_id'],str) or not re.fullmatch(r'sha256:[a-f0-9]{64}',row['image_id'])
            or row['lab']!=name or row['topology']!=topology_path or not isinstance(row['node'],str) or row['node'] not in expected):
        invalid('稼働 node の Lab・世代・完全な ID が固定配置と一致しません。')
    node=expected[row['node']]
    if pinned:
        if row['image_id']!=pinned['id'] or row['image']!=pinned['pinned']:
            invalid('起動時の固定 Image ID と稼働 node が一致しません。')
    if row['kind']!=node['kind'] or row['image']!=(pinned['pinned'] if pinned else node['image']) or row['name']!='/clab-'+name+'-'+row['node']:
        invalid('稼働 node の kind・image reference・名前が固定 topology と一致しません。')
    if (not isinstance(row['state'],str) or row['state'] not in {'created','restarting','running','removing','paused','exited','dead'}
            or type(row['running']) is not bool or row['state']=='running' and row['running'] is not True
            or row['health'] is not None and (not isinstance(row['health'],str) or row['health'] not in {'starting','healthy','unhealthy'})
            or not isinstance(row['networks'],dict) or len(row['networks'])>64):
        invalid('稼働 node の状態・network 応答が未対応です。')
    networks=[]
    for key,value in sorted(row['networks'].items()):
        if not isinstance(key,str) or not key or len(key)>256 or any(ord(c)<32 for c in key) or not isinstance(value,dict):
            invalid('管理 network の形式が不正です。')
        endpoints=[]
        for field in ('IPAddress','GlobalIPv6Address'):
            raw=value.get(field,'')
            if not isinstance(raw,str): invalid('管理 IP の形式が不正です。')
            if raw:
                try: address=ipaddress.ip_address(raw)
                except ValueError: invalid('管理 IP の形式が不正です。')
                if address.version!=(4 if field=='IPAddress' else 6) or address.is_unspecified or address.is_multicast:
                    invalid('管理 IP の値が不正です。')
                endpoints.append(str(address))
        network=value.get('NetworkID');endpoint=value.get('EndpointID')
        if row['state']=='exited' and not network and not endpoint and not endpoints:
            continue
        if (not isinstance(network,str) or not ID.fullmatch(network) or not isinstance(endpoint,str)
                or endpoint and not ID.fullmatch(endpoint) or not endpoint and row['state']=='running'):
            invalid('管理 network／endpoint の完全な ID を確認できません。')
        networks.append(dict(name=key,network_id=network,endpoint_id=endpoint,addresses=endpoints))
    wanted=node.get('management_ip')
    matched=(any(wanted in v['addresses'] for v in networks) if wanted is not None
             else None if any(v['addresses'] for v in networks) else False)
    return dict(hostname=row['node'],container_id=row['id'],image=node['image'],image_id=row['image_id'],kind=row['kind'],
                state=row['state'],health=row['health'] or 'UNKNOWN',networks=networks,management_ip=wanted,
                management_ip_matches=matched,connection_verified=False)


def inspect(run,topology,*,context,managed=None,kind_managed=False,check=lambda:None,now=lambda:datetime.now(timezone.utc)):
    name=topology.get('name');layout=topology.get('topology',{})
    if not isinstance(name,str) or name!=run.runtime_name or not isinstance(layout,dict) or not isinstance(layout.get('nodes'),dict):
        invalid('固定 topology の runtime 名・node 定義を確認できません。')
    from .lab_kind_runtime import members,observe
    guests=members(layout["nodes"]) if kind_managed or managed else {}
    expected={};unsupported=[]
    for host,node in layout['nodes'].items():
        if not isinstance(node,dict) or not isinstance(host,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}',host):
            invalid('固定 topology の node 定義が不正です。')
        kind=node.get('kind')
        if not isinstance(kind,str): invalid('固定 topology の kind が不正です。')
        if host in guests or host in guests.values():
            continue
        if kind not in {'cisco_n9kv','arista_ceos','linux'}:
            unsupported.append(dict(hostname=host,kind=kind,state='UNSUPPORTED_KIND'));continue
        image=node.get('image',layout.get('kinds',{}).get(kind,{}).get('image'))
        if not isinstance(image,str) or not image: invalid('固定 topology の実効 image がありません。')
        raw=node.get('mgmt-ipv4');ip=None
        if raw is not None:
            try: ip=str(ipaddress.IPv4Address(raw))
            except (ValueError,TypeError): invalid('固定 topology の管理 IP が不正です。')
        expected[host]=dict(kind=kind,image=image,management_ip=ip)
    if not 1<=len(expected)+len(guests)<=10000: invalid('照会可能な node の件数を確認してください。')
    check();before_daemon=daemon(run);before_ids=ids(run);nodes=[]
    starts = {}
    for offset in range(0,len(before_ids),64):
        check();batch=before_ids[offset:offset+64];run.configure(batch)
        lines=response(run,'runtime_nodes').splitlines()
        if len(lines)!=len(batch): invalid('一部の稼働 node の応答が欠損しています。')
        rows=[parsed(line) for line in lines]
        actual=[r.get('id') if isinstance(r,dict) else None for r in rows]
        if sorted(v for v in actual if isinstance(v,str))!=batch:
            invalid('照会した container ID と応答集合が一致しません。')
        for row in rows:
            path=context['execution_directory']+'/topology.clab.yaml'
            pinned=None
            if managed:
                from .lab_lifecycle import FILE
                path=context['execution_directory']+'/'+FILE
                images=managed['images']
                if (not isinstance(row.get('node'),str) or row['node'] not in expected
                        or row['node'] not in images['nodes'] or images['daemon_id']!=before_daemon):
                    invalid('起動先が変わりました。')
                pinned=images['images'][images['nodes'][row['node']]['reference']]
            started = row.pop("started_at", None)
            nodes.append(observed(row,expected,name,path,pinned))
            if row["state"] == "running" and isinstance(started, str) and len(started) <= 64:
                try:
                    instant = datetime.fromisoformat(started.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if instant.tzinfo and instant.year > 1:
                    starts[row["id"]] = instant
    kind_network=None
    if guests:
        if managed and managed["images"]["daemon_id"]!=before_daemon:
            invalid("kind の起動先が変わりました。")
        extra,kind_network=observe(run,check,guests,context["execution_directory"],managed)
        nodes.extend(extra)
    if len({n['hostname'] for n in nodes})!=len(nodes): invalid('同名の稼働 node が重複しています。')
    addresses=[a for n in nodes for v in n['networks'] for a in v['addresses']]
    if len(addresses)!=len(set(addresses)): invalid('稼働 node 間で管理 IP が重複しています。')
    check()
    if ids(run)!=before_ids or daemon(run)!=before_daemon:
        invalid('照会中に Docker daemon または container 集合が変更されました。再確認してください。')
    missing=sorted((set(expected)|set(guests))-{n['hostname'] for n in nodes})
    matched=not missing and all(n['state']=='running' and n['management_ip_matches'] is not False for n in nodes)
    identity=dict(context=context,daemon_id=before_daemon,runtime_name=name,
                  nodes=[{k:v for k,v in n.items() if k not in {'state','health','connection_verified'}} for n in sorted(nodes,key=lambda n:n['hostname'])])
    at = now()
    uptime = {key: int((at - instant).total_seconds()) for key, instant in starts.items()
              if at.tzinfo and at >= instant}
    return dict(**({"kind_network":kind_network} if kind_network else {}),schema_version=1,probe_version=1,phase='RUNTIME_OBSERVED',context=context,observed_at=at.isoformat(),daemon_id=before_daemon,
                uptime_seconds=uptime,
                runtime_name=name,state='RUNNING_MATCHED_UNBOUND' if matched else 'NOT_STARTED' if not nodes else 'INCOMPLETE',
                runtime_ready=False,binding_updated=False,connection_verified=False,nodes=sorted(nodes,key=lambda n:n['hostname']),
                missing_nodes=missing,unsupported_nodes=unsupported,identity_sha256=hashlib.sha256(encoded(identity)).hexdigest())
