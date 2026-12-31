"""Fixed, authorized read-only device collection through the shared Health CLI."""
import json
import threading
import time
from pathlib import Path

import yaml

from .config import WebUIError, read_private
from .offline_analysis import OfflineAnalysis, invalid, sha
from .role_policy import permits
from .iam import roles_for
from .audit_usage import require_capacity
from ..runtime_config import load_runtime_config, address


class CredentialVault:
    """Only an in-memory, one-shot handoff; never serialize this object."""
    def __init__(self):
        self.mutex = threading.RLock()
        self.items = {}

    def put(self, ident, value):
        self.prune()
        self.items.setdefault(ident, (time.monotonic() + 600, value))

    def take(self, ident):
        with self.mutex:
            self.prune()
            item = self.items.pop(ident, None)
            return item[1] if item else None

    def prune(self):
        for ident, (until, _) in list(self.items.items()):
            if until <= time.monotonic():
                self.items.pop(ident, None)


def execution_allowed(jobs, db, actor, payload):
    if payload.get("input_source") != "device":
        return True
    if "inspection_targets" in payload:
        from .inspection_maintenance import effective, history, now
        current = effective(history(db, payload["project"]), payload["state"]["current"], payload["inspection_targets"], now(), payload.get("inspection_peer_reviews"))
        if current != payload["inspection_maintenance"]:
            return False
    if payload.get("overlay_work"):
        from .direct_changes import reservation
        from ..runtime_locks import LockError
        record = db.execute("SELECT value FROM metadata WHERE key=?", ("overlay-work:" + payload["overlay_work"],)).fetchone()
        if not record:
            return False
        work = json.loads(record[0])
        if work["actor"] != actor or payload.get("work_reservation_id") != work["id"] or payload.get("access_key") not in work.get("access_keys", [work["access_key"]]):
            return False
        try:
            if reservation(db, work["access_key"])["id"] != work["id"]:
                return False
        except (WebUIError, LockError):
            return False
    from ..lab_access import require_project_device_access
    from ..project import Project, ProjectError
    registry = db.execute('SELECT root FROM project_registry WHERE scope_id=?', (payload.get('project'),)).fetchone()
    if registry:
        try:
            fixed=payload.get('lab_runtime')
            context=require_project_device_access(Project(Path(registry[0])),hosts=payload.get('rows'),
                ssh_port=payload.get('ssh_port',22),route=payload.get('bastion'),
                expected_id=fixed['id'] if fixed else None,probe=False)
            if context!=fixed: return False
        except ProjectError:
            return False
    if payload.get("mutation"):
        value = db.execute('SELECT value FROM metadata WHERE key=?', (payload['access_key'],)).fetchone()
        return bool(value and value[0] == 'write')  # IAM is checked independently by Jobs.permitted.
    if payload.get("access_key"):
        from .device_access import enabled
        if not enabled(db, payload["access_key"]):
            return False
    scopes, grants = jobs.iam._graph(db, actor)
    permissions = ['collect'] + (['collect_multi_fabric'] if payload.get('multi_fabric_collection') or payload.get('fabric_groups') else [])
    return all(any(all(permits(db, payload['project'], roles_for(scopes, grants, s), permission) for permission in permissions)
                   for s in group if s in scopes) for group in payload['required_scopes'])


