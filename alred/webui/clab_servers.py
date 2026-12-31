"""Admin HTTP adapter for the shared Containerlab server registry."""
import json
import secrets
import shlex
from alred import clab_servers as common
from .config import WebUIError
from .store import iso


def translated(error):
    status = 409 if error.code == 'CLAB_SERVER_CONFLICT' else 404 if error.code == 'CLAB_SERVER_NOT_FOUND' else 422
    return WebUIError(error.code, str(error), status)


def _registry_versions(db):
    # Never fetch the (potentially large) probe result again under the audit lock.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clab_servers'").fetchone():
        return []
    return db.execute("""
        SELECT s.id, s.revision, json_extract(s.config, '$.cpu_policy.revision') AS cpu_revision, p.id AS probe_id, p.state
        FROM clab_servers s LEFT JOIN clab_probes p ON p.id=(
            SELECT id FROM clab_probes WHERE server_id=s.id ORDER BY id DESC LIMIT 1
        ) ORDER BY s.id
    """).fetchall()


def _projects(db):
    return db.execute("""
        SELECT s.id, s.name, coalesce(i.metadata_id,s.id) AS ssh_identity, r.root, s.revision
        FROM scopes s LEFT JOIN project_identities i ON i.scope_id=s.id
        LEFT JOIN project_registry r ON r.scope_id=s.id
        WHERE s.kind='project' ORDER BY s.name,s.id
    """).fetchall()


def view(jobs, token):
    # A running probe can finish during a poll. Rebuild once outside the audit lock.
    for _ in range(2):
        result = _read_listing(jobs, token)
        if result is not None:
            return result
    raise WebUIError("CLAB_SERVER_CONFLICT", "診断が更新されています。一覧を再取得してください。", 409)


def _read_listing(jobs, token):
    from ..clab_sharing import overview

    store = jobs.store
    action = "clab.servers.read"
    with store.administrator_snapshot(token, action) as (db, actor):
        versions = _registry_versions(db)
        servers = [common.view(db, row["id"], include_cpu=True) for row in versions]
        # Trial and placement snapshots identify the target independently of CPU admission.
        policies = [item["server"].pop("cpu_policy", None) for item in servers]
        registered = _projects(db)
    projects = [dict(id=r["id"], name=r["name"], ssh_identity=r["ssh_identity"]) for r in registered]
    # Each lookup finishes before inspecting files. No open cursor may span this I/O.
    with store.read_connection() as db:
        # Registry revision alone does not pin a shared SSH definition or trust file.
        from .bastion_execution import verify
        from .clab_connection import project_context
        for item in servers:
            if item['server']['transport'] == 'ssh' and item['environment_confirmed']:
                fixed = item['latest']['result'].get('server_connection')
                try:
                    if not fixed:
                        raise WebUIError('SSH_ROUTE_CHANGED', '接続経路の固定情報がありません。', 409)
                    ident, root = project_context(jobs, db, item['server'], fixed['project'])
                    if ident != fixed['record']['project'] or root != fixed['project_root']:
                        raise WebUIError('CLAB_SERVER_CONFLICT', 'Project が変更されています。', 409)
                    verify(fixed)
                except WebUIError:
                    item['environment_confirmed'] = False
        overview(db, store.path, servers, projects)
        trials = _trial_rows(db, actor["user_id"])
        validated = latest_trials(jobs, db, actor["user_id"], servers, trials)

    with store.transaction("clab_servers") as db:
        current, failure = store._administrator(db, token, action)
        if not failure:
            latest = _registry_versions(db)
            if (current["user_id"] != actor["user_id"] or registered != _projects(db)
                    or [(r["id"], r["revision"]) for r in versions] != [(r["id"], r["revision"]) for r in latest]
                    or (validated and trials != _trial_rows(db, current["user_id"]))
                    or any(not jobs.permitted(db, current["user_id"], payload) for payload in validated)):
                raise WebUIError("CLAB_SERVER_CONFLICT", "確認中に登録や診断が変わりました。一覧を再取得してください。", 409)
            if versions != latest:
                return None
            if not versions:
                common.initialize(db)
            store.audit(db, actor["user_id"], action, "success")
    if failure:
        raise failure
    for item, policy in zip(servers, policies):
        if policy is not None:
            item["server"]["cpu_policy"] = policy
    return dict(items=servers, projects=projects, store_path=str(store.path), probe_available=True, probe_transports=['local', 'ssh'])


