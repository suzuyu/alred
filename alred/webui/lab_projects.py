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
from ..project import Project, load_text, yml
from ..portable_evidence import EvidencePackageError, resolve_imported_digital_twin


def fail(message, status=409):
    raise WebUIError('WEBUI_LAB_PLAN', message, status)


def select_package(jobs, token, project, ident, acknowledged, *, resolved=None):
    try:
        inputs = {} if resolved is None else resolved
        package = select(jobs, token, project, ident, acknowledged, lab=True, resolved=inputs)
        manifest = inputs['manifest']
        package['lldp_hosts'] = sorted({entry['device'] for entry in manifest['spec']['files']
                                        if entry.get('command_id') == 'lldp_neighbors_detail'
                                        and entry.get('device') in package['hostnames']})
        return package
    except EvidencePackageError as exc:
        raise WebUIError('WEBUI_EVIDENCE_VALIDATION', '完全な Config を含む検証済み digital-twin Package を指定してください。', 422) from exc


def confirmed_package(jobs, token, project, body):
    package = select_package(jobs, token, project, body.package_job, body.acknowledge_sensitive_config)
    check_confirmation(package, body)
    return package


def check_confirmation(package, body):
    expected = None
    if not package['external_checksum_verified']:
        expected = body.package_job + ':' + package['archive_sha256']
    if body.unverified_confirmation != expected:
        fail('外部未照合の資料です。取込 ID と archive SHA-256 を確認してください。', 422)


def check_update(state, body, package):
    if state.get('lab_policy',{}).get('pinned'):
        fail('採用世代の固定を解除してから再計画してください。')
    names = package['hostnames']
    if body.lab_design is not None:
        from ..lab_sizing import validate
        names = validate(body.lab_design, names)['hosts']
    current = state['current']
    if current != body.update_base:
        fail('基準台帳が変わりました。更新条件を取得し直してください。')
    if not current:
        return
    if not body.confirm_update or state['drift'] or state['lab']['lab_id'] != body.lab_id:
        fail('現行の Lab ID、基準台帳と更新内容を確認してください。')
    missing = {row['hostname'] for row in state['rows']} - set(names)
    if body.lab_composition:
        from ..lab_composition import parse
        spec = parse(body.lab_composition)["spec"]
        missing -= {n.get("hostname") for n in spec.get("nodes", []) if n.get("management") != "simulation"}
    if missing:
        fail('既存機器が不足しています。更新を保留します。')


def checked_parameters(raw):
    from ..schema import validate_document, DocumentValidationError, UnsupportedSchemaError

    value = load_text(raw)
    load_text(yml(value))
    try:
        validate_document(value, kind='LabTransformParameters')
    except (DocumentValidationError, UnsupportedSchemaError):
        fail('Lab 変換定義の形式を確認してください。', 422)
    return value


def checked_inputs(body):
    from ..lab_project_bundle import validate_kinds

    checked_parameters(body.lab_parameters)
    values = {'lab_parameters': body.lab_parameters}
    for name in ('clab_lab_profile', 'fabrics'):
        raw = getattr(body, name)
        value = load_text(raw)
        # Quoted keys and JSON escapes must obey the same secret checks as plain YAML.
        load_text(yml(value))
        if name == 'clab_lab_profile':
            try:
                validate_kinds(value['topology']['kinds'])
            except (KeyError, TypeError, AttributeError, ValueError):
                fail('対応する Image と起動条件を確認してください。', 422)
        values[name] = raw
    if body.lab_design is not None:
        from ..lab_sizing import validate
        values['lab_design'] = json.dumps(validate(body.lab_design), ensure_ascii=False)
        load_text(values['lab_design'])
    if body.lab_composition:
        from ..lab_composition import parse
        parse(body.lab_composition)
        values["lab_composition"] = body.lab_composition
    elif body.accept_composition:
        fail("確認対象の構成定義を指定してください。", 422)
    return values


