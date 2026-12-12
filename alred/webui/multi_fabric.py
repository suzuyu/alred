"""One authorized job with independent Fabric Health operations and immutable inputs."""
import json
from pathlib import Path

from .config import WebUIError, private_directory
from .large_files import FileSource
from ..fabric_collection import sequential
from ..inventory_export import write_export


def child(payload, group):
    value = dict(payload, fabric_groups=[], rows=group['rows'], shared_fabric_id=group['id'], known_hosts_selection_rows=payload['rows'])
    if payload.get("inspection_maintenance", {}).get("windows"):
        hosts = {r["hostname"] for r in group["rows"]}
        skipped = {h for h, fabrics in payload.get("inspection_skipped_fabrics", {}).items() if group["id"] in fabrics}
        windows = []
        for window in payload["inspection_maintenance"]["windows"]:
            links = [link for link in window["links"] if link["host"] in hosts]
            if links or window.get("skipped_host") in skipped:
                windows.append(dict(window, links=links))
        value["inspection_maintenance"] = dict(windows=windows, skipped=sorted(skipped))
    if payload.get('before_ref'):
        value['before_ref'] = payload['before_ref']['fabrics'][group['id']]
        prefix = 'fabrics/' + group['id'] + '/'
        value['seed_hashes'] = {name[len(prefix):]: digest for name, digest in payload['seed_hashes'].items() if name.startswith(prefix)}
    return value


def execution_inputs(folder, payload):
    from .offline_analysis import execution_inputs as single_inputs
    definitions, commands = {}, []
    for group in payload['fabric_groups']:
        argv, data = single_inputs(folder / 'fabrics' / group['id'], child(payload, group))
        # The preview writes definitions underneath its inputs directory.
        # Child hosts and policies are referenced there until materialized by the worker.
        for name, raw in data.items():
            definitions['fabrics/' + group['id'] + '/' + name] = raw
        prefix = str(folder / 'fabrics' / group['id'] / 'inputs')
        for index, arg in enumerate(argv):
            if arg.startswith(prefix + '/'):
                argv[index] = str(folder / 'inputs/fabrics' / group['id'] / arg[len(prefix)+1:])
        commands.append(dict(id=group['id'], argv=argv))
        definitions['fabrics/' + group['id'] + '/ssh_known_hosts'] = (folder / 'inputs/ssh_known_hosts').read_bytes() if (folder / 'inputs/ssh_known_hosts').is_file() else b''
    definitions['batch.json'] = json.dumps(dict(schema_version=1, project_dir=payload['project_root'], inventory_revision=payload['state']['current'], policy=payload['execution_policy'], fabrics=commands)).encode()
    return ['health-check', 'batch', '--manifest', str(folder / 'inputs/batch.json')], definitions


def prepare_children(folder, payload, *, preview=False):
    from .health_followup import clone_before
    for group in payload['fabric_groups']:
        target = folder / 'fabrics' / group['id']
        private_directory(target)
        private_directory(target / 'inputs')
        current = child(payload, group)
        known = folder / 'inputs/ssh_known_hosts'
        if known.exists():
            from .offline_analysis import checked_bytes, sha
            def ensure(path):
                raw = known.read_bytes()
                if path.exists():
                    checked_bytes(path, sha(raw))
                else:
                    write_export(path, raw)
            ensure(target / 'inputs/ssh_known_hosts')
            if preview:
                ensure(folder / 'inputs/fabrics' / group['id'] / 'ssh_known_hosts')
        if payload.get('before_ref'):
            for name, digest in current['seed_hashes'].items():
                source = folder / 'inputs/before-seed/fabrics' / group['id'] / name
                destination = target / 'inputs/before-seed' / name
                destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if not destination.exists():
                    FileSource(source, digest, source.stat().st_size).copy(destination)
            if preview:
                clone_before(target, current, 'operations', reuse=True)