def trial_view(jobs,token,ident,project,pattern,method,choice,**options):
    from ..clab_trials import preview
    from ..clab_smoke import lab
    from .clab_connection import project_context
    with jobs.store.transaction() as db:
        actor,failure=jobs.store._administrator(db, token, "clab.servers.read")
        if failure:raise failure
        if not jobs.lab_scope_allowed(db,actor["user_id"],dict(project=project)):
            raise WebUIError("CLAB_SERVER_DENIED","lab Project のオーナー権限が必要です。",403)
        try:
            server=common.get(db,ident)
            identity,root=project_context(jobs,db,server,project)
            lab(root,identity)
            plan=dict(stage="smoke",action="preview",pattern=pattern)
            plan.update({k:v for k,v in options.items() if v is not None})
            if method is not None:plan["method"]=method
            if choice is not None:plan["choice"]=choice
            from .. import lab_management as networks
            networks.initialize(db)
            result = preview(db,server,project,identity,plan)
            result["networks"] = [p["network"] for p in networks.profiles(db)
                if p["server"] == ident and networks.available(db,p)] if server["transport"] == "ssh" else []
            return result
        except common.ServerError as exc:
            raise translated(exc) from exc


def save(store, token, body, ip):
    from contextlib import ExitStack
    from ..clab_sharing import changing

    def operation(db, actor):
        common.initialize(db)
        try:
            value = common.validate(body['config'])
            if body.get('ssh_revision'):
                from ..ssh_bastion import load, BastionError
                try:
                    doc, revision = load(store.state / 'ssh-bastion-profiles.yaml')
                except BastionError as exc:
                    raise WebUIError('CLAB_SERVER_CONFLICT', 'SSH 定義を再読込してください。', 409) from exc
                if revision != body['ssh_revision'] or value['ssh_profile'] not in doc['ssh_profiles']:
                    raise WebUIError('CLAB_SERVER_CONFLICT', 'SSH 接続先が変更されました。再読み込みして確認してください。', 409)
            if value['allowed_projects'] != ['*']:
                for ident in value['allowed_projects']:
                    if db.execute("SELECT 1 FROM scopes WHERE id=? AND kind='project'", (ident,)).fetchone() is None:
                        raise WebUIError('CLAB_SERVER_INVALID', '登録済み Project を選択してください。', 422)
            for profile in value.get('kind_profiles',[]):
                for ident in profile["projects"]:
                    if ident!="*" and db.execute("SELECT 1 FROM scopes WHERE id=? AND kind='project'",(ident,)).fetchone() is None:
                        raise WebUIError('CLAB_SERVER_INVALID', '取得環境には登録済み Project を選択してください。', 422)
            if body['revision'] == 0 and db.execute('SELECT count(*) FROM clab_servers').fetchone()[0] >= 1000:
                raise WebUIError('CLAB_SERVER_INVALID', '実行サーバーの登録上限は 1,000 件です。', 422)
            if body["revision"]:
                locks.enter_context(changing(store.path, body['id']))
            server = common.save(db, body['id'], value, expected_revision=body['revision'],
                                 actor=actor['user_id'], at=iso(store.clock()))
            server = common.get(db, body['id'], include_cpu=True)
            return server, dict(server_id=server['id'], revision=server['revision'], cpu_policy=common.cpu_policy(server),
                                transport=server['transport'], enabled=server['enabled'])
        except common.ServerError as exc:
            raise translated(exc) from exc
    with ExitStack() as locks:
        return store._admin_mutation(token, body['current_password'], body['reason'], ip,
                                     'clab.servers.update', operation)


