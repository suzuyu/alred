"""Offline Lab generation jobs; publication remains a separate IAM operation."""
import json
from pathlib import Path
import secrets
import shlex

from .config import WebUIError, private_directory, atomic_private
from .audit_usage import require_capacity
from .role_policy import permits
from .iam import roles_for
from .topology_package import select
from ..collection_catalog import encoded, sha
from ..project import Project, load_text
from ..portable_evidence import EvidencePackageError, resolve_imported_digital_twin


def fail(message, status=409):
    raise WebUIError('WEBUI_LAB_PLAN', message, status)


def select_package(jobs, token, project, ident, acknowledged):
    try:
        package = select(jobs, token, project, ident, acknowledged)
        resolve_imported_digital_twin(Path(package['root']), acknowledge_sensitive_config=acknowledged)
        return package
    except EvidencePackageError as exc:
        raise WebUIError('WEBUI_EVIDENCE_VALIDATION', '完全な Config を含む検証済み digital-twin Package を指定してください。', 422) from exc


class LabProjects:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def endpoint_catalog(self, token, project, lab_id, generation_id, selection=None, diagram=False, diagram_hosts=None, diagram_neighbors=False):
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.read', 'success', project)
        from ..lab_endpoint_candidates import catalog, pair_candidates, public_catalog
        if diagram:
            from ..lab_endpoint_diagram import diagram as render
            value = render(service, lab_id, generation_id, hosts=diagram_hosts, neighbors=diagram_neighbors)
        else:
            context = catalog(service, lab_id, generation_id)
        with self.store.transaction() as db:
            self.authorize(db, token, project)
        if diagram:
            return value
        if selection is not None:
            return pair_candidates(context, selection.left_host, selection.left_port, selection.right_host, selection.right_port)
        return public_catalog(context)

    def endpoint_csv(self, token, project, body):
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.validate', 'success', project)
        from ..lab_endpoint_candidates import catalog
        from ..lab_endpoint_csv import prepare, read_csv
        context = catalog(service, body.lab_id, body.generation_id)
        linux, kind = read_csv(body.linux_csv), read_csv(body.kind_cluster_csv, kind=True)
        result = prepare(context, linux, kind)
        from ..lab_images import profile
        result['image_profile'] = profile(body.image_profile, [v['hostname'] for v in linux], {v['cluster'] for v in kind})
        with self.store.transaction() as db:
            self.authorize(db, token, project)
        return result

    def endpoint_draft(self, token, project, lab_id, body=None):
        from ..lab_endpoint_drafts import read, save
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.draft.' + ('save.intent' if body else 'read'), 'success', project)
            # Keep the IAM transaction through the shared write so permission cannot
            # change between authorization and a persistent draft mutation.
            if body:
                require_capacity(self.store, service.root, additional_bytes=8 * (len(body.linux_csv.encode()) + len(body.kind_cluster_csv.encode()) + len(body.image_profile.encode())) + 65536)
                value = save(service, lab_id, body.generation_id, 'default', body.revision,
                             body.linux_csv, body.kind_cluster_csv, image_profile=body.image_profile, actor='web:' + actor['user_id'])
            else:
                value = read(service, lab_id, 'default')
        return value

    def command(self, token, project, body):
        with self.store.transaction() as db:
            actor, scope, service, _ = self.authorize(db, token, project)
            self.jobs.iam._revision(scope, body.revision)
            self.store.audit(db, actor['user_id'], 'lab.plan.cli', 'success', project)
            from .lab_templates import selected
            origin = selected(db, project, body)
        package = select_package(self.jobs, token, project, body.package_job, body.acknowledge_sensitive_config)
        lines = ['(', 'set -eu', 'umask 077', 'cd ' + shlex.quote(str(service.root)),
                 'alred_lab_inputs=$(mktemp -d ./lab-inputs.XXXXXXXX)']
        for name in ('lab_parameters', 'clab_lab_profile', 'fabrics'):
            value = getattr(body, name)
            load_text(value)
            lines.append("printf '%s\\n' " + shlex.quote(value) + ' > "$alred_lab_inputs/' + name + '.yaml"')
        if origin:
            lines.append("printf '%s\\n' " + shlex.quote(json.dumps(origin)) + ' > "$alred_lab_inputs/lab-template-origin.json"')
        args = ['alred', 'project', 'plan', '--project-dir', '.', '--lab-id', body.lab_id,
                '--evidence-import', package['root'], '--containerlab-server', 'local', '--ssh-bastion-route', 'direct']
        if body.acknowledge_sensitive_config:
            args += ['--acknowledge-sensitive-config']
        lines.append(shlex.join(args) + ' --lab-parameters "$alred_lab_inputs/lab_parameters.yaml"'
                     + ' --clab-lab-profile "$alred_lab_inputs/clab_lab_profile.yaml" --fabrics "$alred_lab_inputs/fabrics.yaml"'
                     + (' --lab-template-origin "$alred_lab_inputs/lab-template-origin.json"' if origin else ''))
        lines.append(')')
        return dict(cli='\n'.join(lines), executed=False)

    def authorize(self, db, token, project):
        actor = self.jobs.access(db, token)
        scopes, grants, _, scope, _, _ = self.jobs.iam._scope(db, actor, project, write=True)
        if scope['id'] != project or scope['kind'] != 'project':
            fail('Lab Project 全体のオーナー権限が必要です。', 403)
        if not all(permits(db, project, roles_for(scopes, grants, project), permission)
                   for permission in ('inventory_write', 'secret_read')):
            fail('Lab の台帳変更・機密情報参照権限が必要です。', 403)
        _, service = self.inventory.registered(db, project)
        state = service.inspect()
        self.inventory.require_identity(db, project, state)
        if state['project'].get('backend') != 'containerlab' or state['pending']:
            fail('初期化済みの Containerlab Project を選択し、公開途中の処理を先に完了してください。')
        return actor, scope, service, state

    def submit(self, token, project, body):
        with self.store.transaction() as db:
            self.authorize(db, token, project)
        package = select_package(self.jobs, token, project, body.package_job, body.acknowledge_sensitive_config)
        values = {name: getattr(body, name) for name in ('lab_parameters', 'clab_lab_profile', 'fabrics')}
        for text in values.values():
            load_text(text)
        fingerprint = sha(encoded(body.model_dump(exclude={'request_key'})))
        with self.store.transaction() as db:
            actor, scope, service, state = self.authorize(db, token, project)
            self.jobs.iam._revision(scope, body.revision)
            previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?',
                                  (actor['user_id'], project, body.request_key)).fetchone()
            if previous:
                if previous['request_hash'] != fingerprint:
                    fail('同じ受付キーで入力が変わりました。')
                return self.jobs.public(previous)
            if (db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100
                    or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10):
                fail('待機ジョブの上限です。', 429)
            require_capacity(self.store, path=service.root, additional_bytes=package['size'] * 4 + 64 * 1024**2)
            from .lab_templates import selected
            origin = selected(db, project, body)
            if origin: values['lab_template_origin'] = json.dumps(origin)
            ident = secrets.token_hex(16)
            folder = self.jobs.root / ident
            private_directory(self.jobs.root)
            private_directory(folder)
            private_directory(folder / 'private-inputs')
            for name, value in values.items():
                atomic_private(folder / 'private-inputs' / (name + '.yaml'), value.encode())
            payload = dict(kind='lab-project-plan', project=project, project_root=str(service.root),
                owner=actor['user_id'], required_scopes=[[project]], rows=[], state=dict(current=state['current']),
                lab_id=body.lab_id, package=package, source_bytes=package['size'],
                input_hashes={name: sha(text.encode()) for name, text in values.items()},
                control_root=str(self.store.state), server_id='local', route_id='direct')
            now = self.store.clock()
            db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (ident, actor['user_id'], project, body.request_key, fingerprint, json.dumps(payload), now, now))
            self.store.audit(db, actor['user_id'], 'lab.plan.accept', 'success', json.dumps(dict(job=ident, project=project, lab_id=body.lab_id)))
            return self.jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone())


