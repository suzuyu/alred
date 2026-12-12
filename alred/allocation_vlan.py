"""VLAN collision domains and overlapping pool authorization.

Scope membership is an admin-owned allocation group snapshot, never supplied by
reservation callers. Legacy rows without a scope reserve the whole Fabric.
"""
from copy import deepcopy


def reserved_numbers(row):
    """Include traditional L3 placement VLANs without calling them L2 segments."""
    if row.get('purpose') == 'ds05a_fixture_withdrawal':
        return {claim['vlan'] for claim in row['vlan_claims']}
    if row.get('transit_vlan') is not None:
        return {row['transit_vlan']}
    return {n for s in row['segments'] for n in segment_vlans(s).values()} | {
        p['vlan'] for p in row.get('desired_extension', {}).get('placements', {}).values()
        if p.get('vlan') is not None
    }


def segment_vlans(segment):
    """Normalize legacy uniform VLANs and immutable per-host allocations."""
    return segment.get('vlan_assignments') or {'*': segment['vlan']}


def segment_vlan(segment, hostname):
    from .resource_allocation import fail
    values = segment_vlans(segment)
    if hostname not in values and '*' not in values:
        fail('予約した VLAN の機器別対応がありません。', 'ALLOCATION_CONFLICT')
    return values.get(hostname, values.get('*'))


def claims_for_host(row, hostname):
    """Do not widen independent pair claims into a single union scope."""
    if row.get('vlan_claims') is not None:
        bindings = row['vlan_policy']['devices']
        device = bindings.get(hostname)
        return {c['vlan'] for c in row['vlan_claims'] if c['mode'] == 'fabric' or device in c['members']}
    scope = row.get('vlan_scope', {'type': 'fabric'})
    return reserved_numbers(row) if scope['type'] == 'fabric' or hostname in scope['members'] else set()


def claims_for_device(row, fabric, host, device_id):
    """Use pinned physical identities across Fabrics, including policy scope updates."""
    local = fabric == row['fabric_id']
    if row.get('transit_vlan') is not None:
        if local or device_id is None or device_id in row['transit_devices'].values():
            return {row['transit_vlan']}
        return set()
    claims = row.get('vlan_resolved_claims', row.get('vlan_claims'))
    if claims is None:
        return claims_for_host(row, host) if local else set()
    if local and device_id is None:
        device_id = (row.get('vlan_policy') or {}).get('devices', {}).get(host)
    return {c['vlan'] for c in claims
            if (local and c['mode'] == 'fabric') or device_id is None or device_id in c['members']}


def normalize(raw):
    from .resource_allocation import fail, _list, _id, _text, _ranges, _within
    pools = []
    for value in _list(raw or [], 'VLAN pools', 100):
        if not isinstance(value, dict) or set(value) - {'id', 'name', 'scope', 'members', 'ranges', 'exclusions', 'roles', 'default', 'group_id'}:
            fail('VLAN プールの項目を確認してください。')
        ident = _id(value.get('id'))
        scope = value.get('scope', 'fabric')
        if ident == 'legacy' or any(p['id'] == ident for p in pools) or scope not in {'fabric', 'vpc', 'device_group'}:
            fail('VLAN プール ID・重複排除範囲を確認してください。')
        ranges = _ranges(value.get('ranges', []), 4094)
        exclusions = _ranges(value.get('exclusions', []), 4094)
        if any(not all(_within(n, ranges) for n in range(a, b + 1)) for a, b in exclusions):
            fail('VLAN の除外は親範囲内にしてください。')
        members = sorted({_id(h) for h in _list(value.get('members', []), 'メンバー', 1000)})
        if (scope == 'device_group') != bool(members):
            fail('device_group には全メンバーを指定し、他の範囲ではメンバーを空にしてください。')
        roles = sorted({_text(r, '許可ロール', 20) for r in _list(value.get('roles', ['owner', 'administrator', 'editor']), '許可ロール', 3)})
        if not roles or set(roles) - {'owner', 'administrator', 'editor'}:
            fail('VLAN プールの予約は owner／editor にのみ許可できます。')
        default = value.get('default', False)
        if type(default) is not bool:
            fail('default は boolean にしてください。')
        group = _id(value.get('group_id', ident)) if scope == 'device_group' else ''
        if default and any(p['default'] and p['scope'] == scope and p['group_id'] == group for p in pools):
            fail('同じ選択条件のデフォルトプールは一つにしてください。')
        fmt = lambda values: [str(a) if a == b else f'{a}-{b}' for a, b in values]
        pools.append(dict(id=ident, name=_text(value.get('name', ident), 'プール名'), scope=scope,
                          members=members, ranges=fmt(ranges), exclusions=fmt(exclusions), roles=roles, default=default, group_id=group))
    return pools