def submit_probe(jobs, token, body, ip):
    from ..collection_catalog import encoded, sha
    from .audit_usage import require_capacity
    store = jobs.store
    created = False
    setup = None
    action = "clab.probe.accept"
    if hasattr(body, "plan"):
        from ..clab_setup import validate
        try:
            setup = validate(body.plan)
        except common.ServerError as exc:
            raise translated(exc) from exc
        action = "clab.setup.create" if body.confirmation else "clab.setup.inspect"
    if setup and setup.get("provision"):
        action = "clab.setup.operator.apply" if body.confirmation else "clab.setup.operator.preview"
    smoke = setup and setup["stage"]=="smoke"
    if smoke:
        from ..clab_smoke import MUTATIONS
        action="clab.smoke."+setup["action"]
        if setup["action"]=="preview" or not body.project_id or (setup["action"] in MUTATIONS)!=bool(body.confirmation):
            raise WebUIError("CLAB_SERVER_DENIED","lab Project と操作の確認値を確認してください。",403)
    def operation(db, actor):
        nonlocal created
        common.initialize(db)
        try:
            server = common.get(db, body.id)
        except common.ServerError as exc:
            raise translated(exc) from exc
        if not server['enabled'] or server['revision'] != body.revision:
            raise WebUIError('CLAB_SERVER_CONFLICT', '登録が変更・無効化されています。', 409)
        if setup and setup.get("provision"):
            from ..clab_operator import authorize
            try:
                authorize(server, setup)
            except common.ServerError as exc:
                raise translated(exc) from exc
        from .clab_connection import prepare
        local_scope = None
        if setup is not None and server["transport"] == "local" and body.project_id:
            from .clab_connection import project_context
            ident, root = project_context(jobs, db, server, body.project_id)
            local_scope = dict(project=body.project_id, identity=ident, root=root)
        connection = prepare(jobs, db, server, None if local_scope else body.project_id, body.bastion)
        expected_ssh = getattr(body, "ssh_revision", None)
        if expected_ssh is not None and (
            not connection or connection["record"]["source_sha256"] != expected_ssh
        ):
            raise WebUIError("CLAB_SERVER_CONFLICT", "SSH 定義が変更されました。接続先を再確認してください。", 409)
        inputs = dict(server=body.id, revision=body.revision, connection=connection)
        if setup is not None:
            if smoke:
                if not jobs.lab_scope_allowed(db,actor["user_id"],dict(project=body.project_id)):
                    raise WebUIError("CLAB_SERVER_DENIED","lab Project のオーナー権限が必要です。",403)
                from ..clab_smoke import lab
                try:
                    lab(connection["project_root"] if connection else local_scope["root"],connection["record"]["project"] if connection else local_scope["identity"])
                except common.ServerError as exc:
                    raise translated(exc) from exc
                if "pattern" in setup:
                    from ..clab_trials import preview
                    try:
                        preview(db,server,body.project_id,connection["record"]["project"] if connection else local_scope["identity"],setup)
                    except common.ServerError as exc:
                        raise translated(exc) from exc
                inputs["reason"]=body.reason
            if not smoke and body.confirmation and not setup.get("provision") and (not server.get("allow_create_root") or setup["stage"] != "diagnose"
                    or setup["account"] != "existing"):
                raise WebUIError("CLAB_SERVER_DENIED", "作業ディレクトリの作成が許可されていません。", 403)
            inputs.update(setup=setup, confirmation=body.confirmation, local_scope=local_scope)
        fingerprint = sha(encoded(inputs))
        previous = db.execute('SELECT * FROM jobs WHERE actor=? AND project IS NULL AND request_key=?', (actor['user_id'], body.request_key)).fetchone()
        if previous:
            if previous['request_hash'] != fingerprint:
                raise WebUIError('CLAB_SERVER_CONFLICT', '同じ受付キーで確認先が変わりました。', 409)
            return jobs.public(previous), dict(job=previous['id'], replay=True)
        if db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= 100 or db.execute("SELECT count(*) FROM jobs WHERE actor=? AND state='queued'", (actor['user_id'],)).fetchone()[0] >= 10:
            raise WebUIError('WEBUI_JOB_LIMIT', '待機ジョブの上限です。', 429)
        require_capacity(store, additional_bytes=16 * 1024**2)
        ident, now = secrets.token_hex(16), store.clock()
        payload = dict(kind='clab-server-probe', server=server, owner=actor['user_id'], rows=[],
                       required_scopes=[], state=dict(current=None), server_connection=connection)
        if setup is not None:
            payload.update(kind="clab-server-setup", setup=setup, confirmation=body.confirmation,
                           mutation=bool(body.confirmation), local_scope=local_scope)
        if smoke:
            if setup.get("nonce") and db.execute("SELECT 1 FROM jobs WHERE json_extract(payload,'$.smoke_id')=?", (setup["nonce"],)).fetchone():
                raise WebUIError("CLAB_SERVER_CONFLICT","承認済みの試験です。履歴を確認してください。",409)
            payload.update(smoke_project=body.project_id, smoke_reason=body.reason,
                           smoke_id=setup.get("test_id") or setup.get("nonce") or secrets.token_hex(16),
                           mutation=bool(body.confirmation) or setup["action"] == "run")
        db.execute("INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,NULL,?,?,?,'queued',?,?)",
                   (ident, actor['user_id'], body.request_key, fingerprint, json.dumps(payload), now, now))
        created = True
        return jobs.public(db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()), dict(job=ident, server_id=body.id, revision=body.revision)
    # Do not let the supervisor take a queued job before its one-shot secrets exist.
    with jobs.credentials.mutex:
        reply = store._admin_mutation(token, body.current_password, body.reason, ip, action, operation)
        if created and body.bastion is not None:
            from .bastion_execution import ephemeral
            jobs.credentials.put(reply[1]['id'], ephemeral(body.bastion))
        return reply


