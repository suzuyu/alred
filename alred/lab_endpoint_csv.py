"""Validate complete legacy endpoint CSV inputs against a fixed Lab generation.

Pure preparation: never writes topology, invokes a shell or approves deployment.
"""
import csv
import io
import ipaddress
import re

from .lab_endpoint_candidates import pair_candidates
from .project import fail

LINUX = ('hostname', 'VLAN_ID', 'IP_CIDR', 'DEF_GW', 'IPV6_CIDR', 'DEF_GW6', 'LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF')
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
        if role not in {'control-plane', 'worker'} or role in clusters.setdefault(cluster, set()):
            invalid('kind は control-plane／worker を各 1 行指定してください。')
        clusters[cluster].add(role)
    for cluster, roles in clusters.items():
        if roles != {'control-plane', 'worker'} or cluster in names:
            invalid('cluster 名の衝突、または kind member の不足があります。')
        names.add(cluster)
    outputs = {}
    for category, rows, fields in (('linux', linux, LINUX), ('kind', kind, KIND)):
        normalized = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - set(fields):
                invalid('未知の CSV 列または不正な行があります。')
            node = name(row.get('hostname')) if category == 'linux' else name(row['cluster'] + '-' + row['hostname'])
            if node in names:
                invalid('node 名が既存機器または追加行と重複しています。')
            names.add(node)
            if row.get('ROUTES4') or row.get('ROUTES6'):
                invalid('この追加 adapter の route 指定は未対応です。')
            ports = [row.get(k) for k in ('LEAF1', 'LEAF1_IF', 'LEAF2', 'LEAF2_IF')]
            if any(not isinstance(v, str) for v in ports):
                invalid('両 Leaf と物理 port を指定してください。')
            selection = pair_candidates(context, *ports)
            raw_vlan = row.get('VLAN_ID')
            if isinstance(raw_vlan, bool) or not re.fullmatch(r'[1-9][0-9]{0,3}', str(raw_vlan)):
                invalid('VLAN_ID は整数で指定してください。')
            vlan = int(raw_vlan)
            choices = [v for v in selection['vlans'] if v['vlan'] == vlan and v['selectable']]
            if len(choices) != 1:
                invalid('選択したポート／VLAN は追加候補として確認できません。')
            endpoints = {(ports[0], ports[1]), (ports[2], ports[3])}
            if occupied & endpoints:
                invalid('追加行の物理 port が重複しています。')
            occupied.update(endpoints)
            gw = choices[0]['gateway']
            result = {k: '' for k in fields}
            result.update(row)
            result['VLAN_ID'] = str(vlan)
            domain = (gw['vrf'], 'vni', gw['l2vni']) if gw['l2vni'] else (gw['vrf'], 'pair', tuple(sorted((ports[0], ports[2]))), vlan)
            any_address = False
            for family, field, gf in ((4, 'IP_CIDR', 'DEF_GW'), (6, 'IPV6_CIDR', 'DEF_GW6')):
                ip, gateway = address(row.get(field, ''), gw, family)
                if row.get(gf) and row[gf] != gateway:
                    invalid('指定 Gateway が候補と一致しません。')
                result[field], result[gf] = ip, gateway
                if ip:
                    any_address = True
                    key = (domain, str(ipaddress.ip_interface(ip).ip))
                    if key in addresses:
                        invalid('同一 segment 内で追加 IP が重複しています。')
                    addresses.add(key)
            if not any_address:
                invalid('IPv4 または IPv6 のアドレスを指定してください。')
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
        allowed = KIND if kind else LINUX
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
