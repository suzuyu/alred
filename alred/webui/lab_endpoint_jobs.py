"""Bounded offline jobs for immutable Lab endpoint generations."""
import json
from pathlib import Path
import secrets
import shlex

from ..collection_catalog import encoded, sha
from ..lab_endpoint_candidates import catalog
from ..lab_endpoint_csv import prepare, read_csv
from ..lab_project_diff import read_generation, compare
from ..lab_endpoint_generation import create
from ..project import Project
from .audit_usage import require_capacity
from .config import atomic_private, private_directory, read_private
from .lab_projects import fail


def submit(service, token, project, body):
    jobs, store = service.jobs, service.store
    with store.transaction() as db:
        service.authorize(db, token, project)
    fingerprint = sha(encoded(body.model_dump(exclude={'request_key'})))
    with store.transaction() as db:
        actor, scope, backend, state = service.authorize(db, token, project)
        jobs.iam._revision(scope, body.revision)
        from ..lab_bundle_endpoints import execution_path
        execution_directory = execution_path(body.execution_directory)
        previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?',
                              (actor['user_id'], project, body.request_key)).fetchone()
        if previous:
            if previous['request_hash'] != fingerprint:
                fail('同じ受付キーで追加定義が変更されています。')
            return jobs.public(previous)
        if (db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100
                or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10):
            fail('待機ジョブの上限です。', 429)
        from .virtual_lab import generation_origin
        origin = generation_origin(service, db, actor, project, backend, body.lab_id, body.generation_id)
        generation = read_generation(backend, body.lab_id, body.generation_id)
        if generation['state'].get('endpoint_intent') and not body.replace_endpoints:
            fail('既存追加定義の置換・削除を確認してください。')
        context = catalog(backend, body.lab_id, body.generation_id)
        validated = prepare(context, read_csv(body.linux_csv), read_csv(body.kind_cluster_csv, kind=True))
        from ..lab_images import profile
        images = profile(body.image_profile, [v['hostname'] for v in read_csv(body.linux_csv)],
                         {v['cluster'] for v in read_csv(body.kind_cluster_csv, kind=True)})
        validated['csv']['images'] = json.dumps(images)
        size = sum(v['size'] for v in generation['source']['files'].values()) + sum(v['size'] for v in generation['state']['files'].values())
        require_capacity(store, path=backend.root, additional_bytes=size + 64 * 1024**2)
        ident = secrets.token_hex(16)
        folder = jobs.root / ident
        private_directory(jobs.root); private_directory(folder); private_directory(folder / 'private-inputs')
        for name, text in validated['csv'].items():
            atomic_private(folder / 'private-inputs' / ('lab-image-profile.yaml' if name == 'images' else name + '.csv'), text.encode())
        payload = dict(web_origin=origin, kind='lab-endpoint-generation', project=project, project_root=str(backend.root),
            project_metadata_id=state['project']['id'], owner=actor['user_id'], required_scopes=[[project]], rows=[],
            state=dict(current=state['current']), lab_id=body.lab_id, generation_id=body.generation_id,
            generation_sha256=sha(encoded(generation['state'])), replace_endpoints=body.replace_endpoints,
            execution_directory=execution_directory,
            input_hashes={k: sha(v.encode()) for k,v in validated['csv'].items()})
        now = store.clock()
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
            (ident, actor['user_id'], project, body.request_key, fingerprint, json.dumps(payload), now, now))
        store.audit(db, actor['user_id'], 'lab.endpoints.generate.accept', 'success', json.dumps(dict(job=ident, project=project)))
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone())


def execute(folder, payload, check):
    from .offline_analysis import publish
    project = Project(Path(payload['project_root']))
    check()
    state = project.inspect()
    if (state['project']['id'] != payload['project_metadata_id'] or state['pending']
            or state['current'] != payload['state']['current']):
        fail('受付後に Lab Project が変更されています。再確認してください。')
    generation = read_generation(project, payload['lab_id'], payload['generation_id'])
    if sha(encoded(generation['state'])) != payload['generation_sha256']:
        fail('受付後に固定元の生成世代が変更されています。')
    texts = {}
    for name, expected in payload['input_hashes'].items():
        raw = read_private(folder / 'private-inputs' / ('lab-image-profile.yaml' if name == 'images' else name + '.csv'), maximum=2 * 1024**2)
        if sha(raw) != expected:
            fail('受付後に追加 CSV が変更されています。')
        texts[name] = raw.decode('utf-8')
    result = create(project, payload['lab_id'], payload['generation_id'], texts['linux'], texts['kind'],
                    image_profile=texts['images'], replace_endpoints=payload.get('replace_endpoints', False), actor='web:' + payload['owner'], check=check)
    check()
    result['diff'] = compare(project, payload['lab_id'], payload['generation_id'], result['generation_id'])
    plan = project.plan_lab(payload['lab_id'], result['generation_id'], server_id='local', route_id='direct',
                            actor='web:' + payload['owner'], expected_base=state['current'])
    check()
    result.update(lab_id=payload['lab_id'], published=False, plan_id=plan['id'], base=plan['base'],
                  publish_cli=shlex.join(['alred', 'project', 'publish', '--project-dir', str(project.root), '--plan-id', plan['id']]))
    execution_directory = payload.get('execution_directory')
    if not result['runtime_binding_required'] or execution_directory:
        from ..lab_project_bundle import create_bundle
        bundle = create_bundle(project, payload['lab_id'], result['generation_id'], folder / 'lab-runtime.tar.gz', execution_directory=execution_directory, check=check)
        result['bundle'] = dict(filename='lab-runtime.tar.gz', sha256=bundle['sha256'], size=bundle['size'], runtime_ready=False, execution_directory=execution_directory)
        bundle_args = ['alred', 'project', 'lab-bundle', '--project-dir', str(project.root), '--lab-id', payload['lab_id'], '--generation-id', result['generation_id'], '--output', 'lab-runtime.tar.gz']
        if execution_directory:
            bundle_args.extend(['--execution-directory', execution_directory])
        result['bundle_cli'] = shlex.join(bundle_args)
    else:
        result['bundle_unavailable'] = 'kind の実行先 directory が未指定です。生成世代は保存済みです。bundle 作成には実行先の絶対 path を指定してください。'
    atomic_private(folder / 'lab-endpoints.json', encoded(result))
    args = ['alred', 'project', 'lab-endpoints', '--project-dir', str(project.root), '--lab-id', payload['lab_id'],
            '--generation-id', payload['generation_id'], '--linux-csv', str(folder / 'private-inputs/linux.csv'),
            '--kind-cluster-csv', str(folder / 'private-inputs/kind.csv'),
            '--clab-lab-profile', str(folder / 'private-inputs/lab-image-profile.yaml'), '--create-generation']
    if payload.get('replace_endpoints'): args.append('--replace-endpoints')
    return publish(folder, payload, check, 'lab-endpoints.json', shlex.join(args),
                   dict(lab_generation=dict(generation_id=result['generation_id'])), archive=False)