class LabProjects:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def endpoint_catalog(self, token, project, lab_id, generation_id, selection=None, diagram=False, diagram_hosts=None, diagram_neighbors=False):
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            from .virtual_lab import generation_origin
            generation_origin(self, db, actor, project, service, lab_id, generation_id)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.read', 'success', project)
        from ..lab_endpoint_candidates import catalog, pair_candidates, public_catalog
        if diagram:
            from ..lab_endpoint_diagram import diagram as render
            value = render(service, lab_id, generation_id, hosts=diagram_hosts, neighbors=diagram_neighbors)
        else:
            context = catalog(service, lab_id, generation_id)
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            generation_origin(self, db, actor, project, service, lab_id, generation_id)
        if diagram:
            return value
        if selection is not None:
            return pair_candidates(context, selection.left_host, selection.left_port, selection.right_host, selection.right_port)
        return public_catalog(context)

    def endpoint_csv(self, token, project, body):
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            from .virtual_lab import generation_origin
            generation_origin(self, db, actor, project, service, body.lab_id, body.generation_id)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.validate', 'success', project)
        from ..lab_endpoint_candidates import catalog
        from ..lab_endpoint_csv import prepare, read_csv
        context = catalog(service, body.lab_id, body.generation_id)
        linux, kind = read_csv(body.linux_csv), read_csv(body.kind_cluster_csv, kind=True)
        result = prepare(context, linux, kind)
        result['estimate_input'] = dict(context['allocation'], linux=len(linux), kind=len(kind), use_defaults=True)
        from ..lab_images import profile
        result['image_profile'] = profile(body.image_profile, [v['hostname'] for v in linux], {v['cluster'] for v in kind})
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            generation_origin(self, db, actor, project, service, body.lab_id, body.generation_id)
        return result

    def endpoint_draft(self, token, project, lab_id, body=None):
        from ..lab_endpoint_drafts import read, save
        with self.store.transaction() as db:
            actor, _, service, _ = self.authorize(db, token, project)
            self.store.audit(db, actor['user_id'], 'lab.endpoints.draft.' + ('save.intent' if body else 'read'), 'success', project)
            # Keep the IAM transaction through the shared write so permission cannot
            # change between authorization and a persistent draft mutation.
            from .virtual_lab import generation_origin
            if body:
                generation_origin(self, db, actor, project, service, lab_id, body.generation_id)
                require_capacity(self.store, service.root, additional_bytes=8 * (len(body.linux_csv.encode()) + len(body.kind_cluster_csv.encode()) + len(body.image_profile.encode())) + 65536)
                value = save(service, lab_id, body.generation_id, 'default', body.revision,
                             body.linux_csv, body.kind_cluster_csv, image_profile=body.image_profile, actor='web:' + actor['user_id'])
            else:
                value = read(service, lab_id, 'default')
                if value.get('generation_id'):
                    generation_origin(self, db, actor, project, service, lab_id, value['generation_id'])
        return value

    def device_comparison(self, token, project, plan_id, generation, hostname, *, ports_only=False, include_kind=False):
        from ..lab_device_review import comparison
        from ..lab_project_sources import verify_source
        from .virtual_lab import checked_origin

        with self.store.read_snapshot() as db:
            _, scope, service = self._project_access(db, token, project, readonly=True)
        state = service.inspect()
        plan = service.saved_plan(plan_id)
        lab = plan.get("lab")
        if not lab or lab["generation_id"] != generation or plan["project_id"] != state["project"]["id"]:
            fail("計画と生成世代を選び直してください。")
        _, source = verify_source(service, lab["lab_id"], generation)
        prior = service.saved_plan(plan["base"]).get("lab") if hostname is None and plan.get("base") else None
        if prior:
            if prior["lab_id"] != lab["lab_id"]:
                fail("前回のラボが一致しません。")
            _, before = verify_source(service, prior["lab_id"], prior["generation_id"])

        def guard(db, current):
            actor, revised, registered = self._project_access(db, token, project, readonly=True)
            self._require_project(db, project, current)
            if (registered.root != service.root or revised["revision"] != scope["revision"]
                    or current["current"] != state["current"] or current["project"]["id"] != plan["project_id"]):
                fail("台帳が変更されました。計画を確認してください。")
            checked_origin(self, db, actor, project, source)
            if prior:
                checked_origin(self, db, actor, project, before)
            return actor

        with self.store.read_snapshot() as db:
            guard(db, state)
        if hostname is None:
            from ..lab_device_review import topology_view
            result = topology_view(service, lab, prior, include_kind=include_kind)
        else:
            result = comparison(service, lab, hostname, ports_only=ports_only)
        current = service.inspect()
        with self.store.transaction() as db:
            actor = guard(db, current)
            self.store.audit(db, actor["user_id"], "lab.topology.read" if hostname is None else "lab.device.compare", "success", plan_id)
        return result

    def composition_attachments(self, token, project, body, *, device=False):
        from ..lab_composition import parse, check_material, check_generation_material
        from ..lab_project_diff import read_generation
        from .topology_package import authorized_import
        from .lab_inspection import Inspection, check_files, scope as inspection_scope
        from ..lab_composition_allocations import ledger
        from ..lab_composition_attachments import options
        from ..parsing import read_links_csv
        from ..lab_project_sources import verify_source
        from .reference_access import Authorization
        from .virtual_lab import checked_origin

        def scope_access(db):
            actor, scope, registered = self._project_access(db, token, project, readonly=True)
            self.jobs.iam._revision(scope, body.revision)
            return actor, registered

        with self.store.read_snapshot() as db:
            _, service = scope_access(db)
        # Even a read-only Web snapshot can delay another connection's COMMIT.
        state = service.inspect()
        baseline = Authorization(self.jobs, token)
        baseline.project_state(service, state)
        with self.store.read_snapshot() as db:
            _, registered = scope_access(db)
            if registered.root != service.root:
                fail("登録先が変わりました。生成条件を読み直してください。")
            self._require_project(db, project, state)
        doc = parse(body.document)
        spec = doc["spec"]
        args = self.jobs, token, project, body.package_job, body.acknowledge_sensitive_config
        root, sensitive, verification = authorized_import(*args, lab=True)
        check_confirmation(verification, body)
        key = inspection_scope(*args[1:], root, verification)
        cache = self.jobs.lab_inspections
        entry = None if sensitive else cache.get(key)
        cold = entry is None
        if cold:
            resolved = {}
            package = select_package(*args, resolved=resolved)
            if (str(root) != package["root"] or sensitive != package["sensitive"]
                    or any(package[k] != v for k, v in verification.items())):
                fail("取込資料が変更されました。生成条件を読み直してください。")
            entry = Inspection(package, resolved)
        check_files(root, entry.files)

        def verified_origin():
            # Hash the immutable generation inputs without blocking the Web DB.
            lab = state.get("lab")
            if lab:
                return verify_source(service, lab["lab_id"], lab["generation_id"])[1]
            return None

        def check_access(db, current, origin):
            actor, registered = scope_access(db)
            self._require_project(db, project, current)
            self.jobs.access(db, token, body.package_job, readonly=True)
            lab = current.get("lab") or {}
            if (registered.root != service.root or current["current"] != state["current"]
                    or current["project"]["id"] != state["project"]["id"]
                    or current.get("lab") != state.get("lab")
                    or lab.get("generation_id") != spec["base"].get("generation_id")
                    or lab.get("lab_id", body.lab_id) != body.lab_id):
                fail("基準世代が変わりました。生成条件を読み直してください。")
            if origin is not None:
                checked_origin(self, db, actor, project, origin)
            return actor

        origin = verified_origin()
        current = service.inspect()
        with self.store.read_snapshot() as db:
            check_access(db, current, origin)
        if origin is not None:
            generation = state["lab"]["generation_id"]
            read_generation(service, body.lab_id, generation)
            check_generation_material(
                spec["base"], origin,
                dict(package_id=root.name, manifest_sha256=entry.files["package-manifest.yaml"]["sha256"]),
            )
        check_material(doc, root.name, entry.configs)
        records = read_links_csv(str(root / 'canonical/links_confirmed.csv'))
        result = options(spec, {h: entry.configs[h].read_text() for h in spec["selected"]},
                         records, entry.prepare_mappings(), body.left, None if device else body.right,
                         ledger(service, state["project"]["id"]), load_text(body.lab_parameters),
                         observations=entry.observation)
        check_files(root, entry.files)
        if verified_origin() != origin:
            fail("候補の確認中に基準世代の資料が変更されました。")
        current = service.inspect()
        with self.store.transaction("lab_attachments") as db:
            actor = check_access(db, current, origin)
            action = "lab.composition.device" if device else "lab.composition.attachments"
            self.store.audit(db, actor["user_id"], action, "success", project)
        # A different process could publish while we waited for the audit writer.
        baseline.verify_projects()
        if cold and not sensitive:
            cache.put(key, entry)
        return result

    def composition_draft(self, token, project, body):
        from ..lab_composition import save, show, evidence
        from .virtual_lab import generation_origin
        with self.store.transaction() as db:
            self.authorize(db, token, project)
        package = confirmed_package(self.jobs, token, project, body)
        with self.store.transaction() as db:
            actor, scope, service, state = self.authorize(db, token, project)
            self.jobs.iam._revision(scope, body.revision)
            self.jobs.access(db, token, body.package_job)
            args = dict(expected_project=state["project"]["id"])
            from .. import lab_composition_transfer as transfer
            if body.transfer=="import":
                if body.document is not None or body.draft_id or body.expected_revision or body.confirm_disclosure:
                    fail("移送した定義は新しい下書きとして取り込んでください。",422)
                lab=state.get("lab")
                if lab:
                    generation_origin(self,db,actor,project,service,body.lab_id,lab["generation_id"])
                result=transfer.restore(service,body.lab_id,body.archive,body.checksum,
                    directory=package["root"],acknowledged=body.acknowledge_sensitive_config,actor="web:"+actor["user_id"],**args)
                self.store.audit(db,actor["user_id"],"lab.composition.import","success",project)
                return {field:result[field] for field in ("document","draft_id","revision")}
            if body.archive is not None or body.checksum is not None or (body.transfer and body.document is not None):
                fail("下書きと移送の入力を分けてください。",422)
            if body.document is None:
                if not body.draft_id or (body.expected_revision is not None and not body.transfer):
                    fail("読み込む下書き ID を指定してください。", 422)
                result = show(service, body.lab_id, body.draft_id, **args)
                doc = result["document"]
            else:
                from ..lab_composition import parse
                doc = parse(body.document)
            generation = doc["spec"]["base"].get("generation_id")
            if generation:
                generation_origin(self, db, actor, project, service, body.lab_id, generation)
            if body.document is None:
                if result["binding"] != evidence(service, body.lab_id, doc, package["root"],
                                                 acknowledged=body.acknowledge_sensitive_config):
                    fail("下書きと選択した資料が一致しません。")
                if body.transfer=="export":
                    exported=transfer.export(result,disclose=body.confirm_disclosure,revision=body.expected_revision)
                    self.store.audit(db,actor["user_id"],"lab.composition.export","success",project)
                    return exported
            else:
                result = save(service, body.lab_id, body.document, directory=package["root"],
                              acknowledged=body.acknowledge_sensitive_config, draft_id=body.draft_id,
                              expected_revision=body.expected_revision, actor="web:" + actor["user_id"], **args)
            self.store.audit(db, actor["user_id"], "lab.composition.draft", "success", project)
            return {field: result[field] for field in ("document", "draft_id", "revision")}

    def command(self, token, project, body):
        with self.store.transaction() as db:
            actor, scope, service, state = self.authorize(db, token, project)
            self.jobs.iam._revision(scope, body.revision)
            self.store.audit(db, actor['user_id'], 'lab.plan.cli', 'success', project)
            if state.get('lab'):
                from .virtual_lab import generation_origin
                generation_origin(self, db, actor, project, service, state['lab']['lab_id'], state['lab']['generation_id'])
            from .lab_templates import selected
            origin = selected(db, project, body)
        package = confirmed_package(self.jobs, token, project, body)
        check_update(state, body, package)
        lines = ['(', 'set -eu', 'umask 077', 'cd ' + shlex.quote(str(service.root)),
                 'alred_lab_inputs=$(mktemp -d ./lab-inputs.XXXXXXXX)']
        values = checked_inputs(body)
        from .lab_management import bind
        with self.store.read_snapshot() as db:
            _, latest, registered = self._project_access(db, token, project, readonly=True)
            self.jobs.iam._revision(latest, scope["revision"])
            self._require_project(db, project, state)
            if registered.root != service.root:
                fail("登録先が変わりました。生成条件を読み直してください。")
            profile_check(db, project, body)
            bind(db, body, project, state, values, package)
        for name, value in values.items():
            lines.append("printf '%s\\n' " + shlex.quote(value) + ' > "$alred_lab_inputs/' + name + '.yaml"')
        if origin:
            lines.append("printf '%s\\n' " + shlex.quote(json.dumps(origin)) + ' > "$alred_lab_inputs/lab-template-origin.json"')
        args = ['alred', 'project', 'plan', '--project-dir', '.', '--lab-id', body.lab_id,
                '--evidence-import', package['root'], '--containerlab-server', 'local', '--ssh-bastion-route', 'direct']
        if body.acknowledge_sensitive_config:
            args += ['--acknowledge-sensitive-config']
        lines.append(shlex.join(args) + ' --lab-parameters "$alred_lab_inputs/lab_parameters.yaml"'
                     + ' --clab-lab-profile "$alred_lab_inputs/clab_lab_profile.yaml" --fabrics "$alred_lab_inputs/fabrics.yaml"'
                     + (' --lab-design "$alred_lab_inputs/lab_design.yaml"' if body.lab_design is not None else '')
                     + (' --lab-template-origin "$alred_lab_inputs/lab-template-origin.json"' if origin else ''))
        if body.lab_composition:
            path = '"$alred_lab_inputs/lab_composition.yaml"'
            if body.accept_composition:
                lines.insert(-1,"printf '%s' 'CLI で確認した構成の hash を入力してください ' >&2")
                lines.insert(-1,'read -r alred_approval')
                lines[-1] += ' --lab-composition ' + path + ' --accept-composition "$alred_approval"'
            else:
                lines[-1] = lines[-1].replace("alred project plan ", "alred project lab-composition check ", 1).replace(
                    " --containerlab-server local --ssh-bastion-route direct", "") + " --input " + path
        lines.append(')')
        return dict(cli='\n'.join(lines), executed=False)

    def _project_access(self, db, token, project, *, readonly=False):
        actor = self.jobs.access(db, token, readonly=readonly)
        scopes, grants, _, scope, _, _ = self.jobs.iam._scope(db, actor, project, write=True)
        if scope['id'] != project or scope['kind'] != 'project':
            fail('Lab Project 全体のオーナー権限が必要です。', 403)
        if 'owner' not in roles_for(scopes, grants, project) or not all(permits(db, project, roles_for(scopes, grants, project), permission)
                   for permission in ('inventory_write', 'secret_read')):
            fail('Lab の台帳変更・機密情報参照権限が必要です。', 403)
        _, service = self.inventory.registered(db, project)
        return actor, scope, service

    def _require_project(self, db, project, state, *, allow_pending=False):
        self.inventory.require_identity(db, project, state)
        if state['project'].get('backend') != 'containerlab' or (state['pending'] and not allow_pending):
            fail('初期化済みの Containerlab Project を選択し、公開途中の処理を先に完了してください。')

    def isolated_subnet(self, token, project, raw):
        from ipaddress import IPv4Network

        with self.store.read_snapshot() as db:
            self._project_access(db, token, project, readonly=True)
        management = checked_parameters(raw)["spec"].get("management", {})
        if "external" in management:
            fail("外部設定を含む YAML です。外部接続を選択し、管理網を確認してください。", 422)
        try:
            return {"subnet": str(IPv4Network(management.get("ipv4_subnet", "")))}
        except ValueError:
            fail("YAML の spec.management.ipv4_subnet に IPv4 subnet を指定してください。", 422)

    def network_options(self, token, project, lab):
        from .lab_management import candidates

        with self.store.read_snapshot() as db:
            actor, scope, service = self._project_access(db, token, project, readonly=True)
        state = service.inspect()
        with self.store.read_snapshot() as db:
            current, latest, registered = self._project_access(db, token, project, readonly=True)
            if current["user_id"] != actor["user_id"] or registered.root != service.root:
                fail("登録先が変わりました。生成条件を読み直してください。")
            self.jobs.iam._revision(latest, scope["revision"])
            self._require_project(db, project, state)
            return candidates(db, project, state["project"]["id"], lab)

    def authorize(self, db, token, project, *, allow_pending=False):
        actor, scope, service = self._project_access(db, token, project)
        state = service.inspect()
        self._require_project(db, project, state, allow_pending=allow_pending)
        return actor, scope, service, state

    def submit(self, token, project, body):
        with self.store.transaction() as db:
            self.authorize(db, token, project)
        package = confirmed_package(self.jobs, token, project, body)
        values = checked_inputs(body)
        # Preserve the fingerprint of requests accepted before the optional fields existed.
        inputs = body.model_dump(exclude={'request_key'})
        for key in ('lab_design', 'management_selection', 'backend', 'update_base', 'confirm_update', 'unverified_confirmation',
                    'lab_composition', 'accept_composition'):
            if inputs[key] == type(body).model_fields[key].default:
                del inputs[key]
        fingerprint = sha(encoded(inputs))
        with self.store.transaction() as db:
            actor, scope, service, state = self.authorize(db, token, project)
            self.jobs.iam._revision(scope, body.revision)
            previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?',
                                  (actor['user_id'], project, body.request_key)).fetchone()
            if previous:
                self.jobs.access(db, token, previous['id'])
                if previous['request_hash'] != fingerprint:
                    fail('同じ受付キーで入力が変わりました。')
                return self.jobs.public(previous)
            check_update(state, body, package)
            binding = profile_check(db, project, body)
            if (db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100
                    or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10):
                fail('待機ジョブの上限です。', 429)
            require_capacity(self.store, path=service.root, additional_bytes=package['size'] * 4 + 64 * 1024**2)
            from .lab_templates import selected
            origin = selected(db, project, body)
            if origin: values['lab_template_origin'] = json.dumps(origin)
            from .lab_management import bind
            bind(db, body, project, state, values, package, actor['user_id'])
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
            if binding:
                payload["profile_check"] = binding
            _, imported = self.jobs.access(db, token, body.package_job)
            payload['web_origin'] = json.loads(imported['payload']).get('web_origin')
            if body.lab_composition:
                payload["accept_composition"] = body.accept_composition
            # Rebuilding from a new package also consumes the previous fixed
            # mapping and endpoint definition, including cross-project copies.
            if state.get('lab'):
                from .virtual_lab import generation_origin
                previous = state['lab']
                prior = generation_origin(self, db, actor, project, service, previous['lab_id'], previous['generation_id'])
                if prior and prior != payload['web_origin']:
                    inputs = list(prior['inputs']) if prior['kind'] == 'update' else [prior]
                    if payload['web_origin'] and payload['web_origin'] not in inputs:
                        inputs.append(payload['web_origin'])
                    adopted = inputs.index(payload['web_origin']) if payload['web_origin'] else None
                    payload['web_origin'] = dict(kind='update', inputs=inputs, adopted_index=adopted)
            payload['project_metadata_id'] = state['project']['id']
            now = self.store.clock()
            db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (ident, actor['user_id'], project, body.request_key, fingerprint, json.dumps(payload), now, now))
            self.store.audit(db, actor['user_id'], 'lab.plan.accept', 'success', json.dumps(dict(job=ident, project=project, lab_id=body.lab_id)))
            return self.jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone())


