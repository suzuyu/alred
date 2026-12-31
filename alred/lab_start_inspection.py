"""Registered transfer pre-start inspection. Never deploy, load, pull or bind."""
from datetime import datetime, timezone
import time

import yaml

from .clab_environment import LocalProbeRunner, ProbeError, probe
from .clab_ssh_probe import SSHProbeRunner
from .evidence_yaml import load_manifest
from .lab_image_preflight import LocalImageRunner, SSHImageRunner, freeze
from .lab_runtime_observation import context
from .lab_runtime_probe import LocalRuntimeRunner, SSHRuntimeRunner, inspect


class InspectionTimeout(ProbeError):
    def __init__(self, phase):
        self.code = 'CLAB_START_TIMEOUT_' + phase
        super().__init__('起動前確認が 120 秒を超えました。転送済みの記録から再確認してください。')


class EnvironmentUnconfirmed(ProbeError):
    code = 'CLAB_START_ENVIRONMENT_UNCONFIRMED'


class Budget:
    """Use one deadline across the existing bounded, fixed command runners."""
    def __init__(self, runner, checkpoint, remaining, before=None):
        self.runner, self.checkpoint, self.remaining = runner, checkpoint, remaining
        self.before = before or checkpoint

    def __getattr__(self, name):
        return getattr(self.runner, name)

    @property
    def timeout(self):
        return self.runner.timeout

    @timeout.setter
    def timeout(self, value):
        self.runner.timeout = value

    def __call__(self, name, argv):
        self.before()
        previous = self.runner.timeout
        remaining = self.remaining()
        if remaining <= 0:
            self.checkpoint()
        self.runner.timeout = min(previous, remaining)
        try:
            value = self.runner(name, argv)
        except ProbeError:
            self.checkpoint()
            raise
        except TimeoutError:
            self.checkpoint()
            raise ProbeError('起動前確認のコマンドが時間内に応答しませんでした。') from None
        finally:
            self.runner.timeout = previous
        self.checkpoint()
        return value