def legacy(settings):
    return dict(id='legacy', name='Fabric 既定', scope='fabric', members=[], roles=['owner', 'administrator', 'editor'],
                ranges=settings['vlan_ranges'], exclusions=settings['vlan_exclusions'], default=False, group_id='')


def scope_for(pool, req, obs):
    from .resource_allocation import fail
    targets = set(req['targets'])
    if pool['scope'] == 'fabric':
        return dict(type='fabric', members=[])
    if pool['scope'] == 'device_group':
        members = set(pool['members'])
        if not targets <= members:
            fail('対象機器が選択した割当グループの範囲外です。', 'ALLOCATION_COVERAGE')
        if not members <= obs['source_hosts'].get(req['fabric_id'], set()):
            fail('割当グループ全体の Config 観測が必要です。', 'ALLOCATION_COVERAGE')
        return dict(type='device_group', members=sorted(members), group_id=pool['group_id'])
    pairs = {key: sorted(group) for key, group in obs['vpc_groups'].get(req['fabric_id'], {}).items() if set(group) & targets}
    if not pairs or any(len(g) != 2 or not set(g) <= targets or k.endswith(':unresolved') for k, g in pairs.items()) or set().union(*(set(g) for g in pairs.values())) != targets:
        fail('vPC 範囲には確認済みペアの両機を選択してください。', 'ALLOCATION_COVERAGE')
    return dict(type='vpc', members=sorted(targets), pairs=pairs)


def intersects(a, b):
    return a.get('type', 'fabric') == 'fabric' or b.get('type', 'fabric') == 'fabric' or bool(set(a['members']) & set(b['members']))


def select(settings, req, obs):
    from .resource_allocation import fail
    pools = settings.get('vlan_pools', [])
    ident = req.get('vlan_pool_id')
    if not ident and pools:
        group = req.get('device_group')
        preferred = [p for p in pools if p['default'] and p['scope'] == 'device_group' and p['group_id'] == group] if group else []
        if not preferred:
            preferred = [p for p in pools if p['default'] and p['scope'] == 'vpc']
            if preferred:
                scope_for(preferred[0], req, obs)  # never silently fall back
        if not preferred:
            preferred = [p for p in pools if p['default'] and p['scope'] == 'fabric']
        if len(preferred) != 1:
            fail('VLAN の割当プール・重複排除範囲を選択してください。')
        ident = preferred[0]['id']
    pool = legacy(settings) if not ident or ident == 'legacy' else next((p for p in pools if p['id'] == ident), None)
    if not pool:
        fail('選択した VLAN プールがありません。')
    return pool, scope_for(pool, req, obs)


def used_vlans(obs, fabric, scope):
    from .resource_allocation import fail
    if scope['type'] == 'fabric':
        return set(obs['used_vlans'].get(fabric, set()))
    hosts = obs.get('host_vlans', {}).get(fabric, {})
    if not set(scope['members']) <= set(hosts):
        fail('機器別 VLAN 観測が不足しています。再収集・再解析してください。', 'ALLOCATION_COVERAGE')
    return set().union(*(set(hosts[h]) for h in scope['members']))