class DeviceCollection(OfflineAnalysis):
    def confirmation(self, db, actor, fixed):
        if fixed.get("overlay_work"):
            from .overlay_workspace import validate_collection
            from .overlay_operations import OverlayOperations
            validate_collection(OverlayOperations(self.inventory, self.jobs), db, actor, fixed)
        return super().confirmation(db, actor, fixed)

    def prepare(self, token, project, body):
        if not project or not body.scope_id:
            invalid("機器収集には Project と機器範囲の選択が必要です。")
        if body.access_mode != 'read':
            invalid("機器アクセスを読み取りのみ（許可済み show）にしてください。")
        if not body.username.strip() or any(ord(c) < 32 for c in body.username):
            invalid("機器ユーザー名を確認してください。")
        observation = None
        if body.purpose != 'after':
            from .health_observation import select
            observation = select(self.inventory, self.jobs, token, project, body.scope_id,
                                 body.targets, body.profiles, body.observation,
                                 inspection=body.purpose == "inspection" and not body.overlay_work)
            if body.observation_revision and body.observation_revision != observation['revision']:
                invalid('観測候補・関係・権限が変更されています。正常性確認対象を再取得してください。', 409)
            body = body.model_copy(update={'targets': observation['targets']})
        fixed, contents, _ = super().prepare(token, project, body)
        if observation:
            fixed['observation'] = {k: v for k, v in observation.items() if k not in {'available', 'candidates', 'suggestions', 'options', 'inspection_skipped'}}
            fixed['observation']['options'] = {k: observation['options'][k] for k in ('auto', 'mode')}
        from .device_group_selection import selected, evidence
        if body.purpose == 'after' and body.device_groups:
            invalid('after のグループ来歴は before から継承します。', 409)
        selection = selected(self.inventory, self.jobs, token, project, body.scope_id, body.device_groups)
        fixed['group_selection'] = selection
        from .collection_commands import validate_extra
        fixed['extra_show_commands'] = validate_extra(body.extra_show_commands)
        if body.purpose == "inspection" and not body.overlay_work:
            from .inspection_maintenance import history, now
            from .inspection_peer_review import peer_reviews
            with self.store.read_snapshot() as db:
                _, review_service = self.inventory.registered(db, project)
                records = history(db, project)
            if any(r["generation"] != fixed["state"]["current"] and not r.get("ended_at") for r in records):
                review_state = review_service.inspect()
                hosts = {row["hostname"] for row in fixed["rows"]}
                fixed["inspection_peer_reviews"] = peer_reviews(review_service, review_state, records, hosts, now())
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            bindings = self.inventory.bindings(db, project)
            scopes, _ = self.jobs.iam._graph(db, actor['user_id'])
            if scopes[body.scope_id]['kind'] == 'dci':
                invalid('DCI 固有の横断収集・判定は未対応です。')
            registry, service = self.inventory.registered(db, project)
            published = service.inspect()
            if published["current"] != fixed["state"]["current"] or published["pending"]:
                invalid("公開台帳が変更されました。対象機器を再選択してください。", 409)
            if body.purpose == "inspection" and not body.overlay_work:
                from .inspection_maintenance import effective, history, now, target_ids
                targets = target_ids(published, [r["hostname"] for r in fixed["rows"]])
                fixed["inspection_targets"] = targets
                maintenance = effective(history(db, project), fixed["state"]["current"], targets, now(), fixed.get("inspection_peer_reviews"))
                fixed["inspection_maintenance"] = maintenance
                skipped = set(maintenance["skipped"])
                if skipped != set(observation.get("inspection_skipped", [])):
                    invalid("計画停止の対象が変更されました。正常性確認対象を再取得してください。", 409)
                if skipped:
                    fixed["inspection_skipped_fabrics"] = {r["hostname"]: r["fabric_ids"] for r in fixed["rows"] if r["hostname"] in skipped}
                    fixed["rows"] = [r for r in fixed["rows"] if r["hostname"] not in skipped]
                    if not fixed["rows"]:
                        invalid("選択した機器はすべて計画停止中です。収集対象または停止期間を確認してください。", 409)
                    fixed["observation"]["warnings"].append("計画停止のため収集を省略：" + "、".join(sorted(skipped)))
                    fixed["observation"]["targets"] = [r["hostname"] for r in fixed["rows"]]
                    fixed["observation"]["complete"] = False
            fixed['roles_definition'] = published['plan']['definitions']['roles']
            from ..lab_access import require_project_device_access
            lab=require_project_device_access(service,hosts=fixed['rows'],ssh_port=body.ssh_port,route=body.bastion,probe=False)
            expected_binding = getattr(body,'lab_binding_id',None)
            if expected_binding and (not lab or lab['id']!=expected_binding or body.purpose!='inspection'):
                invalid('ラボ点検の対象が変わりました。ラボ一覧からやり直してください。',409)
            if lab: fixed['lab_runtime']=lab
            from ..fabric_collection import partition
            groups = partition(fixed['rows'], published['fabrics'])
            if not groups or any(r['device_type'] not in {'nxos', 'eos'} for r in fixed['rows']):
                invalid('公開された Fabric 内の NX-OS／EOS 機器を指定してください。')
            from .role_policy import require_multi_fabric
            require_multi_fabric(db, self.jobs.iam, actor['user_id'], project, groups, bindings)
            for r in fixed['rows']:
                address(r['ip'])
            for group in groups:
                path = service.path('fabrics/' + group['id'])
                if not path.is_dir() or path.is_symlink():
                    invalid('公開された Fabric ディレクトリを確認してください。', 409)
            fabric = service.root if len(groups) > 1 else service.path('fabrics/' + groups[0]['id'])
            require_capacity(self.store, path=fabric, additional_bytes=64 * 1024**2)
            fixed['fabric_groups'] = groups if len(groups) > 1 else []
            fixed['operation_layout'] = 1
            fixed['shared_fabric_id'] = groups[0]['id']
            fixed['execution_policy'] = None
            fixed['multi_fabric_collection'] = len(groups) > 1
            from .bastion_execution import known_hosts_path
            known_path = known_hosts_path(self.store, body.bastion)
            try:
                known = read_private(known_path, maximum=1024**2)
            except OSError as exc:
                raise WebUIError('WEBUI_SSH_KNOWN_HOSTS', f'機器の SSH 公開ホスト鍵ファイルを読み込めません。登録先: {known_path}。ファイルを作成し、検証済みの機器公開鍵を登録してください（WebUI 実行ユーザー所有、権限 0600）。これは機器パスワードの認証エラーではありません。', 409) from exc
            from .ssh_keys import selected_known
            known = selected_known(known, fixed['rows'], body.ssh_port)
            runtime = getattr(self.jobs, 'runtime', None)
            if runtime:
                current = load_runtime_config(str(runtime.source))
                current.resources(fixed['rows'])
                runtime_document = dict(schema_version=1, locks={'root': str(current.root)}, devices={r['hostname']: {'resource_id': current.devices[r['hostname']]['resource_id'], 'addresses': list(current.devices[r['hostname']]['addresses'])} for r in fixed['rows']})
                runtime_source = dict(path=str(current.source), sha256=current.sha256)
            else:
                metadata = service.inspect()['project']['id']
                runtime_document = dict(schema_version=1, locks={'root': str(self.jobs.lock_path)}, devices={r['hostname']: {'resource_id': metadata + '-' + (r['hostname'] if len(r['hostname']) <= 160 else sha(r['hostname'].encode())), 'addresses': [address(r['ip'])]} for r in fixed['rows']})
                runtime_source = None
            if lab:
                from ..lab_access import runtime_config as lab_config
                expected=lab_config(lab,fixed['rows'])
                if (Path(runtime_document['locks']['root'])!=expected.root
                        or runtime is not None and current.resources(fixed['rows'])!=expected.resources(fixed['rows'])):
                    invalid('Lab binding と Web の共通 lock root／機器 resource が一致しません。runtime 設定を確認してください。',409)
                runtime_document=dict(schema_version=1,locks={'root':str(expected.root)},
                    devices={h:{'resource_id':v['resource_id'],'addresses':list(v['addresses'])} for h,v in expected.devices.items()})
            from .collection_catalog import storage_policy as read_config_storage
            fixed['config_storage_policy'] = read_config_storage(service.root)
            fixed.update(input_source='device', use_enable=body.use_enable, username=body.username, workers=body.workers, ssh_port=body.ssh_port,
                         storage_root=str(fabric / 'operations/webui'), cli_cwd=str(fabric),
                         known_hosts_sha256=sha(known), known_hosts_path=str(known_path), known_hosts_selection=True,
                         runtime_document=runtime_document, runtime_source=runtime_source,
                         control_root=str(self.store.state), project_root=str(service.root))
            from .bastion_execution import prepare as prepare_bastion
            fixed['bastion'] = prepare_bastion(self.store, service.inspect()['project']['id'], body.bastion, fixed['rows'], body.ssh_port)
            if not execution_allowed(self.jobs, db, actor['user_id'], fixed):
                raise WebUIError('WEBUI_IAM_FORBIDDEN', '対象機器の収集権限が必要です。参照者では実行できません。', 403)
            from .device_access import require, revision
            fixed['access_key'] = require(db, actor, project)
            fixed['access_revision'] = revision(db, fixed['access_key'])
            if body.purpose == 'after':
                previous = json.loads(db.execute('SELECT payload FROM jobs WHERE id=?', (body.before_job,)).fetchone()[0])
                if fixed.get('lab_runtime')!=previous.get('lab_runtime'):
                    invalid('after は before と同じ Lab 稼働 binding を使用してください。再作成された機器の比較には新しい before を収集してください。',409)
                fixed['group_selection'] = previous.get('group_selection', [])
                from .collection_commands import fixed_metadata
                fixed['roles_definition'], inherited = fixed_metadata(previous)
                if body.extra_show_commands is not None and fixed['extra_show_commands'] != inherited:
                    invalid('after の追加コマンドは before から継承します。', 409)
                fixed['extra_show_commands'] = inherited
                if previous.get('observation'):
                    fixed['observation'] = previous['observation']
                if previous.get('cli_import'):
                    fixed['cli_before'] = previous['cli_import']
                else:
                    if not previous.get('known_hosts_selection'):
                        known = read_private(known_path, maximum=1024**2)
                        fixed.update(known_hosts_sha256=sha(known), known_hosts_selection=False)
                    if previous.get('input_source') != 'device' or any(fixed[key] != previous[key] for key in ('workers', 'ssh_port', 'runtime_document', 'known_hosts_sha256')):
                        invalid('after は機器収集 before の並列数・接続設定・ホスト鍵を継承してください。', 409)
            if body.purpose == 'after' and fixed['bastion'] != previous.get('bastion'):
                invalid('after は before の踏み台経路・認証方式・ユーザーを継承してください。', 409)
            if getattr(body, "overlay_work", None):
                fixed["overlay_work"] = body.overlay_work
            confirmation = self.confirmation(db, actor, fixed)
        if lab:
            from .bastion_execution import verify_lab_context
            verify_lab_context(self.store, service, fixed['rows'], body.ssh_port, body.bastion, lab['id'])
        from .lab_route_probe import collection_reference
        probe = collection_reference(self.jobs.lab_route_profile, fixed)
        if probe:
            fixed["ds07_rt_profile"] = probe
            with self.store.read_snapshot() as db:
                actor = self.jobs.access(db, token)
                confirmation = self.confirmation(db, actor, fixed)
        if fixed['group_selection']:
            contents['device-group-selection.json'] = evidence(fixed['group_selection'])
        if fixed.get('observation'):
            contents['health-observation.json'] = json.dumps(fixed['observation'], ensure_ascii=False).encode()
        contents['ssh_known_hosts'] = known
        return fixed, contents, confirmation

    def preview(self, token, project, body):
        result = super().preview(token, project, body)
        fixed, _, _ = self.prepare(token, project, body)
        result['fabric_groups'] = fixed.get('fabric_groups', [])
        result['group_selection'] = fixed.get('group_selection', [])
        result['observation'] = fixed.get('observation')
        from .collection_commands import command_plan
        result['command_plan'] = command_plan(fixed['roles_definition'], fixed['rows'], fixed['profiles'], fixed['extra_show_commands'])
        result['observation_warning'] = ' / '.join(fixed.get('observation', {}).get('warnings', []))
        if fixed.get("ds07_rt_profile"):
            result["observation_warning"] = " / ".join(filter(None, (result["observation_warning"],
                "試験対象で RT が省略された経路を検出した場合、AF 別に BGP 表の空属性・RT 属性・全件検索と再取得を行います。")))
            seconds = fixed["ds07_rt_profile"].get("convergence_timeout_seconds")
            if seconds is not None:
                result["observation_warning"] += f" After・切り戻しの収束確認期限は {seconds} 秒です。"
        return result

    def submit(self, token, project, body):
        if bool(body.enable_secret.get_secret_value()) != body.use_enable:
            invalid("enable secret の有無が確認時と異なります。再確認してください。")
        # Supervisor obtains this mutex only outside its DB transaction.
        with self.jobs.credentials.mutex:
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                old = db.execute('SELECT id FROM jobs WHERE actor=? AND project=? AND request_key=?', (actor['user_id'], project, body.request_key)).fetchone()
            reply = super().submit(token, project, body)
            if old is None:
                from .bastion_execution import ephemeral
                self.jobs.credentials.put(reply['id'], {'username': body.username, 'password': body.password.get_secret_value(), 'enable_secret': body.enable_secret.get_secret_value(), **ephemeral(body.bastion)})
            return reply


