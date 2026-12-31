"""Explicit remote image load with fixed stdin, SFTP receipts and no replay."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import time

from .clab_environment import ProbeError, MAX_OUTPUT
from .clab_image_load_journal import ImageLoadJournal, encoded, private, ssh_descriptor
from .clab_image_load_local import matching_plan, inspect_current, fail
from .clab_remote_files import RemoteFiles
from .clab_servers import _path, ServerError
from .clab_ssh_probe import SSHProbeRunner
from .lab_image_preflight import SSHImageRunner
from .runtime_capacity import DEFAULT
from .runtime_locks import LockRoot
from .ssh_bastion import Session


class SSHLoadRunner(SSHProbeRunner):
    """One fixed Docker command, streaming a preverified local descriptor."""
    def __init__(self, session, stream, *, endpoint, check, timeout=1800):
        if type(timeout) not in (int, float) or not 0 < timeout <= 7200:
            fail('SSH Image 導入 timeout は 0 秒超・7,200 秒以下にしてください。')
        super().__init__(session, endpoint=endpoint, check=check)
        self.timeout, self.stream = timeout, stream
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            fail('SSH Image 導入には確認済みの通常 file descriptor が必要です。')

    def load(self):
        # Neither remote file paths nor a caller command become Docker input.
        return self._execute(('docker', '--host', self.endpoint, 'image', 'load'),
            input_stream=self.stream, input_size=os.fstat(self.stream.fileno()).st_size,
            keep_output=False)['returncode']


def _capacity_monitor(check, sample):
    """Revalidate on every call; schedule the next sample after completion.

    A slow remote measurement must not immediately trigger another measurement.
    Explicit load boundaries force fresh capacity rather than a timed reuse.
    """
    next_sample = 0.0
    def monitor(*, force=False):
        nonlocal next_sample
        check()
        if force or time.monotonic() >= next_sample:
            sample()
            check()
            next_sample = time.monotonic() + 1
    return monitor


def descriptor(journal, session, pin, root):
    pin = ssh_descriptor(pin)
    session_description = session.description() if isinstance(session, Session) else {}
    if (not isinstance(journal, ImageLoadJournal) or not isinstance(session, Session)
            or session.purpose != 'server' or not isinstance(pin, dict)
            or {k:pin[k] for k in session_description} != session_description or not _path(root)
            or not isinstance(journal.request.get('context'), dict)
            or session.project != journal.request['context'].get('project_id')
            or root != journal.request['context']['destinations']['staging']):
        fail('固定 Project・server 用途 SSH descriptor・配置 root が必要です。')
    return dict(schema_version=1, request=deepcopy(journal.request), ssh_server=deepcopy(pin))


def base_path(journal, root):
    return PurePosixPath(root) / 'image-load-journals' / journal.resource.removeprefix('docker:') / journal.request['attempt_id']


def synced_json(files, runner, path, value):
    raw = encoded(value)
    files.write_new(path, io.BytesIO(raw), len(raw), hashlib.sha256(raw).hexdigest())
    for target in (path, path.parent):
        response = runner._execute(('sync', '--', str(target)))
        if response.get('returncode') != 0:
            fail('remote journal の fsync を確認できません。load は再送しません。', 'CLAB_IMAGE_LOAD_UNKNOWN')
    if files.read(path, 64*1024) != raw:
        fail('remote journal の受領が一致しません。')


def fixed_record(files, path, value):
    if files.read(path, 64*1024) != encoded(value):
        fail('remote Image journal の固定記録が一致しません。自動再送しません。')


def directory_identities(runner, path):
    if not _path(path): fail('固定 Docker root の絶対 path が必要です。')
    directory = PurePosixPath('/')
    identities = []
    for part in PurePosixPath(path).parts[1:]:
        directory /= part
        response = runner._execute(('stat', '-c', '%f %d %i', '--', str(directory)))
        try:
            fields = response['stdout'].strip().split()
            mode, device, inode = int(fields[0], 16), int(fields[1]), int(fields[2])
            if response['returncode'] != 0 or len(fields) != 3 or not stat.S_ISDIR(mode) or device < 0 or inode <= 0:
                raise ValueError()
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            fail('Docker root の親・種別・filesystem identity を確認できません。')
        identities.append((str(directory), device, inode))
    return tuple(identities)


def source_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def execute(journal, *, archive, session, session_pin, server_root, lock_root,
            fresh_plan, revalidate, check=lambda: None, policy=DEFAULT,
            files_factory=RemoteFiles, probe_factory=SSHProbeRunner,
            runner_factory=SSHLoadRunner, observer_factory=SSHImageRunner,
            now=lambda: datetime.now(timezone.utc)):
    """Adapters are trusted code, never Web input or arbitrary argv/paths."""
    expected = descriptor(journal, session, session_pin, server_root)
    if not isinstance(lock_root, LockRoot) or not callable(revalidate) or not callable(fresh_plan):
        fail('共通 daemon lock・再認可・新規確認が必要です。')
    check(); revalidate(); check()
    before = journal.snapshot()
    if before['intent'] is not None or before['observations']:
        fail('この Image attempt は送信・照会済みです。再送しません。', 'CLAB_IMAGE_LOAD_REPLAY')
    accepted = deepcopy(journal.request['plan'])
    deadline = time.monotonic() + 7200
    archive = Path(archive).absolute(); private(archive.parent)
    if archive.resolve() != archive:
        fail('導入元に symlink を使用できません。')
    local_info = archive.lstat()
    if (not stat.S_ISREG(local_info.st_mode) or local_info.st_nlink != 1 or local_info.st_mode & 0o077
            or local_info.st_uid != os.getuid() or local_info.st_size != accepted['artifact']['archive_bytes']):
        fail('導入元の所有者・mode・size が変わっています。')
    def checked():
        check(); revalidate(); check(); session.check()
        if {k:session_pin[k] for k in session.description()} != session.description() or source_identity(archive.lstat()) != source_identity(local_info):
            fail('導入中に SSH descriptor または Image object が変わっています。')
        if time.monotonic() >= deadline:
            raise TimeoutError('SSH Image 転送・導入の全体期限を超えました。')
    lease = lock_root.acquire([journal.resource], 'image-load')
    intent_written, known_completion = False, False
    try:
        matching_plan(accepted, fresh_plan(), now())
        probe = probe_factory(session, endpoint=accepted['server']['docker_endpoint'], check=checked)
        observer = observer_factory(session, endpoint=accepted['server']['docker_endpoint'], check=checked)
        if not accepted['load_required']:
            observation = inspect_current(journal, observer, revalidate=checked, check=check)
            known_completion = True
            return dict(journal.snapshot(), load_sent=False, lock_retained=False, verified=observation['matches'])
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as incoming:
            info = os.fstat(incoming.fileno())
            if source_identity(info) != source_identity(local_info):
                fail('導入元の file descriptor が固定 file と一致しません。')
            digest = hashlib.sha256(); size = 0
            while True:
                checked()
                block = incoming.read(min(1024**2, info.st_size-size+1))
                if not block: break
                size += len(block); digest.update(block)
                if size > info.st_size: fail('導入元が検査中に増加しました。')
            if size != info.st_size or digest.hexdigest() != accepted['artifact']['archive_sha256']:
                fail('導入元の全 archive hash が一致しません。')
            with files_factory(session, server_root, check=checked, policy=policy) as files:
                base = base_path(journal, server_root)
                if files.exists(base):
                    fail('remote に同じ Image attempt が残っています。新規転送・load は再送しません。', 'CLAB_IMAGE_LOAD_REPLAY')
                files.mkdir_new(base)
                synced_json(files, probe, base/'request.json', expected)
                incoming.seek(0)
                files.write_new(base/'image.tar', incoming, info.st_size, accepted['artifact']['archive_sha256'])
                for target in (base/'image.tar', base):
                    if probe._execute(('sync', '--', str(target))).get('returncode') != 0:
                        fail('remote Image archive の fsync を確認できません。')
                files.verify(base/'image.tar', info.st_size, accepted['artifact']['archive_sha256'], 0o600)
                # Recheck identities and capacity after a potentially large transfer.
                matching_plan(accepted, fresh_plan(), now(), check_accepted_age=False)
                docker_path = journal.request['context']['destinations']['docker']
                from .clab_image_load_capacity import remote_capacity
                capacity, relation = remote_capacity({'staging': server_root, 'docker': docker_path}, probe, policy, checked)
                if relation != accepted['estimate']['filesystem_relation']:
                    fail('転送後の filesystem が確認時と一致しません。')
                docker_identity = directory_identities(probe, docker_path)
                def sample_capacity():
                    files.ensure_capacity(0)
                    if directory_identities(probe, docker_path) != docker_identity:
                        fail('SSH Image 導入中に Docker root が差替えられました。')
                    if any(capacity(role, 0)['status'] not in {'ok', 'warning'} for role in ('staging', 'docker')):
                        fail('SSH Image 導入中の保護容量を確保できません。', 'CLAB_IMAGE_LOAD_CAPACITY')
                running_check = _capacity_monitor(checked, sample_capacity)
                running_check(force=True)
                incoming.seek(0)
                # A packet is at most 32 KiB. Check the entire pinned registry
                # at load boundaries and periodically during the single command.
                next_poll = 0.0
                def stream_check():
                    nonlocal next_poll
                    check()
                    if time.monotonic() >= next_poll:
                        running_check()
                        next_poll = time.monotonic() + 0.2
                runner = runner_factory(session, incoming, endpoint=accepted['server']['docker_endpoint'], check=stream_check)
                if hasattr(runner, 'timeout'):
                    runner.timeout = min(runner.timeout, max(0.001, deadline-time.monotonic()))
                journal.record_intent(lease, revalidate=checked, check=running_check)
                intent_written = True
                synced_json(files, probe, base/'intent.json', journal.snapshot()['intent'])
                fixed_record(files, base/'request.json', expected)
                try:
                    running_check(force=True)
                    code = runner.load()
                except BaseException as error:
                    try: journal.record_reply(None)
                    except (OSError, ServerError) as recording: error.add_note('Image 応答記録失敗: '+type(recording).__name__)
                    raise
                journal.record_reply(code)
                synced_json(files, probe, base/'reply.json', journal.snapshot()['reply'])
                running_check(force=True)
                observation = inspect_current(journal, observer, revalidate=checked, check=check)
                synced_json(files, probe, base/'observation-000001.json', observation)
                if observation['daemon_id'] != accepted['server']['daemon_id']:
                    fail('SSH Image 導入後の daemon が変わっています。共通 lock を保持します。')
                known_completion = True
                return dict(journal.snapshot(), load_sent=True, lock_retained=False,
                            verified=observation['matches'], remote_journal=str(base))
    finally:
        if not intent_written or known_completion:
            lease.release()


def observe(journal, *, session, session_pin, server_root, lock_root,
            revalidate, check=lambda: None, files_factory=RemoteFiles,
            probe_factory=SSHProbeRunner, observer_factory=SSHImageRunner, policy=DEFAULT):
    """Append current observations; never load, transfer again or unlock."""
    expected = descriptor(journal, session, session_pin, server_root)
    def checked():
        check(); revalidate(); check(); session.check()
        if {k:session_pin[k] for k in session.description()} != session.description(): fail('照会中に SSH descriptor が変わっています。')
    checked()
    snapshot = journal.snapshot()
    if snapshot['intent'] is None and snapshot['request']['plan']['load_required']:
        fail('load 未送信の attempt です。照会から転送・load を開始しません。', 'CLAB_IMAGE_LOAD_REPLAY')
    endpoint = journal.request['plan']['server']['docker_endpoint']
    if not journal.request['plan']['load_required']:
        from .clab_image_load_local import observe as local_observe
        runner = observer_factory(session, endpoint=endpoint, check=checked)
        return local_observe(journal, runner=runner, revalidate=checked, check=checked, coordination=lock_root)
    with files_factory(session, server_root, check=checked, policy=policy) as files:
        base = base_path(journal, server_root)
        fixed_record(files, base/'request.json', expected)
        # Missing/partial remote intent is retained for manual recovery; it can
        # never become permission to execute the original command again.
        if files.exists(base/'intent.json'):
            fixed_record(files, base/'intent.json', snapshot['intent'])
        if files.exists(base/'reply.json'):
            fixed_record(files, base/'reply.json', snapshot['reply'])
        probe = probe_factory(session, endpoint=endpoint, check=checked)
        runner = observer_factory(session, endpoint=endpoint, check=checked)
        with lock_root.guard():
            value = inspect_current(journal, runner, revalidate=checked, check=checked)
            sequence = value['sequence']
            synced_json(files, probe, base/f'observation-{sequence:06d}.json', value)
        state = lock_root.inspect(journal.resource)
        return dict(journal.snapshot(), load_sent=False, lock_retained=bool(state['lock'] or state['hold']),
                    lock_state_unchanged=True, remote_journal=str(base))