def execute(folder, payload, check):
    from ..lab_project_sources import _files
    from ..virtual_lab import clone, detail, generate
    from .config import read_private
    from .offline_analysis import publish
    from .virtual_lab import command
    check()
    project = Project(Path(payload['project_root']))
    state = project.inspect()
    if (state['current'] != payload['state']['current'] or state['pending']
            or state['project']['id'] != payload.get('project_metadata_id', state['project']['id'])):
        fail('受付後に Lab の公開版が変わりました。再確認してください。')
    options = dict(actor='web:' + payload['owner'], check=check, web_origin=payload.get('web_origin'))
    if 'clone' in payload:
        fixed = dict(payload['clone'])
        source = Project(Path(fixed.pop('root')))
        plan = clone(source, project, lab_id=payload['lab_id'], expected_target=state['project']['id'], **fixed, **options)
    else:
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
        options.update(lab_parameters=paths['lab_parameters'], clab_lab_profile=paths['clab_lab_profile'],
            fabric_definition=paths['fabrics'], expected_files=expected,
            expected_project=state['project']['id'], expected_base=state['current'],
            design=load_text(paths['lab_design'].read_text()) if 'lab_design' in paths else None,
            template_origin=json.loads(paths['lab_template_origin'].read_text()) if 'lab_template_origin' in paths else None)
        if "lab_composition" in paths:
            from ..lab_composition_plan import prepare
            plan = prepare(project, payload["lab_id"], paths["lab_composition"].read_text(),
                           directory=package["root"], acknowledged=package["sensitive"],
                           accept=payload["accept_composition"], **options)
            if payload["accept_composition"] is None:
                check()
                atomic_private(folder / "lab-composition.json", encoded(plan))
                return publish(folder, payload, check, "lab-composition.json", "",
                               dict(composition_review=True), archive=False)
        else:
            plan = generate(project, payload['lab_id'], package['root'],
                            acknowledge_sensitive_config=package['sensitive'],
                            server_id=payload['server_id'], route_id=payload['route_id'], **options)
    check()
    generation = plan['lab']['generation_id']
    result = detail(project, plan)
    from ..lab_project_bundle import create_bundle
    from ..lab_project_diff import read_generation
    from ..lab_endpoint_csv import read_csv
    intent = read_generation(project, payload['lab_id'], generation)['state'].get('endpoint_intent')
    if intent and read_csv(intent['csv']['kind'], kind=True):
        result['bundle_unavailable'] = 'kind の実行先 directory を固定してから bundle を作成してください。'
    else:
        bundle = create_bundle(project, payload['lab_id'], generation, folder / 'lab-runtime.tar.gz', check=check)
        result['bundle'] = dict(filename='lab-runtime.tar.gz', sha256=bundle['sha256'], size=bundle['size'], runtime_ready=False)
    atomic_private(folder / 'lab-plan.json', encoded(result))
    return publish(folder, payload, check, 'lab-plan.json', command(project, plan), dict(lab_plan=dict(plan_id=plan['id'], generation_id=generation)), archive=False)