def authorize(settings, row, roles):
    """Trusted adapter roles; all overlapping protection rules must pass."""
    from .resource_allocation import fail, _ranges, _within
    traditional = row.get('traditional_l3')
    if traditional and not set(roles) & set(traditional['roles']):
        fail('従来型 L3VNI 用 VLAN の利用権限がありません。', 'ALLOCATION_FORBIDDEN')
    if row.get('vlan_policy'):
        from .vlan_policy import numbers
        policy = row['vlan_policy']['spec']
        used = reserved_numbers(row)
        for pool in policy['pools'].values():
            if used & (numbers(pool['ranges']) - numbers(pool['exclusions'])) and not set(roles) & set(pool['roles']):
                fail('予約した VLAN 範囲の利用権限がありません。', 'ALLOCATION_FORBIDDEN')
        return
    selected = row.get('vlan_pool')
    if selected and not set(roles) & set(selected['roles']):
        fail('選択した VLAN プールの利用権限がありません。', 'ALLOCATION_FORBIDDEN')
    numbers = reserved_numbers(row)
    scope = row.get('vlan_scope', {'type': 'fabric'})
    for pool in settings.get('vlan_pools', []):
        protection = dict(type='device_group' if pool['scope'] == 'device_group' else 'fabric', members=pool['members'])
        if intersects(scope, protection) and any(_within(n, _ranges(pool['ranges'], 4094)) and not _within(n, _ranges(pool['exclusions'], 4094)) for n in numbers):
            if not set(roles) & set(pool['roles']):
                fail('重なる保護 VLAN 範囲の利用権限がありません。別プールからの迂回はできません。', 'ALLOCATION_FORBIDDEN')


def protect(previous, settings, rows, fabric, observed=None):
    from .resource_allocation import fail
    old = (previous or {}).get('vlan_pools', [])
    new = settings.get('vlan_pools', [])
    for row in rows:
        if row['fabric_id'] != fabric or not row.get('vlan_pool'):
            continue
        pool = row['vlan_pool']
        current = legacy(settings) if pool['id'] == 'legacy' else next((p for p in new if p['id'] == pool['id']), None)
        if current != pool:
            fail('有効な予約がある VLAN プールの設定・範囲・IAM は変更できません。未使用予約の解除または移行が必要です。', 'ALLOCATION_CONFLICT')
    from .resource_allocation import _observation, _ranges, _within
    for pool in old:
        if pool in new:
            continue
        if not observed:
            fail('既存 VLAN プール変更には全 Project の Config 観測が必要です。', 'ALLOCATION_COVERAGE')
        obs = _observation(observed)
        scope = dict(type='device_group' if pool['scope'] == 'device_group' else 'fabric', members=pool['members'])
        if any(_within(n, _ranges(pool['ranges'], 4094)) and not _within(n, _ranges(pool['exclusions'], 4094)) for n in used_vlans(obs, fabric, scope)):
            fail('観測済み VLAN があるプールの変更・削除は保留します。移行方針を確認してください。', 'ALLOCATION_CONFLICT')
    # Frozen member snapshots cannot silently follow edited inventory groups.
    # Newly added protection rules still apply to existing rows at execution.
    return deepcopy(new)


def validate_traditional_occupancy(policy, owned_vlans, requested, observation):
    from .resource_allocation import fail
    from .vlan_policy import numbers

    fabric = policy["fabric"]
    if not requested <= numbers(policy["spec"]["traditional_l3"]["ranges"]):
        fail("追加配置の VLAN が従来型 L3VNI 用の範囲外です。", "ALLOCATION_CONFLICT")
    host_vlans = observation["host_vlans"].get(fabric, {})
    devices = set(policy["devices"])
    if devices != observation["source_hosts"].get(fabric) or devices != host_vlans.keys():
        fail("全 Fabric 機器の VLAN 占有の観測が必要です。", "ALLOCATION_COVERAGE")
    for host, occupied in host_vlans.items():
        expected = requested.intersection({owned_vlans.get(host)})
        if requested.intersection(occupied) != expected:
            fail("既存 L3VNI の配置と観測 VLAN の占有が一致しません。", "ALLOCATION_CONFLICT")