def verify_inputs(payload, *, probe_runtime=True, credentials=None, check=lambda: None):
    from .bastion_execution import verify as verify_bastion
    verify_bastion(payload.get('bastion'))
    try:
        from ..project import Project
        from ..project import ProjectError
        project = Project(Path(payload['project_root']))
        with project.locked(readonly=True) as db:
            project.meta(db)
            state = db.execute('SELECT current,pending FROM state WHERE id=1').fetchone()
            if state['pending'] or state['current'] != payload['state']['current']:
                invalid('公開台帳が変更されました。新しい対象で再確認してください。', 409)
        reviews = payload.get("inspection_peer_reviews")
        if probe_runtime and reviews:
            from ..collection_catalog import CatalogError
            from ..project_collections import ProjectCollections
            from ..runtime_locks import LockError
            from .inspection_peer_review import current_source_hash
            try:
                proof = current_source_hash(ProjectCollections(project.root), payload["state"]["current"])
            except (CatalogError, LockError):
                proof = None
            if not proof or {r["source_hash"] for r in reviews.values()} != {proof}:
                invalid("計画停止の照合に使用した台帳・Config が更新されました。点検対象を再確認してください。", 409)
        from ..lab_access import require_project_device_access
        lab=payload.get('lab_runtime')
        if probe_runtime and lab and payload.get('bastion'):
            from .bastion_execution import execution
            from types import SimpleNamespace
            if not credentials:
                raise WebUIError('WEBUI_CREDENTIAL_EXPIRED','踏み台の今回の認証が失効しました。新しい実行として再入力してください。',409)
            args = SimpleNamespace()
            with execution(args, payload, credentials, check):
                session, record = args._trusted_bastion
                context=require_project_device_access(project, hosts=payload['rows'], ssh_port=payload['ssh_port'],
                    route=session, route_record=record, expected_id=lab['id'])
        else:
            context=require_project_device_access(project,hosts=payload['rows'],ssh_port=payload['ssh_port'],
                route=payload.get('bastion'),expected_id=lab['id'] if lab else None,probe=probe_runtime)
        if context!=lab:
            invalid('固定した Lab 稼働 context が変更されています。再確認してください。',409)
        if payload.get('config_storage_policy') is not None:
            from .collection_catalog import storage_policy as read_config_storage
            if read_config_storage(project.root) != payload['config_storage_policy']:
                invalid('Config 保存設定が変更されました。新しい設定で再確認してください。', 409)
        known = read_private(Path(payload['known_hosts_path']), maximum=1024**2)
        if payload.get('known_hosts_selection'):
            from .ssh_keys import selected_known
            known = selected_known(known, payload.get('known_hosts_selection_rows', payload['rows']), payload['ssh_port'])
        if sha(known) != payload['known_hosts_sha256']:
            invalid('SSH ホスト鍵の登録が変更されています。再確認してください。', 409)
        source = payload.get('runtime_source')
        if source and load_runtime_config(source['path']).sha256 != source['sha256']:
            invalid('runtime 設定が変更されています。再確認してください。', 409)
    except (OSError, ProjectError) as exc:
        if isinstance(exc,ProjectError) and exc.code=='PROJECT_LAB_RUNTIME_UNCONFIRMED':
            raise WebUIError(exc.code,str(exc),409) from exc
        raise WebUIError('WEBUI_COLLECTION_INPUT', '固定した接続設定を確認してください。', 409) from exc