def package_view(package, *, inspection=None, prepare=None):
    """Render only the links that can be passed to the generation worker."""
    from ..lab_endpoint_diagram import lab_layout
    from ..lab_groups import GROUP_PATH, lab_role_rules
    from ..lab_ports import parse
    from ..parsing import read_links_csv, normalize_interface_name
    from ..lab_project_sources import _files
    import yaml
    from ..lab_composition_links import base_id, port_settings
    from ..project import digest, encoded as canonical

    root = Path(package['root'])
    names = set(package['hostnames'])
    if inspection is None:
        _, configs, _ = resolve_imported_digital_twin(root, acknowledge_sensitive_config=package['sensitive'])
    else:
        configs = inspection.configs
    lines, pairs, unresolved, links, peers = [], set(), set(), [], {}
    mappings = yaml.safe_load(package['definitions']['mappings'])
    cables = []
    from ..lab_reproduction import inspect as inspect_vni
    configured = {}
    l3vni = {}
    for name in names:
        text = configs[name].read_text()
        configured[name] = {port: digest(canonical(lines)) for port, lines in port_settings(text).items() if lines}
        observation = parse(text)
        l3vni[name] = inspect_vni(text, observation)
        if prepare is not None:
            prepare(name, observation)
        if observation['vpc_domain']:
            peers[name] = (observation['vpc_domain'], {
                normalize_interface_name(port, mappings, 'nxos')
                for port, data in observation['ports'].items()
                if data['status'] == 'PARSED' and data['effective'].get('vpc_peer_link')
            })
    for row in read_links_csv(str(root / 'canonical/links_confirmed.csv')):
        left, right = row['src_node'], row['dst_node']
        if left not in names or right not in names:
            unresolved.update({left, right} & names)
            continue
        links.append([left, right])
        cables.append(dict(id=base_id(row), a=dict(node=left, port=row["src_if"]),
                           b=dict(node=right, port=row["dst_if"])))
        lines.append(dict(endpoints=[left + ':' + row['src_if'], right + ':' + row['dst_if']]))
        if (left in peers and right in peers and peers[left][0] == peers[right][0]
                and row['src_if'] in peers[left][1] and row['dst_if'] in peers[right][1]):
            pairs.add(tuple(sorted((left, right))))
    candidates=[]
    confirmed={c["id"] for c in cables}
    candidate_file=root/"canonical/links_candidates.csv"
    for row in read_links_csv(str(candidate_file)) if candidate_file.is_file() else []:
        if row["src_node"] in names and row["dst_node"] in names and base_id(row) not in confirmed:
            confirmed.add(base_id(row))
            candidates.append(dict(id="suggest-"+base_id(row),a=dict(node=row["src_node"],port=row["src_if"]),b=dict(node=row["dst_node"],port=row["dst_if"])))
    roles = lab_role_rules(yaml.safe_load((root / "policy/roles.resolved.yaml").read_text()) or {})
    rows, model = lab_layout(root / 'policy', names, lines)
    if _files(root) != {v['path']:dict(size=v['size'], sha256=v['sha256']) for v in package['files']}:
        fail('表示中に取込済み資料が変更されました。')
    functions={role:{k:v["expectation"] for k,v in rule.get("functions",{}).items()}
               for role,rule in roles.items()}
    return dict(rows=rows, l3vni=l3vni, role_functions=functions, candidates=candidates, cables=cables, configured_ports=configured, role_names=sorted(roles),
        has_lab_groups=any(v['path'] == GROUP_PATH for v in package['files']),
        diagram=dict(model=model, observations={}, records={}, missing_config=[],
        missing_lldp=sorted(names - set(package['lldp_hosts'])), unresolved=sorted(unresolved),
        pairs=sorted(pairs), links=links, message='' if model else '500 台／1,000 結線を超えたため一覧を使用してください。'))


