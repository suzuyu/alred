"""Pure profile-dependent observation selection; no connection or filesystem access."""
from datetime import datetime, timezone


def validate_relations(value, hosts=None):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'reviewed_at', 'max_age_hours', 'devices'}
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or type(value['max_age_hours']) is not int or not 1 <= value['max_age_hours'] <= 8760
            or not isinstance(value['devices'], dict) or len(value['devices']) > 1000):
        raise ValueError('観測関係の schema・有効期間・機器数を確認してください。')
    if not isinstance(value['reviewed_at'], str):
        raise ValueError('確認日時は timezone 付きの文字列にしてください。')
    date = datetime.fromisoformat(value['reviewed_at'].replace('Z', '+00:00'))
    if date.tzinfo is None:
        raise ValueError('確認日時には timezone が必要です。')
    known = set(hosts) if hosts is not None else None
    for name, item in value['devices'].items():
        if (not isinstance(name, str) or not name or not isinstance(item, dict)
                or set(item) != {'origin', 'services', 'peers', 'route_reflectors'}
                or not isinstance(item['origin'], str) or not item['origin'] or len(item['origin']) > 128):
            raise ValueError('観測機器の origin と関係を確認してください。')
        for field in ('services', 'peers', 'route_reflectors'):
            values = item[field]
            if (not isinstance(values, list) or len(values) > 1000
                    or any(not isinstance(v, str) or not v or len(v) > 253 for v in values)
                    or len(set(values)) != len(values)):
                raise ValueError('観測関係は重複のない名前の一覧にしてください。')
        if name in item['peers'] or name in item['route_reflectors']:
            raise ValueError('自分自身は対向機器に指定できません。')
        if known is not None and ({name, *item['peers'], *item['route_reflectors']} - known):
            raise ValueError('観測関係には公開台帳の機器を指定してください。')
    return value


