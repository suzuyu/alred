"""Validate complete legacy endpoint CSV inputs against a fixed Lab generation.

Pure preparation: never writes topology, invokes a shell or approves deployment.
"""
import csv
import io
import ipaddress
import re

from .lab_endpoint_candidates import pair_candidates
from .lab_endpoint_routes import destinations, validate_addresses
from .project import fail, ProjectError

LINUX = ('hostname', 'VLAN_ID', 'IP_CIDR', 'DEF_GW', 'IPV6_CIDR', 'DEF_GW6', 'LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF')
LINUX_ROUTE = LINUX + ('SET_DEFAULT_ROUTE',)
LINUX_STATIC = LINUX_ROUTE + ('ROUTES4', 'ROUTES6')
KIND = ('cluster', 'hostname', 'VLAN_ID', 'IP_CIDR', 'DEF_GW', 'ROUTES4', 'IPV6_CIDR', 'DEF_GW6', 'ROUTES6', 'LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF')
NAME = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')


def invalid(message):
    fail(message, 'PROJECT_LAB_ENDPOINT_INPUT')


def name(value):
    if not isinstance(value, str) or len(value) > 63 or not NAME.fullmatch(value):
        invalid('node／cluster 名は 63 文字以下の小文字英数字・ハイフンで指定してください。')
    return value


def address(value, gateway, family):
    if not value:
        return '', ''
    try:
        if not isinstance(value, str) or '/' not in value or '%' in value:
            raise ValueError()
        parsed = ipaddress.ip_interface(value)
        options = [ipaddress.ip_interface(v) for v in gateway['ipv' + str(family)]]
        matches = [g for g in options if g.network == parsed.network]
        if parsed.version != family or len(matches) != 1:
            raise ValueError()
        gw = matches[0]
        if parsed.ip.is_multicast or parsed.ip.is_unspecified or parsed.ip.is_loopback or parsed.ip.is_link_local:
            raise ValueError()
        if parsed.ip in {g.ip for g in options} or parsed.ip == parsed.network.network_address:
            raise ValueError()
        if family == 4 and parsed.ip == parsed.network.broadcast_address:
            raise ValueError()
        return str(parsed), str(gw.ip)
    except (ValueError, TypeError):
        invalid('IP／prefix は候補 Gateway と同じ subnet の未重複 unicast を指定してください。')


def member_roles(count):
    return {'control-plane', 'worker'} | {f'worker{i}' for i in range(2, count)}