def saved_capacity(service, token, project):
    """Only this operator's accessible, verified inspections of current registrations."""
    from .lab_transfers import servers
    from .offline_analysis import artifacts
    from ..lab_start_resources import GIB

    registered = {item['id']:item for item in servers(service, token, project)['items']}
    candidates = {}
    with service.store.transaction() as db:
        actor, _, backend, state = service.authorize(db, token, project)
        for row in db.execute("""SELECT id, payload FROM jobs WHERE project=? AND actor=? AND state='succeeded'
            AND json_extract(payload,'$.kind')='lab-transfer' AND json_extract(payload,'$.inspect_start')=1
            ORDER BY rowid DESC LIMIT 100""", (project, actor['user_id'])):
            payload = json.loads(row['payload'])
            server = payload['server']
            item = registered.get(server['id'])
            if (item and server['revision'] == item['revision'] and payload['project_root'] == str(backend.root)
                    and payload['project_metadata']['id'] == state['project']['id']
                    and service.jobs.permitted(db, actor['user_id'], payload)):
                candidates.setdefault(item['id'], row['id'])
    values = []
    for key, ident in candidates.items():
        try:
            data = artifacts(service.jobs, token, ident)['data']
        except WebUIError as exc:
            if exc.status not in (403, 404, 409, 410):
                raise
            continue
        if data.get('phase') != 'START_INSPECTED' or not data.get('observed_at'):
            continue
        seen = data.get('resources', {}).get('observed', {})
        limits = {k:seen[k] for k in ('cpu', 'memory_mib') if type(seen.get(k)) is int}
        if all(type(seen.get(k)) is int for k in ('docker_bytes', 'execution_bytes')) and type(seen.get('shared_disk')) is bool:
            limits['disk_gib'] = seen['docker_bytes'] // GIB
            if not seen['shared_disk']:
                limits['execution_gib'] = seen['execution_bytes'] // GIB
        if limits:
            values.append(dict(id=key, name=registered[key]['name'], observed_at=data['observed_at'], limits=limits))
    return values


