"""Authorized observation adapter. Reading candidates never connects to a device."""
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ..health.observation import resolve, validate_relations
from ..health.observation_defaults import RULE_VERSION, derive
from ..health.roles import load_role_config, resolve_role_policy
from ..project import yml
from .config import WebUIError
from .iam import roles_for, ancestors
from .role_policy import permits


def select(inventory, jobs, token, project, scope, targets, profiles, options, *, inspection=False):
    from .definition_editor import regular, parse, source_lock
    visible = inventory.read(token, project, scope)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        scopes, grants = jobs.iam._graph(db, actor['user_id'])
        bindings = inventory.bindings(db, project)
        _, service = inventory.registered(db, project)
        if scope not in scopes or scopes[scope]['kind'] == 'dci':
            raise WebUIError('WEBUI_OFFLINE_INPUT', '正常性確認対象は Fabric の範囲で指定してください。', 422)
        rows = []
        for row in visible['rows']:
            possible = [bindings.get(('fabric', fid)) for fid in row['fabric_ids']] + [project]
            if any(s in scopes and scope in ancestors(scopes, s)
                   and all(permits(db, project, roles_for(scopes, grants, s), p) for p in ('collect', 'secret_read')) for s in possible):
                rows.append(row)
        state = service.inspect()
    if not state.get('plan') or state['current'] != visible['current'] or state['pending']:
        raise WebUIError('WEBUI_CONFLICT', '公開台帳が変更されています。再確認してください。', 409)
    if not set(targets) <= {r['hostname'] for r in rows}:
        raise WebUIError('WEBUI_IAM_FORBIDDEN', '対象機器の収集権限と機密情報閲覧権限が必要です。', 403)
    definitions = state['plan']['definitions']['roles']
    # Reuse the existing role resolver and its schema checks, with a bounded temporary source.
    with tempfile.TemporaryDirectory(prefix='alred-observation-') as folder:
        path = Path(folder) / 'roles.yaml'
        path.write_text(yml(definitions))
        config, path = load_role_config(path)
        roles = resolve_role_policy(config, [r['hostname'] for r in rows], change_id='observation',
                                    resolved_at='2000-01-01T00:00:00Z', timezone='UTC', source_path=path)['spec']['devices']
    path = service.path('settings/health-observation.yaml')
    raw = None
    if 'nxos-overlay' in profiles:
        with source_lock(jobs.store, path):
            raw = regular(path)
    try:
        relations = validate_relations(parse(raw)) if raw is not None else None
        facts, provenance, diagnostics = {}, {}, {}
        if 'nxos-overlay' in profiles:
            from .observation_evidence import saved_configs
            base_fabrics = {f for r in rows if r['hostname'] in targets for f in r['fabric_ids']}
            eligible = [r for r in rows if base_fabrics.intersection(r['fabric_ids']) and r['device_type'] == 'nxos']
            if state['plan'].get('device_registry') is not None:
                from .collection_catalog import saved_configs as catalog_configs
                configs, provenance = catalog_configs(service, eligible, diagnostics)
            else:
                # Existing Projects are not silently assigned new identities.
                configs, provenance = saved_configs(jobs, token, project, eligible, diagnostics)
            for fabric in sorted(base_fabrics):
                members = {r['hostname'] for r in eligible if fabric in r['fabric_ids']}
                facts.update(derive({h: c for h, c in configs.items() if h in members}, diagnostics))
            if relations:
                stamp = datetime.fromisoformat(relations['reviewed_at'].replace('Z', '+00:00'))
                age = (datetime.now(timezone.utc) - stamp).total_seconds()
                if 0 <= age <= relations['max_age_hours'] * 3600:
                    facts.update(relations['devices'])
                    for h in relations['devices']:
                        diagnostics.pop(h, None)
                else:
                    for h in relations['devices']:
                        facts.pop(h, None)
        result = resolve(rows, roles, relations, targets, profiles, auto=options.auto,
                         mode=options.mode, extra=options.extra, excluded=options.excluded,
                         resolved_facts=facts)
    except (ValueError, TypeError, AttributeError) as exc:
        raise WebUIError('WEBUI_OBSERVATION_INVALID', '正常性確認対象・観測関係の形式または許可範囲を確認してください。', 422) from exc
    selected_vteps = {h for h in result['targets'] if roles.get(h, {}).get('functions', {}).get('vtep', {}).get('expectation') == 'required'}
    result['diagnostics'] = {h: v for h, v in diagnostics.items() if h in selected_vteps}
    for h, issues in result['diagnostics'].items():
        result['warnings'] = [w for w in result['warnings'] if w != f'{h}: サービスの一致が未確認です。対象 VNI／VRF の対向 VTEP を確認してください。']
        if any(issue['code'] == 'VTEP_ADDRESS_UNRESOLVED' for issue in issues):
            result['warnings'] = [w for w in result['warnings'] if w not in {
                f'{h}: 冗長 peer が未確認です。必要な対向機器を追加してください。',
                f'{h}: 別 origin の確認情報がありません。保存済み Config または明示定義で確認してください。'}]
        for issue in issues:
            result['warnings'].append(f"{h}: {issue['cause']} 対処：{issue['action']} [{issue['code']}]")
    result['warnings'] = sorted(set(result['warnings']))
    result['complete'] = not result['warnings']
    result['inventory_revision'] = visible['current']
    result['role_source'] = f"definitions/{visible['current']}/roles.yaml"
    result['role_policy_sha256'] = hashlib.sha256(yml(definitions).encode()).hexdigest()
    result['source'] = 'settings/health-observation.yaml' if raw else ('標準ルール + Project 共通 Config' if state['plan'].get('device_registry') is not None else '標準ルール + 保存済み Web 収集 Config（旧台帳）')
    result['rule_version'] = RULE_VERSION
    result['config_sources'] = {h: v for h, v in provenance.items() if h in result['targets']}
    result['derived_hosts'] = sorted(h for h in facts if h in result['targets'] and not (relations and h in relations['devices']))
    result['source_sha256'] = hashlib.sha256(raw).hexdigest() if raw else None
    result['reviewed_at'] = relations['reviewed_at'] if relations else None
    result['options'] = options.model_dump()
    if inspection:
        from .inspection_maintenance import effective, history, now, target_ids
        with jobs.store.transaction() as db:
            skipped = effective(history(db, project), state["current"],
                                target_ids(state, result["targets"]), now())["skipped"]
        if skipped:
            result["inspection_skipped"] = skipped
    signature = dict(result=result, current=visible['current'], roles=roles, profiles=sorted(profiles))
    result['revision'] = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return result
