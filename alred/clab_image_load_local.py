"""Fixed local image load and immutable verification; no remote or deploy."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import stat

from .clab_environment import LocalProbeRunner, ProbeError, MAX_OUTPUT
from .clab_image_load_journal import ImageLoadJournal, private
from .clab_image_load_plan import stamp
from .clab_servers import ServerError
from .lab_image_preflight import LocalImageRunner, parsed, architecture
from .runtime_capacity import DEFAULT, inspect_capacity
from .runtime_locks import LockRoot


def fail(message, code='CLAB_IMAGE_LOAD_CHANGED'):
    raise ServerError(message, code)


def ready_capacity(path, policy):
    if inspect_capacity(path, 0, policy)['status'] not in {'ok', 'warning'}:
        fail('Image 導入中の保護容量を確保できません。自動再送しません。', 'CLAB_IMAGE_LOAD_CAPACITY')


class LocalLoadRunner(LocalProbeRunner):
    """Only one inherited fd and one fixed local Docker load command."""
    def __init__(self, stream, *, endpoint, check, binaries=None, timeout=1800):
        if type(timeout) not in (int, float) or not 0 < timeout <= 7200:
            fail('Image 導入 timeout は 0 秒超・7,200 秒以下にしてください。', 'CLAB_IMAGE_LOAD_PLAN')
        super().__init__(endpoint=endpoint, binaries=binaries, check=check)
        self.timeout = timeout
        self.maximum = MAX_OUTPUT
        self.fd = stream.fileno()
        info = os.fstat(self.fd)
        if not stat.S_ISREG(info.st_mode) or not Path('/proc/self/fd').is_dir():
            fail('ローカル Image 導入には Linux の通常 file descriptor が必要です。', 'CLAB_IMAGE_LOAD_UNSUPPORTED')

    def expected(self, name):
        if name != 'image_load':
            fail('固定した Image load 以外は実行できません。', 'CLAB_IMAGE_LOAD_PLAN')
        return ('docker', '--host', self.endpoint, 'image', 'load', '--input', f'/proc/self/fd/{self.fd}')

    def load(self):
        # Shared pipe bounds, clean environment, cancellation and process cleanup.
        return self._execute(self.expected('image_load'), input_fd=self.fd)['returncode']


def inspect_current(journal, runner, *, revalidate, check, coordination=None):
    """Projected inspect only; never stores raw Image/Env/config JSON."""
    artifact = journal.request['plan']['artifact']
    def read(name):
        check(); revalidate(); check()
        reply = runner(name, runner.expected(name))
        if (not isinstance(reply, dict) or type(reply.get('returncode')) is not int
                or reply['returncode'] != 0 or not isinstance(reply.get('stdout'), str)
                or len(reply['stdout'].encode()) > MAX_OUTPUT):
            raise ProbeError('Image の導入後 inspect を確認できません。再送せず、既存 journal を照会してください。')
        value = parsed(reply['stdout'])
        check(); revalidate(); check()
        return value
    daemon = read('image_daemon')
    if not isinstance(daemon, str) or not daemon:
        raise ProbeError('導入後の Docker daemon ID を確認できません。')
    runner.configure(artifact['canonical_reference'])
    value = read('image_inspect')
    if isinstance(value, dict):
        value.pop("digests", None)
        if "variant" in value and value["variant"] is None:
            value["variant"] = ""
    if (not isinstance(value, dict) or set(value) != {'id', 'os', 'architecture', 'variant'}
            or value['os'] != 'linux' or not isinstance(value['variant'], str)
            or len(value['variant']) > 32 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-' for c in value['variant'])):
        raise ProbeError('導入後の Image ID／platform の形式を確認できません。')
    platform = 'linux/' + architecture(value['architecture']) + ('/' + value['variant'] if value['variant'] else '')
    after_daemon = read('image_daemon')
    if after_daemon != daemon:
        fail('Image inspect の途中で daemon が変わっています。共通 lock を保持します。')
    def record():
        return journal.record_observation(daemon_id=daemon, reference=artifact['canonical_reference'],
            image_id=value['id'], platform=platform, revalidate=revalidate, check=check)
    if coordination is None: return record()
    with coordination.guard(): return record()


def matching_plan(accepted, current, now, *, check_accepted_age=True):
    """Moving probe times/free bytes can change, fixed identities cannot."""
    if not isinstance(current, dict): fail('新規導入前確認の結果がありません。')
    for key in ('state', 'artifact', 'load_required', 'blockers'):
        if current.get(key) != accepted[key]: fail('TAG／archive／導入条件が変わりました。導入前確認をやり直してください。')
    for key in ('id', 'revision', 'daemon_id', 'docker_endpoint'):
        if not isinstance(current.get('server'), dict) or current['server'].get(key) != accepted['server'][key]:
            fail('server／daemon／socket が変わりました。導入前確認をやり直してください。')
    for candidate in ((accepted, current) if check_accepted_age else (current,)):
        age = (now - stamp(candidate['server']['probe_completed_at'])).total_seconds()
        if not 0 <= age <= 300:
            fail('導入前確認は期限切れまたは未来日時です。新規確認を実施してください。', 'CLAB_IMAGE_LOAD_STALE')
    if accepted['load_required']:
        if (not isinstance(current.get('estimate'), dict)
                or any(current['estimate'].get(k) != accepted['estimate'][k] for k in
                    ('staging_bytes', 'docker_bytes', 'content_multiplier', 'filesystem_relation'))):
            fail('導入容量または filesystem が変わりました。導入前確認をやり直してください。')
        from .clab_image_load_plan import capacity_record
        for role in ('staging', 'docker'):
            estimate = current['estimate']
            additional = estimate[role + '_bytes'] if estimate['filesystem_relation'] == 'different' else estimate['staging_bytes'] + estimate['docker_bytes']
            if capacity_record(estimate['capacity'][role], additional)['status'] not in {'ok', 'warning'}:
                fail('導入直前の保護容量を確保できません。', 'CLAB_IMAGE_LOAD_CAPACITY')


def execute(journal, *, archive, docker_root, lock_root, fresh_plan, revalidate, check=lambda: None,
            policy=DEFAULT, runner_factory=None, observer_factory=None, now=lambda: datetime.now(timezone.utc)):
    """Trusted adapters supply registered source, current probe and authorization.

    No replay: an existing intent or observation is never a load retry. Unknown
    completion deliberately retains our common lease for explicit recovery.
    """
    if (not isinstance(journal, ImageLoadJournal) or not isinstance(lock_root, LockRoot)
            or not callable(fresh_plan) or not callable(revalidate)):
        fail('固定 journal・共通 lock・再認可・新規確認が必要です。', 'CLAB_IMAGE_LOAD_PLAN')
    check(); revalidate(); check()
    previous = journal.snapshot()
    if previous['intent'] is not None or previous['observations']:
        fail('この attempt は送信・照会済みです。load は再送しません。', 'CLAB_IMAGE_LOAD_REPLAY')
    accepted = deepcopy(journal.request['plan'])
    archive = Path(archive).absolute(); docker_root = Path(docker_root).absolute()
    private(archive.parent)
    if archive.resolve() != archive or docker_root.resolve() != docker_root or not docker_root.is_dir():
        fail('Image object または Docker root に symlink・欠損があります。')
    docker_identity = (docker_root.stat().st_dev, docker_root.stat().st_ino)
    lease = lock_root.acquire([journal.resource], 'image-load')
    intent_written = False
    known_completion = False
    try:
        fresh = fresh_plan()
        matching_plan(accepted, fresh, now())
        check(); revalidate(); check()
        endpoint = accepted['server']['docker_endpoint']
        observer = observer_factory(endpoint, check) if observer_factory else LocalImageRunner(endpoint=endpoint, check=check)
        if not accepted['load_required']:
            observation = inspect_current(journal, observer, revalidate=revalidate, check=check)
            known_completion = True
            return dict(journal.snapshot(), load_sent=False, lock_retained=False,
                        verified=observation['matches'])
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as incoming:
            info = os.fstat(incoming.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                    or info.st_uid != os.getuid() or info.st_size != accepted['artifact']['archive_bytes']):
                fail('導入元 Image object の所有者・mode・size が変わっています。')
            digest = hashlib.sha256(); size = 0
            while True:
                check(); revalidate(); check()
                block = incoming.read(min(1024**2, info.st_size-size+1))
                if not block: break
                size += len(block); digest.update(block)
                if size > info.st_size: fail('Image object が検査中に増加しました。')
            if size != info.st_size or digest.hexdigest() != accepted['artifact']['archive_sha256']:
                fail('導入元 Image object の全 hash が変わっています。')
            def running_check():
                check(); revalidate(); check()
                current_docker = docker_root.stat()
                if docker_root.resolve()!=docker_root or not stat.S_ISDIR(current_docker.st_mode) or (current_docker.st_dev,current_docker.st_ino)!=docker_identity:
                    fail('Image 導入中に Docker root が差替えられました。自動再送しません。')
                ready_capacity(docker_root, policy); ready_capacity(archive.parent, policy)
                actual = os.stat(archive, follow_symlinks=False)
                if (actual.st_dev, actual.st_ino, actual.st_size, actual.st_mtime_ns, actual.st_ctime_ns) != (
                        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                    fail('導入元 Image object が差替えられました。自動再送しません。')
            incoming.seek(0)
            runner = runner_factory(incoming, endpoint, running_check) if runner_factory else LocalLoadRunner(incoming, endpoint=endpoint, check=running_check)
            running_check()
            # Fresh probe/volume checks are repeated after potentially large hashing.
            matching_plan(accepted, fresh_plan(), now())
            running_check()
            journal.record_intent(lease, revalidate=revalidate, check=running_check)
            intent_written = True
            try:
                code = runner.load()
            except BaseException as exc:
                # Persist uncertainty without re-checking a cancelled authority.
                # It reveals no private output and never authorizes a resend.
                try: journal.record_reply(None)
                except (OSError, ServerError) as recording: exc.add_note('導入応答の記録失敗: '+type(recording).__name__)
                raise
            journal.record_reply(code)
            running_check()
            observation = inspect_current(journal, observer, revalidate=revalidate, check=running_check)
            if observation['daemon_id'] != accepted['server']['daemon_id']:
                fail('導入先 daemon が変わりました。共通 lock と証跡を保持します。')
            known_completion = True
            return dict(journal.snapshot(), load_sent=True, lock_retained=False,
                        verified=observation['matches'])
    finally:
        if not intent_written or known_completion:
            lease.release()


def observe(journal, *, runner, revalidate, check=lambda: None, coordination=None):
    """Read-only reconciliation; never releases a lease/hold or loads an image."""
    inspect_current(journal, runner, revalidate=revalidate, check=check,coordination=coordination)
    state=coordination.inspect(journal.resource) if coordination is not None else None
    retained=bool(state['lock'] or state['hold']) if state is not None else None
    return dict(journal.snapshot(),load_sent=False,lock_retained=retained,lock_state_unchanged=True)