def execute_probe(jobs, folder, payload, check, credentials=None):
    from ..clab_environment import LocalProbeRunner, probe
    from ..collection_catalog import encoded
    from .config import atomic_private
    from .offline_analysis import publish
    if payload.get("onboard"):
        from .clab_onboarding import execute
        return execute(jobs, folder, payload, check, credentials)
    store, server = jobs.store, payload['server']
    check()
    def checked():
        check()
        with store.read_snapshot() as db:
            if payload.get("smoke_project") and not jobs.permitted(db,payload["owner"],payload,execution=True):
                raise WebUIError("CLAB_SERVER_DENIED","試験の実行権限が変更されました。",403)
            current = common.get(db, server['id'])
            if current != server or not current['enabled']:
                raise WebUIError('CLAB_SERVER_CONFLICT', '確認中に登録が変更されました。再確認してください。', 409)
            connection = payload.get('server_connection')
            if connection:
                from .clab_connection import project_context
                from .bastion_execution import verify
                ident, root = project_context(jobs, db, server, connection['project'], expected_root=connection['project_root'])
                if ident != connection['record']['project'] or root != connection['project_root']:
                    raise WebUIError('CLAB_SERVER_CONFLICT', '確認中に Project の登録が変更されました。', 409)
                verify(connection)
    setup = payload["kind"] == "clab-server-setup"
    if setup and payload["setup"]["stage"] in ("connect","smoke"):
        result = inspect_server(jobs, payload, checked, credentials)
        return publish_setup(jobs, folder, payload, checked, result)
    with store.transaction("clab-probe",timeout=60) as db:
        common.initialize(db)
        try:
            ident = common.begin_probe(db, server['id'], revision=server['revision'], actor=payload['owner'], at=iso(store.clock()))
        except common.ServerError as exc:
            raise translated(exc) from exc
    try:
        if setup:
            result = inspect_server(jobs, payload, checked, credentials)
            snapshot = result.pop("environment")
            snapshot["preparation"] = result["preparation"]
            if "system" in result:
                from ..clab_sharing import capacity
                snapshot["capacity"] = capacity(result)
                snapshot["docker_path"] = result.get("docker_path")
        else:
            from .clab_connection import execution
            from ..clab_ssh_probe import SSHProbeRunner
            with execution(jobs, payload.get('server_connection'), server, credentials, checked) as session:
                runner = (SSHProbeRunner(session, endpoint=server['docker_endpoint'], check=checked) if session
                          else LocalProbeRunner(endpoint=server['docker_endpoint'], check=checked))
                snapshot = probe(runner, server_id=server['id'], revision=server['revision'],
                                 endpoint=server['docker_endpoint'], check=checked)
                if session:
                    snapshot["ssh_server"] = session.description()
        if payload.get("server_connection"):
            snapshot["server_connection"] = payload["server_connection"]
    except Exception:
        # Record incomplete observation, then propagate cancellation or the original failure.
        snapshot = dict(schema_version=1, server_id=server['id'], revision=server['revision'], state='INCOMPLETE',
                        runtime_ready=False, image_inventory_complete=False, images=[], error_code='CLAB_PROBE_INTERRUPTED')
        with store.transaction("clab-probe",timeout=60) as db:
            common.finish_probe(db, ident, snapshot, actor=payload['owner'], at=iso(store.clock()))
        raise
    with store.transaction("clab-probe",timeout=60) as db:
        common.finish_probe(db, ident, snapshot, actor=payload['owner'], at=iso(store.clock()))
    if setup:
        return publish_setup(jobs, folder, payload, checked, result)
    atomic_private(folder / 'environment.json', encoded(snapshot))
    cli = shlex.join(['alred', 'clab-server', 'probe', '--server-id', server['id'],
                     '--server-revision', str(server['revision']), '--docker-endpoint', server['docker_endpoint']])
    connection = payload.get('server_connection')
    if connection:
        from .bastion_execution import cli_options
        cli = (f"cd {shlex.quote(connection['project_root'])}\n" + cli + ' ' + shlex.join(cli_options(connection))
               if connection['cli_allowed'] else '')
    return publish(folder, payload, checked, 'environment.json', cli, dict(environment_state=snapshot['state']), archive=False)