def validate_reserved_scope(state, row, observed):
    from .resource_allocation import _observation, effective_settings, fail
    if row.get('traditional_l3'):
        current = state.get('vlan_policies', {}).get(row['fabric_id'], {})
        if current.get('spec', {}).get('traditional_l3') != row['traditional_l3']:
            fail('従来型 L3VNI の予約時の利用範囲・権限を確認してください。', 'ALLOCATION_CONFLICT')
        if row.get('transit_vlan') is not None and (
            current.get('hash') != row.get('traditional_policy_hash')
            or not isinstance(observed, dict)
            or observed.get('inventory_revision') != current.get('inventory_revision')
        ):
            fail('新規 transit VLAN の方針・機器台帳の世代が変わりました。', 'ALLOCATION_STALE')
        obs = _observation(observed)
        validate_traditional_occupancy(current, row.get("existing_l3_vlans", {}), reserved_numbers(row), obs)
        from .desired_extension import require_complete_pairs
        require_complete_pairs(row["request"]["targets"], obs["vpc_groups"].get(row["fabric_id"], {}))
    if row.get('vlan_policy'):
        from .vlan_policy import digest, resolve_units
        policy = state.get('vlan_policies', {}).get(row['fabric_id'])
        if policy != row['vlan_policy'] or digest({k:v for k,v in policy.items() if k != 'hash'}) != policy['hash']:
            fail('予約した VLAN 割当方針の固定版が一致しません。', 'ALLOCATION_CONFLICT')
        obs = _observation(observed)
        ids = policy['devices']
        pairs = obs['vpc_groups'].get(row['fabric_id'], {})
        if any(not set(hs) <= ids.keys() for hs in pairs.values()):
            fail('vPC ペアと公開機器 ID が一致しません。', 'ALLOCATION_COVERAGE')
        units = resolve_units(policy, targets=[ids[h] for h in row.get('vlan_targets', row['request']['targets'])],
                              pairs={k:[ids[h] for h in hs] for k,hs in pairs.items()}, **{k:v for k,v in row['selection'].items() if k not in {'fixed','vnis'}})
        pinned = {c['id']: (c['members'], c['targets']) for c in row.get('vlan_resolved_claims', row['vlan_claims'])}
        if pinned != {u['id']: (u['members'], u['targets']) for u in units}:
            fail('予約後に VLAN の確保範囲が変わりました。再確認してください。', 'ALLOCATION_CONFLICT')
        if row.get('submission_ref'):
            entry = state.get('allocation_submissions', {}).get(row['submission_ref'])
            if not entry or entry['state'] != 'submitted':
                fail('申請と予約の関連確定が完了していません。', 'ALLOCATION_STATE')
        return
    pool = row.get('vlan_pool')
    if not pool:
        return
    settings = effective_settings(state, row['fabric_id'])
    current = legacy(settings) if pool['id'] == 'legacy' else next((p for p in settings.get('vlan_pools', []) if p['id'] == pool['id']), None)
    if current != pool or scope_for(pool, row['request'], _observation(observed)) != row['vlan_scope']:
        fail('予約後にプールまたは vPC の構成が変わっています。予約と計画を見直してください。', 'ALLOCATION_CONFLICT')


def web_permitted(jobs, db, actor, payload):
    """Called again on admission and worker checkpoints with current grants."""
    from .resource_allocation import ResourceAllocation, AllocationError, effective_settings
    from .webui.iam import roles_for
    binding = payload.get('allocation') or ({'id': payload['desired_allocation_id']} if payload.get('desired_allocation_id') else None)
    if not binding:
        return True
    service = ResourceAllocation(payload['project_root'])
    state = service.snapshot()
    try:
        row = service._row(state, binding['id'])
        scopes, grants = jobs.iam._graph(db, actor)
        roles = roles_for(scopes, grants, payload['scope_id'])
        authorize(effective_settings(state, row['fabric_id']), row, roles)
        return True
    except AllocationError:
        return False