def execute(folder, payload, check, credentials):
    from .offline_analysis import execute as single_execute, publish, format_cli
    from ..collection_control import emit
    prepare_children(folder, payload)
    def run(group):
        emit(check, phase='collecting')
        current = child(payload, group)
        try:
            result, _ = single_execute(folder / 'fabrics' / group['id'], current, check, credentials, archive=False)
        except WebUIError as exc:
            if exc.code not in {'WEBUI_COLLECTION_FAILED', 'WEBUI_OFFLINE_VALIDATION'}:
                raise
            return dict(id=group['id'], name=group['name'], state='failed', error=exc.code)
        manifest = json.loads((folder / 'fabrics' / group['id'] / 'artifacts.json').read_text())
        return dict(id=group['id'], name=group['name'], state='succeeded', result_path='fabrics/' + group['id'] + '/' + manifest['result_path'], result=result)
    results = sequential(payload['fabric_groups'], run, check)
    succeeded = sum(r['state'] == 'succeeded' for r in results)
    summary = dict(assessment='FABRIC別', counts={}, fabric_succeeded=succeeded, fabric_failed=len(results)-succeeded)
    summary['catalog'] = {
        **{key: sum(r.get('result', {}).get('catalog', {}).get(key, 0) for r in results)
           for key in ('registered', 'logs_registered', 'git_saved')},
        'warnings': [dict(w, fabric_id=r['id']) for r in results
                     for w in r.get('result', {}).get('catalog', {}).get('warnings', [])],
    }
    write_export(folder / 'batch-result.json', json.dumps(dict(**summary, fabrics=results), ensure_ascii=False).encode())
    argv, definitions = execution_inputs(folder, payload)
    # Before replay uses new change IDs; after clones have already been prepared separately.
    manifest = json.loads(definitions['batch.json'])
    for entry in manifest['fabrics']:
        words = entry['argv']
        if payload['purpose'] == 'after':
            at = words.index('--operations-root') + 1
            words[at] = str(folder / 'fabrics' / entry['id'] / 'operations-cli')
        else:
            words[words.index('--change-id') + 1] += '-CLI'
    definitions['batch.json'] = json.dumps(manifest).encode()
    for name, raw in definitions.items():
        path = folder / 'inputs' / name
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        write_export(path, raw)
    return publish(folder, payload, check, 'batch-result.json', format_cli(Path(payload['cli_cwd']), argv), summary, fabric_results=results)


def views(manifest, purpose):
    from .offline_analysis import health_views
    return [dict(id=item['id'], name=item['name'], state=item['state'], error=item.get('error'),
                 data=dict(result=item['result']['assessment'], counts=item['result']['counts'], maintenance=item['result'].get('maintenance')) if item['state'] == 'succeeded' else None,
                 health_views=health_views(dict(manifest, result_path=item['result_path']), purpose) if item['state'] == 'succeeded' else None)
            for item in manifest['fabric_results']]


def load_before(folder, fixed, manifest, manifest_hash, row):
    import yaml
    from .offline_analysis import invalid, checked_bytes
    from .large_files import MAX_MANIFEST
    from .store import iso
    records, seed = {}, {}
    for item in manifest['fabric_results']:
        expected = next((len(g['rows']) for g in fixed['fabric_groups'] if g['id'] == item['id']), None)
        if item['state'] != 'succeeded' or (item['result'].get('collection') or {}).get('collected') != expected:
            invalid('一部失敗の一括 before は比較元にできません。全 Fabric の before を再取得してください。', 409)
        fid = item['id']
        prefix = f'fabrics/{fid}/'
        for entry in manifest['files']:
            if not entry['path'].startswith(prefix + 'operations/'):
                continue
            path = Path(entry['path'])
            if path.is_absolute() or '..' in path.parts or any((folder / part).is_symlink() for part in [path, *path.parents]):
                invalid('比較元の成果物 path が不正です。', 409)
            from .artifact_sources import path_for
            seed[entry['path']] = FileSource(path_for(folder, entry), entry['sha256'], entry['size']).verify()
        result_path = item['result_path']
        if result_path not in seed or not result_path.endswith('/health/before/health-result.json'):
            invalid('Fabric の before を確定できません。', 409)
        operation = str(Path(result_path).parents[2])
        def read(name):
            ref = seed[name]
            return checked_bytes(ref.path, ref.sha256, MAX_MANIFEST)
        snapshot = json.loads(read(operation + '/health/before/snapshot.json'))
        metadata = yaml.safe_load(read(operation + '/metadata.yaml'))
        if metadata['metadata']['change_id'] != snapshot['change_id'] or metadata['spec']['purpose'] != 'change' or snapshot['phase'] != 'before':
            invalid('Fabric の before 固定条件が一致しません。', 409)
        records[fid] = dict(change_id=snapshot['change_id'], operation=operation[len(prefix):], name=item['name'])
    if set(records) != {g['id'] for g in fixed['fabric_groups']}:
        invalid('比較元の Fabric 集合が一致しません。', 409)
    descriptor = dict(input_source='device', id=row['id'], completed_at=iso(row['updated']), expires_at=iso(row['expires_at']),
                      workers=fixed['workers'], ssh_port=fixed['ssh_port'], hosts=[r['hostname'] for r in fixed['rows']],
                      profiles=fixed['profiles'], before_prefix=fixed['before_prefix'], assessment='Fabric 別',
                      artifacts_sha256=manifest_hash, fabrics=records)
    return descriptor, fixed, seed
