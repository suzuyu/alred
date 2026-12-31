"""Shared NX-OS Lab attachment observations, independent of Web and execution."""
from copy import deepcopy
import hashlib
import re

from .allocation_vpc import virtual_peer_endpoint
from .health.overlay import parse_overlay_running_config, parse_evpn_control_plane_running_config
from .transform import split_config_sections

PARSER_VERSION = 'nxos-lab-ports-v2'
INTERFACE = re.compile(r'(?:Ethernet[1-9]\d*/[1-9]\d*(?:/[1-9]\d*)?|port-channel[1-9]\d*)')


def vlan_set(value):
    result = set()
    for part in value.split(','):
        if not re.fullmatch(r'[0-9]+(?:-[0-9]+)?', part):
            raise ValueError('VLAN range の形式が未対応です。')
        bounds = [int(v) for v in part.split('-')]
        low, high = bounds[0], bounds[-1]
        if not 1 <= low <= high <= 4094:
            raise ValueError('VLAN range は 1–4094 の昇順を指定してください。')
        result.update(range(low, high + 1))
    return result


def parse(text):
    observations = dict(parser_version=PARSER_VERSION, command_id='running_config',
        source_sha256=hashlib.sha256(text.encode()).hexdigest(), status='PARSED', errors=[],
        vlans=[], vlan_states={}, svi_errors={}, ports={}, overlay=parse_overlay_running_config(text),
        vpc_domain=parse_evpn_control_plane_running_config(text)['vpc_domain'])
    if not re.search(r'^hostname\s+\S+\s*$', text, re.M) or not re.search(r'^version\s+\S+', text, re.M):
        observations['errors'].append('完全な Config の hostname／version anchor がありません。')
    if re.search(r'^\s*(?:system vlan.*reserve|vlan dot1q tag native)', text, re.M):
        observations['errors'].append('予約 VLAN／native tagging の独自設定は未対応です。')
    if len(re.findall(r'^vpc domain\s+\S+', text, re.M)) > 1:
        observations['errors'].append('vPC domain の定義が重複しています。')
    # A virtual peer must never fall back to the physical peer-link check.
    if re.search(r'^\s*(?:no )?virtual peer-link\b', text, re.M):
        observations['virtual_peer'] = None
        versions = re.findall(r'^version[ \t]+(\S+)', text, re.M)
        if (len(versions) == 1 and re.fullmatch(r'10\.6\(\d+[a-z]?\)', versions[0])
                and {'feature vpc', 'feature lacp'}.issubset(text.splitlines())
                and len(re.findall(r'^\s*(?:no )?virtual peer-link\b', text, re.M)) == 1):
            observations['virtual_peer'] = virtual_peer_endpoint(text)
    defined = set()
    summaries = set()
    sections = split_config_sections(text)
    svi_seen = set()
    for section in sections:
        if not section:
            continue
        if svi := re.fullmatch(r'interface Vlan(\d+)', section[0]):
            vlan = svi.group(1)
            errors = observations['svi_errors'].setdefault(vlan, [])
            if vlan in svi_seen:
                errors.append('SVI block が重複しています。')
            svi_seen.add(vlan)
            if any(re.match(r'\s*(?:hsrp|vrrp)\b', line) for line in section[1:]):
                errors.append('HSRP／VRRP の Gateway 選択は未対応です。')
        if match := re.fullmatch(r'vlan\s+(.+)', section[0]):
            try:
                values = vlan_set(match.group(1))
                # NX-OS lists the VLANs first, then emits per-VLAN attributes.
                body = [line.strip() for line in section[1:]
                        if line.strip() and not line.lstrip().startswith('!')]
                detail = match.group(1).isdigit() and body and values <= summaries
                if values & defined and not detail:
                    raise ValueError('VLAN の定義 block が重複しています。')
                if len(values) > 1 and not body:
                    summaries.update(values)
                else:
                    summaries.difference_update(values)
                defined |= values
                state = 'suspended' if any(v.strip() in {'state suspend', 'shutdown'} for v in section[1:]) else 'active'
                if any(v.strip().startswith('state ') and v.strip() not in {'state suspend', 'state active'} for v in section[1:]):
                    raise ValueError('VLAN state の構文が未対応です。')
                for vlan in values:
                    observations['vlan_states'][str(vlan)] = state
            except ValueError as exc:
                observations['errors'].append(str(exc))
    observations['vlans'] = sorted(defined)
    for section in sections:
        if not section or not (match := re.fullmatch(r'interface\s+(\S+)', section[0])):
            continue
        name = match.group(1)
        if not INTERFACE.fullmatch(name):
            continue
        if name in observations['ports']:
            observations['ports'][name]['errors'].append('interface block が重複しています。')
            continue
        port = dict(interface=name, errors=[], provenance=[section[0]], explicit={}, observed_admin='unspecified')
        observations['ports'][name] = port
        explicit = port['explicit']
        for raw in section[1:]:
            line = raw.strip()
            if not line or line.startswith('!'):
                continue
            try:
                if line == 'switchport':
                    explicit['switchport'] = True
                elif line == 'no switchport':
                    explicit['switchport'] = False
                elif match := re.fullmatch(r'switchport mode (access|trunk)', line):
                    explicit['mode'] = match.group(1)
                elif match := re.fullmatch(r'switchport (access|trunk native) vlan (\d+)', line):
                    value = vlan_set(match.group(2)).pop()
                    explicit['access_vlan' if match.group(1) == 'access' else 'native_vlan'] = value
                elif match := re.fullmatch(r'switchport trunk allowed vlan (.+)', line):
                    value = match.group(1)
                    if value in {'all', 'none'}:
                        explicit['allowed_vlans'] = sorted(defined if value == 'all' else [])
                    elif operation := re.fullmatch(r'(add|remove|except) (.+)', value):
                        action, token = operation.groups()
                        selected = vlan_set(token) & defined
                        if action == 'except':
                            allowed = defined - selected
                        else:
                            if 'allowed_vlans' not in explicit:
                                raise ValueError('add/remove の基準 allowed VLAN が未確認です。')
                            base = set(explicit['allowed_vlans'])
                            allowed = base | selected if action == 'add' else base - selected
                        explicit['allowed_vlans'] = sorted(allowed)
                    else:
                        explicit['allowed_vlans'] = sorted(vlan_set(value) & defined)
                elif match := re.fullmatch(r'channel-group (\d+) mode (active|passive|on)', line):
                    explicit['port_channel'], explicit['lacp_mode'] = 'port-channel' + match.group(1), match.group(2)
                elif match := re.fullmatch(r'vpc (\d+)', line):
                    explicit['vpc_id'] = int(match.group(1))
                elif line == 'vpc peer-link':
                    explicit['vpc_peer_link'] = True
                elif line in {'shutdown', 'no shutdown'}:
                    port['observed_admin'] = 'disabled' if line == 'shutdown' else 'enabled'
                elif line.startswith('description '):
                    port['description'] = line[len('description '):]
                elif re.match(r'(?:no )?(?:switchport|channel-group|vpc)\b', line):
                    raise ValueError('接続属性に未対応の構文があります。')
                else:
                    continue
                port['provenance'].append(raw)
            except ValueError as exc:
                port['errors'].append(str(exc))
                port['provenance'].append(raw)
    for port in observations['ports'].values():
        effective = deepcopy(port['explicit'])
        if parent_name := effective.get('port_channel'):
            parent = observations['ports'].get(parent_name)
            if not parent or parent['errors'] or parent['explicit'].get('port_channel'):
                port['errors'].append('Port-channel の実効設定を確認できません。')
            else:
                for key in ('switchport', 'mode', 'allowed_vlans', 'native_vlan', 'access_vlan', 'vpc_id', 'vpc_peer_link'):
                    if key in parent['explicit']:
                        if key in effective and effective[key] != parent['explicit'][key]:
                            port['errors'].append('物理 port と Port-channel の明示設定が競合しています: ' + key)
                        effective[key] = deepcopy(parent['explicit'][key])
                port['provenance'] += parent['provenance']
                if parent['observed_admin'] == 'disabled':
                    port['observed_admin'] = 'disabled'
        if effective.get('mode') == 'trunk' and 'native_vlan' not in effective:
            effective['native_vlan'] = 1
            port['provenance'].append('NX-OS default native VLAN: 1')
        port['effective'] = effective
        port['status'] = 'UNKNOWN' if port['errors'] or observations['errors'] else 'PARSED'
    if peer := observations.get('virtual_peer'):
        link = observations['ports'].get(peer['port'])
        if not link or link['status'] != 'PARSED' or link['observed_admin'] == 'disabled':
            observations['virtual_peer'] = None
    if observations['errors']:
        observations['status'] = 'UNKNOWN'
    return observations