def inspect_start(server, request, bundle, directory, *, verify, revalidate,
                  check=lambda: None, session=None, runners=None,
                  monotonic=time.monotonic, now=lambda: datetime.now(timezone.utc)):
    """Caller has verified a completed receipt and the original execution copy.

    The report is an observation, never a deploy authorization. In particular,
    the original TAG-based manual deploy remains outside our send boundary.
    """
    deadline = monotonic() + 120
    phase = 'COPY'
    rejected = None

    def checkpoint():
        if rejected is not None:
            raise rejected
        check()
        if monotonic() >= deadline:
            raise InspectionTimeout(phase)

    def authorized():
        nonlocal rejected
        checkpoint()
        try:
            revalidate()
        except (ValueError, OSError) as exc:
            # Optional probes can treat parse and transport failures as UNKNOWN.
            # A rejected generation or grant must abort even if wrapped by SSH.
            rejected = exc
            raise
        checkpoint()

    authorized(); verify(); checkpoint()
    document = bundle['manifest']
    if document.get('execution_directory') != str(directory) or not document.get('runtime_name'):
        raise ProbeError('検証済み実行コピーの配置先・runtime 名が必要です。')
    source = (bundle['folder'] / 'topology.clab.yaml').read_bytes()
    from .lab_bundle_endpoints import SCRIPT, check_runtime_script
    script = next((item['sha256'] for item in document['files'] if item['path'] == SCRIPT), None)
    try:
        topology = load_manifest(source)
        nodes = topology['topology']['nodes']
    except (ValueError, TypeError, KeyError, RecursionError, yaml.YAMLError) as exc:
        raise ProbeError('起動前 topology の YAML・重複 key・alias を確認してください。') from exc
    try:
        check_runtime_script(script, nodes, topology.get('mgmt'))
    except ValueError as exc:
        raise ProbeError(str(exc)) from exc
    from .lab_start_resources import Local, Remote, evaluate
    resource_runner = None
    before = authorized
    if runners is None:
        options = dict(endpoint=server['docker_endpoint'], check=checkpoint)
        resource_runner = Remote(session, **options) if session else Local(**options)
        if session:
            runners = (SSHProbeRunner(session, **options), SSHImageRunner(session, **options),
                       SSHRuntimeRunner(session, runtime_name=document['runtime_name'], **options))
        else:
            runners = (LocalProbeRunner(**options), LocalImageRunner(**options),
                       LocalRuntimeRunner(runtime_name=document['runtime_name'], **options))
        # Include direct filesystem and kind queries that bypass __call__.
        # Polls only check worker authority, cancellation and the deadline.
        for transport in (*runners, resource_runner):
            transport.before_command = authorized
        before = checkpoint
    if not isinstance(runners, tuple) or len(runners) != 3:
        raise ProbeError('固定した環境・Image・runtime の確認 runner が必要です。')
    def bounded_runner(run):
        return Budget(run, checkpoint, lambda: deadline-monotonic(), before)
    bounded = [bounded_runner(run) for run in runners]
    details = {}
    def capture(name, argv):
        import json
        reply = bounded[0](name, argv)
        if name == 'docker_info' and reply.get('returncode') == 0:
            try:
                info = json.loads(reply['stdout'])
                if isinstance(info, dict):
                    details.update({k: info[k] for k in ('NCPU','MemTotal','DockerRootDir') if k in info})
            except (ValueError, KeyError, RecursionError, TypeError):
                pass  # probe validates the mandatory fields separately
        return reply
    phase = 'ENVIRONMENT'
    snapshot = probe(capture, server_id=server['id'], revision=server['revision'],
                     endpoint=server['docker_endpoint'], check=checkpoint, now=now)
    checkpoint()
    if snapshot['state'] != 'CONFIRMED':
        raise EnvironmentUnconfirmed('実行サーバーの Containerlab・Docker・Image 一覧を確認できません。状態を再取得してください。')
    phase = 'IMAGES'
    fixed = freeze(source, snapshot, bounded[1], revalidate=authorized, check=checkpoint)
    phase = 'RESOURCES'
    if "bridge" in topology.get("mgmt", {}):
        from .project import load_text
        from .lab_management import external_nodes, management, topology_management
        try:
            spec = load_text((bundle["folder"] / "lab-transform-parameters.yaml").read_text())["spec"]
            selection = spec["management"]["external"]
            if (topology_management(management(selection)) != topology["mgmt"]
                    or selection["assignments"] != external_nodes(topology)[0]):
                raise ValueError
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ProbeError("外部管理網と固定 IP の定義を確認できません。") from exc
        details["external"] = selection
    run = bounded_runner(resource_runner) if resource_runner and details else None
    resources = evaluate(topology, details, directory, run)
    authorized()
    phase = 'RUNTIME'
    observation = inspect(bounded[2], topology,
                          context=context(server, request, document, directory), kind_managed=True, check=before, now=now)
    if observation['daemon_id'] != fixed['record']['daemon_id']:
        raise ProbeError('Image 確認後に Docker daemon が変わりました。起動せずに再確認してください。')
    # TAGs and daemon can change while reading runtime. Verify them once more.
    phase = 'FINAL'
    final = freeze(source, snapshot, bounded[1], revalidate=authorized, check=checkpoint)
    if final != fixed:
        raise ProbeError('起動前確認中に Image の内容が変わりました。起動せずに再確認してください。')
    verify(); authorized()
    mismatches = []
    for node in observation['nodes']:
        selected = fixed['record']['nodes'][node['hostname']]
        expected = fixed['record']['images'][selected['reference']]['id']
        if node['image_id'] != expected:
            mismatches.append(dict(hostname=node['hostname'], observed_image_id=node['image_id'], expected_image_id=expected))
    report=dict(schema_version=1, phase='START_INSPECTED',
                state='NO_EXISTING_RUNTIME' if observation['state']=='NOT_STARTED' else 'EXISTING_RUNTIME',
                context=observation['context'], observed_at=now().isoformat(),
                resources=resources, environment=snapshot, images=fixed['record'], runtime=observation,
                runtime_image_mismatches=mismatches,
                runtime_ready=False, execution_authorized=False, binding_updated=False,
                manual_start_requires_recheck=True,
                warnings=['この確認は起動許可ではありません。手動起動直前に TAG・資源・管理ネットワーク・他 Lab との競合を確認してください。',
                          '起動後は元の転送に対する稼働状態を照会してください。起動済みなら再 deploy せず、停止・更新範囲を確認してください。'])
    if any(row.get("cluster") for row in report["images"]["nodes"].values()):
        report["manual_start_requires_recheck"]=False
        report["warnings"]=["kind には専用の実行先が必要です。既存の kind 網やクラスタがある場合は起動を保留します。"]
    from .lab_lifecycle import startup_hash
    report['startup_hash']=startup_hash(report)
    return report