def prepare(context, linux, kind):
    if not isinstance(linux, list) or not isinstance(kind, list) or len(linux) + len(kind) > 1000:
        invalid('追加行は Linux／kind 合計 1000 行以内の配列で指定してください。')
    occupied, addresses = set(), set()
    names = set(context['hosts'])
    clusters = {}
    for row in kind:
        if not isinstance(row, dict):
            invalid('kind 行は object で指定してください。')
        cluster = name(row.get('cluster'))
        role = row.get('hostname')
        members = clusters.setdefault(cluster, set())
        if not isinstance(role, str) or role in members:
            invalid('kind の hostname が不正または重複しています。')
        members.add(role)
    for cluster, roles in clusters.items():
        expected = member_roles(len(roles))
        if roles != expected:
            invalid('kind は control-plane を 1 台、worker を 1 台以上指定してください。2 台目から worker2、worker3 の順で欠番なく指定します。')
        if cluster in names:
            invalid('cluster 名が既存機器と重複しています。')
        names.add(cluster)
    outputs = {}
    # Keep legacy canonical bytes for immutable generations and saved drafts.
    columns = LINUX_ROUTE if any(isinstance(r, dict) and 'SET_DEFAULT_ROUTE' in r for r in linux) else LINUX
    if any(isinstance(row, dict) and ('ROUTES4' in row or 'ROUTES6' in row) for row in linux):
        columns = LINUX_STATIC
    for category, rows, fields in (('linux', linux, columns), ('kind', kind, KIND)):
        normalized = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - set(fields):
                invalid('未知の CSV 列または不正な行があります。')
            node = name(row.get('hostname')) if category == 'linux' else name(row['cluster'] + '-' + row['hostname'])
            if node in names:
                invalid('node 名が既存機器または追加行と重複しています。')
            names.add(node)
            ports = [row.get(k) for k in ('LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF')]
            if any(not isinstance(v, str) for v in ports):
                invalid('両 Leaf と物理 port を指定してください。')
            selection = pair_candidates(context, *ports)
            raw_vlan = row.get('VLAN_ID')
            if isinstance(raw_vlan, bool) or not re.fullmatch(r'[1-9][0-9]{0,3}', str(raw_vlan)):
                invalid('VLAN_ID は整数で指定してください。')
            vlan = int(raw_vlan)

            def reject(message, *, ports_only=False):
                error = ProjectError("PROJECT_LAB_ENDPOINT_INPUT", message)
                error.lab_focus = dict(
                    hosts=[h for h in (ports[0], ports[2]) if h in context["hosts"]],
                    vlan=None if ports_only else vlan,
                )
                raise error

            choices = [v for v in selection['vlans'] if v['vlan'] == vlan and v['selectable']]
            if len(choices) != 1:
                details = next((v["reasons"] for v in selection["vlans"] if v["vlan"] == vlan), [])
                reject("選択したポート／VLAN は追加候補として確認できません。" +
                       " ".join((selection["reasons"] + details)[:3]))
            endpoints = {(ports[0], ports[1]), (ports[2], ports[3])}
            if occupied & endpoints:
                reject('追加行の物理 port が重複しています。', ports_only=True)
            occupied.update(endpoints)
            gw = choices[0]['gateway']
            result = {k: '' for k in fields}
            result.update(row)
            result['VLAN_ID'] = str(vlan)
            domain = (gw['vrf'], 'vni', gw['l2vni']) if gw['l2vni'] else (gw['vrf'], 'pair', tuple(sorted((ports[0], ports[2]))), vlan)
            any_address = False
            for family, field, gf in ((4, 'IP_CIDR', 'DEF_GW'), (6, 'IPV6_CIDR', 'DEF_GW6')):
                try:
                    ip, gateway = address(row.get(field, ''), gw, family)
                except ProjectError as exc:
                    reject(str(exc))
                if row.get(gf) and row[gf] != gateway:
                    reject('指定 Gateway が候補と一致しません。')
                result[field], result[gf] = ip, gateway
                if ip:
                    any_address = True
                    key = (domain, str(ipaddress.ip_interface(ip).ip))
                    if key in addresses:
                        reject('同一 segment 内で追加 IP が重複しています。')
                    addresses.add(key)
            if not any_address:
                reject('IPv4 または IPv6 のアドレスを指定してください。')
            if 'SET_DEFAULT_ROUTE' in fields:
                if result['SET_DEFAULT_ROUTE'] not in ('', 'true', 'false'):
                    reject('SET_DEFAULT_ROUTE は true または false で指定してください。')
                result['SET_DEFAULT_ROUTE'] = result['SET_DEFAULT_ROUTE'] or 'false'
            try:
                validate_addresses(result, replace=result.get('SET_DEFAULT_ROUTE') == 'true')
                for family in (4, 6):
                    field = f'ROUTES{family}'
                    if field in fields:
                        result[field] = ' '.join(destinations(
                            result[field], family, result, kind=category == 'kind',
                            management=context.get('management')))
            except ValueError as exc:
                reject(f'{node} の設定を確認してください。{exc}')
            normalized.append(result)
        out = io.StringIO(newline='')
        writer = csv.DictWriter(out, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(normalized)
        outputs[category] = out.getvalue()
    return dict(generation_id=context['generation_id'], runtime_verified=False, csv=outputs,
                config_hashes={h: v['source_sha256'] for h, v in context['hosts'].items()})


def read_csv(text, kind=False):
    if not isinstance(text, str) or len(text.encode('utf-8')) > 2 * 1024**2:
        invalid('CSV は各 2 MiB 以下で指定してください。')
    if not text.strip():
        return []
    try:
        reader = csv.DictReader(io.StringIO(text), strict=True)
        fields = reader.fieldnames or []
        allowed = KIND if kind else LINUX_STATIC
        required = {'hostname', 'VLAN_ID', 'LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF'}
        if kind:
            required.add('cluster')
        if len(fields) != len(set(fields)) or not required <= set(fields) or set(fields) - set(allowed):
            invalid('CSV header の欠損・重複・未知列があります。')
        rows = []
        for row in reader:
            if None in row or any(v is None for v in row.values()) or len(rows) >= 1000:
                invalid('CSV 行の列数または行数が不正です。')
            rows.append(row)
        return rows
    except csv.Error:
        invalid('CSV の引用符または field 長が不正です。')