def fixed_cli_limitation(payload):
    if payload.get("inspection_maintenance", {}).get("windows"):
        return "計画停止を考慮した通常点検は WebUI で実行してください。"
    if payload.get('purpose') == 'after' and payload.get('bastion'):
        return '踏み台付き Web before の CLI への引継ぎは未対応です。after はこの Web 画面で実行してください。CLI で別途 before を収集した場合は、その change ID で CLI の after を実行できます。'
    return ''


def collection_options(folder, payload, argv, definitions):
    for option in ('--input-format', '--phase', '--transcript-timestamp-prefix'):
        if option in argv:
            i = argv.index(option)
            del argv[i:i+2]
    argv[1] = 'after' if payload['purpose'] == 'after' else 'before'
    argv += ['--collect', '--transport', 'ssh', '--username', payload['username'], '--ask-pass',
             '--workers', str(payload['workers']), '--ssh-port', str(payload['ssh_port']),
             '--ssh-known-hosts', str(folder / 'inputs/ssh_known_hosts'),
             '--runtime-config', str(folder / 'inputs/runtime.yaml'),
             '--target-hosts', ','.join(r['hostname'] for r in payload['rows']), '--target-hosts-match', 'exact']
    from .bastion_execution import cli_options
    argv += cli_options(payload.get('bastion'))
    seconds = payload.get("ds07_rt_profile", {}).get("convergence_timeout_seconds")
    if payload["purpose"] == "before" and seconds is not None:
        name = "route-convergence.yaml"
        definitions[name] = yaml.safe_dump({
            "api_version": "alred/v1",
            "kind": "HealthCheckProfile",
            "metadata": {"name": "adc-route-observation-timeout", "version": "1"},
            "spec": {"platforms": ["nxos"], "convergence": {"timeout_seconds": seconds}},
        }).encode()
        argv += ["--profile", str(folder / "inputs" / name)]
    if payload.get('use_enable'):
        argv += ['--ask-become-pass']
    if payload.get('roles_definition') is not None:
        definitions['roles.yaml'] = yaml.safe_dump(payload['roles_definition']).encode()
    for command in payload.get('extra_show_commands', []):
        argv += ['--extra-show-command', command]
    definitions['runtime.yaml'] = yaml.safe_dump(payload['runtime_document']).encode()
    if payload.get('cli_before'):
        source = payload['cli_before']
        for key, option in [('inventory', '--hosts'), ('policy', '--policy'), ('sites', '--sites'), ('mappings', '--mappings'), ('description_rules', '--description-rules'), ('roles', '--roles')]:
            if option in argv:
                position = argv.index(option)
                del argv[position:position + 2]
            if key in source['definitions']:
                name = 'cli-' + key + '.yaml'
                definitions[name] = source['definitions'][key].encode()
                argv += [option, str(folder / 'inputs' / name)]
    return argv, definitions