def inspect_server(jobs, payload, checked, credentials):
    from ..clab_setup import execute, registry_inputs, runner_for
    from ..ssh_bastion import load
    from .clab_connection import execution

    store, server, connection = jobs.store, payload["server"], payload["server_connection"]
    checked()

    def resources():
        checked()
        profiles = load(store.state / "ssh-bastion-profiles.yaml")[0]["ssh_profiles"] if connection else {}
        with store.read_snapshot() as db:
            return registry_inputs(db, server, profiles)

    local_scope = payload.get("local_scope")
    if local_scope:
        from .clab_connection import project_context
        base_check = checked
        def checked():
            base_check()
            with store.read_snapshot() as db:
                ident, _ = project_context(jobs, db, server, local_scope["project"], expected_root=local_scope["root"])
                if ident != local_scope["identity"]:
                    raise WebUIError("CLAB_SERVER_CONFLICT", "Project を再確認してください。", 409)
    project = (connection or local_scope or {}).get("project")
    plan = payload["setup"]

    def audit(state):
        checked()
        with store.transaction("clab-probe",timeout=60) as db:
            if common.get(db, server["id"]) != server:
                raise WebUIError("CLAB_SERVER_CONFLICT", "登録を再確認してください。", 409)
            db.execute("INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)",
                       (payload["owner"], "setup.operator." + state, server["id"], server["revision"], iso(store.clock())))

    with execution(jobs, connection, server, credentials, checked) as session:
        context = ["web", payload["owner"], connection, local_scope]
        if plan["stage"]=="smoke":
            from ..clab_smoke import execute as smoke, lab
            def guard():
                checked()
                lab(connection["project_root"] if connection else local_scope["root"],connection["record"]["project"] if connection else local_scope["identity"])
            return smoke(runner_for(session,server,guard),server,plan,payload["confirmation"],context,store.path,resources,project,session=session,
                         directory=connection["project_root"] if connection else local_scope["root"],
                         connection=connection["record"] if connection else None,lock_root=jobs.lock_path,
                         reason=payload["smoke_reason"], assigned_id=payload.get("smoke_id"),
                         identity=connection["record"]["project"] if connection else local_scope["identity"])
        result = execute(runner_for(session, server, checked), server, plan, payload["confirmation"],
                         context, store.path, resources, project, audit=audit if plan.get("provision") else None)
        if session and "environment" in result:
            result["environment"]["ssh_server"] = session.description()
    checked()
    return result


def publish_setup(jobs, folder, payload, checked, result):
    from ..collection_catalog import encoded
    from .bastion_execution import cli_options
    from .config import atomic_private
    from .offline_analysis import publish
    store, server, connection = jobs.store, payload["server"], payload["server_connection"]
    plan, local_scope = payload["setup"], payload.get("local_scope")
    result["observed_at"] = iso(store.clock())
    atomic_private(folder / "setup.json", encoded(result))
    # Do not replay a write or copy a Web confirmation to another origin.
    cli = ""
    if not connection or connection["cli_allowed"]:
        extra=[]
        if plan["stage"]=="smoke":
            # CLI authorizations are deliberately separate. Never replay a Web operation.
            if result.get("selection"):
                selected = result["selection"]
                plan = dict(stage="smoke", action="preview", pattern=result["pattern"], method=selected["method"])
                if selected.get("tag_comments"):
                    plan["choice"] = selected["key"]
                    if selected.get("linux"):
                        plan.update(linux_choice=selected["linux"]["key"], linux_method=selected["linux"]["method"])
                    for key, source in selected.get("sources", {}).items():
                        if source == "今回のみ":
                            plan[key] = selected["allocation"][key]
            else:
                plan = dict(stage="smoke", action="prepare")
            extra=["--reason","動作確認"]
        cli = shlex.join(["alred", "clab-server", "setup",*extra, "--store", str(store.path),
                          "--server-id", server["id"], "--server-revision", str(server["revision"]),
                          "--plan", json.dumps(plan, ensure_ascii=False), *cli_options(connection)])
        if connection or local_scope:
            directory = connection["project_root"] if connection else local_scope["root"]
            cli = f"cd {shlex.quote(directory)} &&\n" + cli
    summary=dict(setup_stage=plan["stage"], created=result["created"])
    if plan["stage"]=="smoke":
        summary.update(pattern=result.get("pattern","linux"),image_ids={k:v.get("id") for k,v in result["fixed"]["images"]["images"].items()},
                       test_id=result["test_id"], passed=result.get("passed", False), server_id=server["id"], smoke_project=payload["smoke_project"], phase=result["phase"])
    return publish(folder, payload, checked, "setup.json", cli,summary, archive=False)