def resolve(rows, roles, relations, base, profiles, *, auto=True, mode='related', extra=(), excluded=(), now=None, resolved_facts=None):
    """Resolve only authorized candidates supplied by the adapter, without leaking absent names."""
    known = {r['hostname']: r for r in rows}
    base = set(base)
    if not base <= known.keys() or not set(extra) <= known.keys() or not set(excluded) <= known.keys():
        raise ValueError('選択範囲の許可された機器を指定してください。')
    selected = base | set(extra)
    reasons = {h: ['診断対象' if h in base else '手動追加'] for h in selected}
    warnings, needs, candidates = set(), [], set()
    fabrics = {f for h in base for f in known[h]['fabric_ids']}
    allowed = {h for h, r in known.items() if r['device_type'] in {'nxos', 'eos'} and fabrics.intersection(r['fabric_ids'])}
    if not selected <= allowed:
        raise ValueError('診断対象と同じ Fabric の NX-OS／EOS を指定してください。')
    def same(a, b):
        return b in allowed and bool(set(known[a]['fabric_ids']) & set(known[b]['fabric_ids']))
    def required(h, fn):
        return known[h]['device_type'] == 'nxos' and roles.get(h, {}).get('functions', {}).get(fn, {}).get('expectation') == 'required'
    def add(h, reason):
        if h not in base and h in excluded:
            return
        if auto:
            selected.add(h)
            reasons.setdefault(h, []).append(reason)
    if mode == 'full' and auto:
        for h in sorted(allowed):
            add(h, 'Fabric 全体の確認')
    if 'nxos-overlay' in profiles and base:
        fresh = False
        if relations:
            stamp = datetime.fromisoformat(relations['reviewed_at'].replace('Z', '+00:00'))
            age = ((now or datetime.now(timezone.utc)) - stamp).total_seconds()
            fresh = 0 <= age <= relations['max_age_hours'] * 3600
        if resolved_facts is not None:
            fresh = bool(resolved_facts)
        facts = (resolved_facts if resolved_facts is not None else relations['devices']) if fresh else {}
        # RR collection scope comes from the published function, independent of Config.
        overlay_fabrics = {f for h in selected
                           if required(h, 'vtep') or required(h, 'evpn-route-reflector')
                           for f in known[h]['fabric_ids']}
        for fabric in sorted(overlay_fabrics):
            rrs = {h for h in allowed if fabric in known[h]['fabric_ids'] and required(h, 'evpn-route-reflector')}
            if not rrs:
                warnings.add('対象 Fabric に収集可能な EVPN RR function がありません。公開定義・権限を確認してください。')
            for rr in sorted(rrs):
                candidates.add(rr)
                needs.append(('関連 EVPN RR', {rr}))
                add(rr, '同じ Fabric の EVPN RR function')
        pending, seen = list(sorted(selected)), set()
        while pending:
            h = pending.pop(0)
            if h in seen or known[h]['device_type'] != 'nxos':
                continue
            seen.add(h)
            if not required(h, 'vtep'):
                policy = roles.get(h, {})
                functions = policy.get('functions', {})
                role = policy.get('topology_role')
                if required(h, 'evpn-route-reflector'):
                    continue
                expected = ('vtep' if role in {'leaf', 'border-gateway'} else
                            'evpn-route-reflector' if role in {'spine', 'super-spine'} else None)
                if policy.get('status') != 'resolved':
                    warnings.add(f'{h}: role が未確定のため Overlay 観測対象を判断できません。公開 roles 定義を確認してください。')
                elif expected and expected not in functions:
                    warnings.add(f'{h}: 公開 role {role} に {expected} function が未定義です。必要な機能・期待値を roles の定義で確認して台帳へ公開してください。')
                elif {'vtep', 'evpn-route-reflector'}.intersection(functions):
                    warnings.add(f'{h}: Overlay function が optional／forbidden のため自動補完の起点にしません。期待値と設定証跡を確認し、必要な観測機器を手動追加してください。')
                continue
            item = facts.get(h, {})
            if not item.get('origin'):
                warnings.add(f'{h}: 別 origin の確認情報がありません。保存済み Config または明示定義で確認してください。')
            if item.get('peers') is None:
                warnings.add(f'{h}: 冗長 peer が未確認です。必要な対向機器を追加してください。')
            for other in item.get('peers') or []:
                if not same(h, other) or not required(other, 'vtep'):
                    warnings.add(f'{h}: 冗長 peer を許可範囲・function 定義から解決できません。')
                    continue
                needs.append((f'{h}: 冗長 peer', {other}))
                candidates.add(other)
                add(other, f'{h} の冗長 peer')
            if h in base and required(h, 'vtep'):
                if not item.get('services'):
                    warnings.add(f'{h}: サービスの一致が未確認です。対象 VNI／VRF の対向 VTEP を確認してください。')
                requirements = []
                if 'rt_services' in item:
                    for service in item['rt_services']:
                        for direction, opposite in [('import_rts', 'export_rts'), ('export_rts', 'import_rts')]:
                            if not service[direction]:
                                continue
                            eligible = {other for other, fact in facts.items()
                                        if same(h, other) and required(other, 'vtep') and item.get('origin')
                                        and fact.get('origin') and fact['origin'] != item['origin']
                                        and any(remote['af'] == service['af'] and set(service[direction]) & set(remote[opposite])
                                                for remote in fact.get('rt_services', []))}
                            requirements.append((f"{service['af']} RT {direction.removesuffix('_rts')}", eligible))
                else:
                    for service in item.get('services', []):
                        eligible = {other for other, fact in facts.items()
                                    if same(h, other) and required(other, 'vtep') and item.get('origin')
                                    and fact.get('origin') and fact['origin'] != item['origin']
                                    and service in fact['services']}
                        requirements.append((f'サービス {service}', eligible))
                for label, eligible in requirements:
                    candidates.update(eligible)
                    needs.append((f'{h}: {label} の別 origin VTEP', eligible))
                    choices = sorted(eligible & selected) or sorted(eligible - set(excluded))
                    if choices:
                        add(choices[0], f'{h} の {label} の別 origin VTEP')
            pending.extend(sorted(selected - seen))
        for reason, eligible in needs:
            if not eligible & selected:
                warnings.add(reason + ' が未選択、または候補不明です。')
        if any(roles.get(h, {}).get('status') != 'resolved' for h in selected):
            warnings.add('role/function が未確定の機器があります。roles.yaml の schema_version: 2 と公開台帳を確認してください。')
    if mode == 'full' and allowed - selected:
        warnings.add('Fabric 全体の確認範囲に未選択の機器があります。')
    if len(selected) > 1000:
        raise ValueError('正常性確認対象は 1 回 1,000 台以下にしてください。')
    suggestions = []
    if 'nxos-overlay' in profiles:
        for h in sorted(allowed - base):
            if known[h]['device_type'] != 'nxos':
                continue
            functions = roles.get(h, {}).get('functions', {})
            role = roles.get(h, {}).get('topology_role') or known[h].get('role')
            for fn, role_names, label in [('vtep', {'leaf', 'bgw', 'border-leaf'}, 'VTEP／冗長 peer 候補'),
                                         ('evpn-route-reflector', {'spine', 'super-spine', 'rs'}, 'EVPN RR 候補')]:
                expectation = functions.get(fn, {}).get('expectation')
                if expectation == 'required' or (expectation not in {'forbidden'} and role in role_names):
                    suggestions.append(dict(hostname=h, reason=label, verified=h in candidates))
    return dict(targets=sorted(selected), base=sorted(base), suggestions=suggestions,
                items=[dict(hostname=h, role=roles.get(h, {}).get('topology_role'),
                            functions=roles.get(h, {}).get('functions', {}),
                            reasons=sorted(set(reasons.get(h, ['手動追加']))), automatic=h not in base | set(extra)) for h in sorted(selected)],
                candidates=sorted(candidates), available=sorted(allowed), warnings=sorted(warnings), complete=not warnings)