def cli_draft(inventory, jobs, token, project, body):
    from .offline_analysis import format_cli
    visible = inventory.read(token, project, body.scope_id)
    rows = {r['hostname']: r for r in visible['rows']}
    if not set(body.targets) <= rows.keys():
        invalid('選択範囲の公開台帳から対象機器を選んでください。', 403)
    if any(rows[h]['device_type'] not in {'nxos', 'eos'} for h in body.targets):
        invalid('NX-OS／EOS 機器を選択してください。')
    if any(ord(c) < 32 for c in body.username):
        invalid('機器ユーザー名を確認してください。')
    if body.purpose == "inspection":
        from .inspection_maintenance import effective, history, now, target_ids
        from .inspection_peer_review import peer_reviews
        with jobs.store.read_snapshot() as db:
            _, service = inventory.registered(db, project)
            records = history(db, project)
        if records:
            state, stamp = service.inspect(), now()
            if state["current"] != visible["current"] or state["pending"]:
                invalid("公開台帳が変更されました。対象機器を再選択してください。", 409)
            targets = target_ids(state, body.targets)
            reviews = peer_reviews(service, state, records, targets, stamp)
            windows = effective(records, state["current"], targets, stamp, reviews)
            if windows["windows"]:
                return dict(cli=None, message=fixed_cli_limitation({"inspection_maintenance": windows}))
    with jobs.store.transaction() as db:
        jobs.access(db, token)
        _, service = inventory.registered(db, project)
        if body.purpose == "inspection" and records != history(db, project):
            invalid("計画停止が変更されました。点検対象を再確認してください。", 409)
        bindings = inventory.bindings(db, project)
        fid = next((key for (kind, key), sid in bindings.items() if kind == 'fabric' and sid == body.scope_id), None)
        if not fid:
            scopes, _ = jobs.iam._graph(db, jobs.access(db, token)['user_id'])
            if scopes[body.scope_id]['kind'] == 'dci':
                invalid('DCI 固有の横断収集は未対応です。')
            from ..fabric_collection import partition
            groups = partition([rows[h] for h in sorted(set(body.targets))], visible['fabrics'])
            if not groups:
                invalid('Fabric に所属する対象機器を選択してください。')
            if body.purpose == 'after' and not body.cli_before_id:
                return dict(cli=None, message='CLI の一括 before の batch ID を入力してください。')
            if body.bastion is not None:
                return dict(cli=None, message='踏み台付き一括収集の簡易 CLI は未対応です。踏み台付き Web before の after は Web から実行してください。')
            argv = ['health-check', 'batch', '--project-dir', '.', '--phase', 'after' if body.purpose == 'after' else 'before', '--purpose', 'change' if body.purpose == 'before' else 'inspection']
            for group in groups:
                argv += ['--fabric-id', group['id']]
            for profile in body.profiles:
                argv += ['--profile', profile]
            if body.purpose == 'after':
                argv += ['--before-id', body.cli_before_id]
            if body.username.strip():
                argv += ['--username', body.username]
            from .collection_commands import validate_extra
            for command in validate_extra(body.extra_show_commands):
                argv += ['--extra-show-command', command]
            argv += ['--ask-pass', '--workers', str(body.workers), '--ssh-port', str(body.ssh_port), '--target-hosts', ','.join(sorted(set(body.targets)))]
            if body.use_enable:
                argv += ['--ask-become-pass']
            return dict(cli=format_cli(service.root, argv), message='Project ルートで一括実行します。Fabric を順に処理し、並列数は全体上限です。CLI 単独では settings/execution-policy.yaml の許可が別途必要です。Web のロール許可とは独立しています。')
        fabric = service.path(f'fabrics/{fid}')
        if not fabric.is_dir() or fabric.is_symlink():
            invalid('公開された Fabric ディレクトリを確認してください。', 409)
    profiles = sorted(set(body.profiles))
    if not profiles or not set(profiles) <= {'network-baseline-nxos', 'network-baseline-eos', 'nxos-overlay', 'route-diff-nxos', 'nxos-route-leak'}:
        invalid('確認する profile を選んでください。')
    if body.purpose == 'after' and not body.cli_before_id and body.bastion is not None:
        return dict(cli=None, message=fixed_cli_limitation(dict(purpose='after', bastion=True)))
    if body.purpose == 'after' and not body.cli_before_id:
        return dict(cli=None, message='CLI で取得した before の change ID を入力してください。Web の before を再現する場合は、入力確認後の固定入力コマンドを使用します。')
    argv = ['health-check', 'after' if body.purpose == 'after' else 'before', '--collect', '--hosts', 'hosts.yaml']
    if body.purpose == 'after':
        argv += ['--change-id', body.cli_before_id]
    else:
        argv += ['--purpose', 'inspection' if body.purpose == 'inspection' else 'change']
    for profile in profiles:
        argv += ['--profile', profile]
    argv += ['--transport', 'ssh']
    if body.username.strip():
        argv += ['--username', body.username]
    from .collection_commands import validate_extra
    for command in validate_extra(body.extra_show_commands):
        argv += ['--extra-show-command', command]
    argv += ['--ask-pass', '--workers', str(body.workers), '--ssh-port', str(body.ssh_port), '--target-hosts', ','.join(sorted(set(body.targets))), '--target-hosts-match', 'exact', '--operations-root', 'operations']
    if body.use_enable:
        argv += ['--ask-become-pass']
    if body.bastion is not None:
        from .bastion_execution import cli_options
        from ..ssh_bastion import load, BastionError
        try:
            path = jobs.store.state / 'ssh-bastion-profiles.yaml'
            document, _ = load(path)
            route = document['ssh_routes'][body.bastion.route_id]
            profile = document['ssh_profiles'][route['hops'][0]]
            username = body.bastion.username if body.bastion.method == 'runtime-password' else profile.get('username', '')
            if body.bastion.method == 'runtime-password' and not username:
                return dict(cli=None, message='踏み台ユーザー名を入力してください。パスワード入力は CLI 表示に不要です。')
            argv += cli_options(dict(record=dict(source_path=str(path), route_id=body.bastion.route_id), method=body.bastion.method, username=username))
        except (KeyError, BastionError):
            invalid('踏み台経路の登録を確認してください。', 409)
    return dict(cli=format_cli(fabric, argv), message='選択 Fabric のディレクトリで実行します。ユーザー名未入力時は CLI の既定設定（.env など）を使い、パスワードは対話入力します。')