def execute(folder, payload, check):
    from ..lab_project_sources import _files, freeze_source, verify_source
    from ..lab_project_generation import render_configs, render_topology
    from ..lab_project_diff import read_generation, compare
    from .config import read_private
    from .offline_analysis import publish
    import csv
    check()
    project = Project(Path(payload['project_root']))
    state = project.inspect()
    if state['current'] != payload['state']['current'] or state['pending']:
        fail('受付後に Lab の公開版が変わりました。再確認してください。')
    package = payload['package']
    expected = {item['path']: dict(size=item['size'], sha256=item['sha256']) for item in package['files']}
    if _files(Path(package['root'])) != expected:
        fail('受付後に import 済み Package が変更されました。')
    paths = {}
    for name, expected_hash in payload['input_hashes'].items():
        path = folder / 'private-inputs' / (name + '.yaml')
        if sha(read_private(path, maximum=2 * 1024**2)) != expected_hash:
            fail('固定した Lab 定義が変更されています。')
        paths[name] = path
    previous, mapping = state.get('lab'), []
    if previous:
        if previous['lab_id'] != payload['lab_id']:
            fail('公開済み Lab ID と一致させてください。')
        read_generation(project, previous['lab_id'], previous['generation_id'])
        prior_root, _ = verify_source(project, previous['lab_id'], previous['generation_id'])
        with (prior_root / 'generated/node-map.csv').open(newline='') as stream:
            mapping = list(csv.DictReader(stream))
    source = freeze_source(project, payload['lab_id'], package['root'],
        lab_parameters=paths['lab_parameters'], clab_lab_profile=paths['clab_lab_profile'],
        fabric_definition=paths['fabrics'], acknowledge_sensitive_config=package['sensitive'],
        actor='web:' + payload['owner'], check=check, expected_files=expected,
        template_origin=json.loads(paths['lab_template_origin'].read_text()) if 'lab_template_origin' in paths else None)
    generation = source['generation_id']
    render_configs(project, payload['lab_id'], generation, previous_mapping=mapping, check=check)
    render_topology(project, payload['lab_id'], generation, check=check)
    check()
    if project.inspect()['current'] != state['current']:
        fail('生成中に Lab の公開版が変わりました。新しい生成世代から再計画してください。')
    plan = project.plan_lab(payload['lab_id'], generation, server_id=payload['server_id'], route_id=payload['route_id'], actor='web:' + payload['owner'], expected_base=state['current'])
    difference = compare(project, payload['lab_id'], previous['generation_id'] if previous else None, generation)
    from ..lab_project_bundle import create_bundle
    bundle = create_bundle(project, payload['lab_id'], generation, folder / 'lab-runtime.tar.gz', check=check)
    result = dict(plan_id=plan['id'], generation_id=generation, lab_id=payload['lab_id'],
        base=plan['base'], rows=plan['rows'], fabrics=plan['fabrics'], warnings=plan['warnings'],
        changes=plan['changes'], diff=difference, published=False, runtime_ready=False,
        bundle=dict(filename='lab-runtime.tar.gz', sha256=bundle['sha256'], size=bundle['size'], runtime_ready=False))
    atomic_private(folder / 'lab-plan.json', encoded(result))
    cli = f"cd {shlex.quote(str(project.root))}\nalred project diff --project-dir . --plan-id {plan['id']}\nalred project publish --project-dir . --plan-id {plan['id']}"
    return publish(folder, payload, check, 'lab-plan.json', cli, dict(lab_plan=dict(plan_id=plan['id'], generation_id=generation)), archive=False)
