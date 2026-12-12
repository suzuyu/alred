"""Read-only, authorized collection command preview using the CLI resolver."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile

import yaml

from ..health.profile import resolve_profiles
from ..health.role_commands import build_role_command_groups, add_extra_commands, extra_show_commands
from ..health.roles import load_role_config, resolve_role_policy, RoleResolutionError
from .config import WebUIError


def validate_extra(values):
    try:
        return extra_show_commands(values)
    except RoleResolutionError as exc:
        raise WebUIError('WEBUI_COLLECTION_INPUT', str(exc), 422) from exc


def fixed_metadata(payload):
    source = payload.get('cli_import')
    if source:
        definitions = source.get('definitions', {})
        roles = yaml.safe_load(definitions['roles']) if 'roles' in definitions else {'schema_version': 1, 'role_detection': {}}
        extras = source['context']['spec']['collection'].get('extra_show_commands', [])
        return roles, extras
    return (payload.get('roles_definition', {'schema_version': 1, 'role_detection': {}}),
            payload.get('extra_show_commands', []))


def command_plan(definitions, rows, profiles, extras):
    from ..cli import resolve_show_commands_for_host
    if any(row['device_type'] not in {'nxos', 'eos'} for row in rows):
        raise WebUIError('WEBUI_COLLECTION_INPUT', 'NX-OS／EOS 機器を選択してください。', 422)
    effective = resolve_profiles(profiles, change_id='command-preview',
                                 resolved_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
                                 timezone='UTC')['spec']['resolved']['effective']
    if not any(effective['spec'].get('collectors', {}).get(row['device_type'], {}).get('commands') for row in rows):
        raise WebUIError('WEBUI_COLLECTION_INPUT', '選択した OS に適用できる profile がありません。NX-OS／EOS に対応する baseline を選択してください。', 422)
    with tempfile.TemporaryDirectory(prefix='alred-command-plan-') as folder:
        path = Path(folder) / 'roles.yaml'
        path.write_text(yaml.safe_dump(definitions), encoding='utf-8')
        config, source = load_role_config(path)
        roles = resolve_role_policy(config, [r['hostname'] for r in rows],
                                    change_id='command-preview', resolved_at='2000-01-01T00:00:00Z',
                                    timezone='UTC', source_path=source)['spec']['devices']
    try:
        groups = add_extra_commands(build_role_command_groups(effective, config), extras)
    except RoleResolutionError as exc:
        raise WebUIError('WEBUI_COLLECTION_INPUT', str(exc), 422) from exc
    items = []
    for row in rows:
        commands = list(dict.fromkeys(['show lldp neighbors detail', 'show running-config',
                                      *resolve_show_commands_for_host(row, groups, config['role_detection'])]))
        policy = roles[row['hostname']]
        items.append(dict(hostname=row['hostname'], role=policy['topology_role'],
                          functions=sorted(policy['functions']), commands=commands))
    return dict(items=items, legacy=config['schema_version'] == 1,
                extra_show_commands=validate_extra(extras))


def preview(inventory, jobs, token, project, body):
    from .health_observation import select
    from .device_collection import DeviceCollection
    from .health_followup import load_before
    extras = validate_extra(body.extra_show_commands)
    visible = inventory.read(token, project, body.scope_id)
    if body.before_job:
        _, fixed, _ = load_before(DeviceCollection(inventory, jobs), token, project,
                                  body.scope_id, body.before_job, visible['current'])
        rows, profiles = fixed['rows'], fixed['profiles']
        definitions, extras = fixed_metadata(fixed)
    else:
        observation = select(inventory, jobs, token, project, body.scope_id,
                             body.targets, body.profiles, body.observation)
        if observation['inventory_revision'] != visible['current']:
            raise WebUIError('WEBUI_CONFLICT', '台帳が変更されています。再取得してください。', 409)
        rows = [r for r in visible['rows'] if r['hostname'] in observation['targets']]
        profiles = body.profiles
        with jobs.store.transaction() as db:
            jobs.access(db, token)
            _, service = inventory.registered(db, project)
            state = service.inspect()
        if state['current'] != visible['current'] or state['pending']:
            raise WebUIError('WEBUI_CONFLICT', '台帳が変更されています。再取得してください。', 409)
        definitions = state['plan']['definitions']['roles']
    return command_plan(definitions, rows, profiles, extras)
