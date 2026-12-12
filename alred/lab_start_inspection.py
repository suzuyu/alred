"""Registered transfer pre-start inspection. Never deploy, load, pull or bind."""
from datetime import datetime, timezone
import time

from .clab_environment import LocalProbeRunner, ProbeError, probe
from .clab_ssh_probe import SSHProbeRunner
from .evidence_yaml import load_manifest
from .lab_image_preflight import LocalImageRunner, SSHImageRunner, freeze
from .lab_runtime_observation import context
from .lab_runtime_probe import LocalRuntimeRunner, SSHRuntimeRunner, inspect


class Budget:
    """Use one deadline across the existing bounded, fixed command runners."""
    def __init__(self, runner, checkpoint, remaining):
        self.runner, self.checkpoint, self.remaining = runner, checkpoint, remaining

    def __getattr__(self, name):
        return getattr(self.runner, name)

    def __call__(self, name, argv):
        self.checkpoint()
        previous = self.runner.timeout
        self.runner.timeout = min(previous, self.remaining())
        try:
            value = self.runner(name, argv)
            self.checkpoint()
            return value
        finally:
            self.runner.timeout = previous


def inspect_start(server, request, bundle, directory, *, verify, revalidate,
                  check=lambda: None, session=None, runners=None,
                  monotonic=time.monotonic, now=lambda: datetime.now(timezone.utc)):
    """Caller has verified a completed receipt and the original execution copy.

    The report is an observation, never a deploy authorization. In particular,
    the original TAG-based manual deploy remains outside our send boundary.
    """
    deadline = monotonic() + 120
    def checkpoint():
        check()
        if monotonic() >= deadline:
            raise ProbeError('起動前確認が 120 秒を超えました。起動せずに再確認してください。')
    def authorized():
        checkpoint(); revalidate(); checkpoint()
    authorized(); verify(); checkpoint()
    document = bundle['manifest']
    if document.get('execution_directory') != str(directory) or not document.get('runtime_name'):
        raise ProbeError('検証済み実行コピーの配置先・runtime 名が必要です。')
    source = (bundle['folder'] / 'topology.clab.yaml').read_bytes()
    if runners is None:
        options = dict(endpoint=server['docker_endpoint'], check=authorized)
        if session:
            runners = (SSHProbeRunner(session, **options), SSHImageRunner(session, **options),
                       SSHRuntimeRunner(session, runtime_name=document['runtime_name'], **options))
        else:
            runners = (LocalProbeRunner(**options), LocalImageRunner(**options),
                       LocalRuntimeRunner(runtime_name=document['runtime_name'], **options))
    if not isinstance(runners, tuple) or len(runners) != 3:
        raise ProbeError('固定した環境・Image・runtime の確認 runner が必要です。')
    bounded = [Budget(run, authorized, lambda: deadline-monotonic()) for run in runners]
    snapshot = probe(bounded[0], server_id=server['id'], revision=server['revision'],
                     endpoint=server['docker_endpoint'], check=authorized, now=now)
    checkpoint()
    fixed = freeze(source, snapshot, bounded[1], revalidate=authorized, check=checkpoint)
    observation = inspect(bounded[2], load_manifest(source),
                          context=context(server, request, document, directory), check=authorized, now=now)
    if observation['daemon_id'] != fixed['record']['daemon_id']:
        raise ProbeError('Image 確認後に Docker daemon が変わりました。起動せずに再確認してください。')
    # TAGs and daemon can change while reading runtime. Verify them once more.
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
    return dict(schema_version=1, phase='START_INSPECTED',
                state='NO_EXISTING_RUNTIME' if observation['state']=='NOT_STARTED' else 'EXISTING_RUNTIME',
                context=observation['context'], observed_at=now().isoformat(),
                environment=snapshot, images=fixed['record'], runtime=observation,
                runtime_image_mismatches=mismatches,
                runtime_ready=False, execution_authorized=False, binding_updated=False,
                manual_start_requires_recheck=True,
                warnings=['この確認は起動許可ではありません。手動起動直前に TAG・資源・管理ネットワーク・他 Lab との競合を確認してください。',
                          '起動後は元の転送に対する稼働状態を照会してください。起動済みなら再 deploy せず、停止・更新範囲を確認してください。'])