def _trial_rows(db, actor):
    return db.execute("""
        SELECT id, payload, result, state, updated FROM jobs WHERE rowid IN (
            SELECT max(rowid) FROM jobs WHERE actor=? AND project IS NULL
            AND json_extract(payload,'$.smoke_project') IS NOT NULL
            GROUP BY json_extract(payload,'$.server.id'),json_extract(payload,'$.smoke_project'),
            coalesce(json_extract(result,'$.pattern'),json_extract(payload,'$.setup.pattern'),'linux'))
            ORDER BY rowid DESC
        """, (actor,)).fetchall()


def latest_trials(jobs, db, actor, servers, rows):
    """A later incomplete test supersedes an earlier pass. Do not expose other owners."""
    from .bastion_execution import verify
    from .clab_connection import project_context
    from ..clab_smoke import lab
    from ..project import ProjectError

    items = {item["server"]["id"]: item for item in servers}
    validated = []
    for row in rows:
        payload = json.loads(row["payload"])
        server = payload["server"]
        item = items.get(server["id"])
        if (not item or item["server"] != server or row["state"] != "succeeded"
                or not jobs.permitted(db, actor, payload)):
            continue
        summary = json.loads(row["result"] or "{}")
        if (summary.get("passed") is not True or summary.get("phase") != "removed"
                or summary.get("test_id") != payload.get("smoke_id")):
            continue
        project = payload["smoke_project"]
        connection = payload["server_connection"]
        local = payload.get("local_scope")
        try:
            identity, root = project_context(jobs, db, server, project)
            if connection:
                if identity != connection["record"]["project"] or root != connection["project_root"]:
                    continue
                verify(connection)
            elif not local or (identity, root) != (local["identity"], local["root"]):
                continue
            lab(root, identity)
        except (WebUIError, common.ServerError, ProjectError):
            continue
        validated.append(payload)
        pattern=summary.get("pattern","linux")
        latest=((item.get("latest") or {}).get("result") or {}).get("images") or []
        current={v["repository"]+":"+v["tag"]:v["image_id"] for v in latest}
        stale=any(v and current.get(k)!=v for k,v in summary.get("image_ids",{}).items())
        item.setdefault("trial_passes",[]).append(dict(pattern=pattern,project=project,at=iso(row["updated"]),stale=stale))
        if pattern=="linux" and not stale:
            item.setdefault("smoke_pass",dict(project=project,at=iso(row["updated"])))

    return validated


def trial_progress(store, payload, reply=None):
    from .config import read_private
    import re

    tid = payload["smoke_id"]
    if not re.fullmatch("[0-9a-f]{32}", tid):
        return None
    path = store.path.parent / "lab-lifecycle" / "smoke" / tid / "state.json"
    try:
        if not path.exists():
            path=path.with_name("transfer.json")
        if path.resolve(strict=True) != path:
            return None
        state = json.loads(read_private(path, 131072, single_link=True))
    except (OSError, ValueError, WebUIError):
        return None
    if (isinstance(state, dict) and state.get("project") == payload["smoke_project"]
            and state.get("server_id") == payload["server"]["id"] and state.get("test_id") == tid
            and state.get("revision") == payload["server"]["revision"]):
        if reply is not None and state.get("guests"):
            reply["smoke_guests"]=state["guests"]
        return state.get("phase")
    return None