def profile_check(db, project, body):
    from ..lab_capability import stamp

    options = (body.lab_design or {}).get("reproduction")
    if options is not None:
        image = load_text(body.clab_lab_profile)["topology"]["kinds"].get("cisco_n9kv", {}).get("image")
        if not isinstance(image, str) or options.get("profile_sha256") != stamp(db, project, image):
            fail("Image の登録または互換性が変わりました。資料を再取得して再現条件を確認してください。")
        return {"image": image, "stamp": options["profile_sha256"]}


def reproduction_preview(service, token, project, body):
    from ..lab_capability import stamp
    from ..lab_reproduction import plan
    from ..lab_sizing import targets
    from ..lab_project_sources import _files
    from ..lab_composition import parse

    with service.store.transaction() as db:
        actor, scope, _, _ = service.authorize(db, token, project)
        service.jobs.iam._revision(scope, body.revision)
        service.store.audit(db, actor["user_id"], "lab.reproduction.preview", "intent", project)
    package = select_package(service.jobs, token, project, body.package_job, body.acknowledge_sensitive_config)
    root = Path(package["root"])
    _, configs, _ = resolve_imported_digital_twin(root, acknowledge_sensitive_config=package["sensitive"])
    hosts = targets(body.hosts, configs)
    decisions = plan({h: p.read_text() for h,p in configs.items()}, hosts, body.options,
                     parse(body.composition) if body.composition else None)
    if _files(root) != {f["path"]: dict(size=f["size"], sha256=f["sha256"]) for f in package["files"]}:
        fail("取込資料を確認できません。再取得してください。")
    with service.store.transaction() as db:
        actor, scope, _, _ = service.authorize(db, token, project)
        service.jobs.iam._revision(scope, body.revision)
        service.jobs.access(db, token, body.package_job)
        service.store.audit(db, actor["user_id"], "lab.reproduction.preview", "success", project)
        return dict(rows=decisions, profile_sha256=stamp(db, project, body.image))
