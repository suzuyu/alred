"""Read-only Containerlab environment probe contract, independent of transport."""
from datetime import datetime, timezone
import json
import re


COMMANDS = {
    'containerlab_version': ('containerlab', 'version', '--json'),
    'docker_version': ('docker', 'version', '--format', '{{json .}}'),
    'docker_info': ('docker', 'info', '--format', '{{json .}}'),
    'docker_images': ('docker', 'image', 'ls', '--all', '--no-trunc', '--digests', '--format', '{{json .}}'),
}
DEFAULT_REPOSITORIES = ('vrnetlab/cisco_n9kv', 'ghcr.io/hellt/network-multitool')
MAX_OUTPUT = 4 * 1024**2
MAX_IMAGES = 20000
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
TAG = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}')


class ProbeError(ValueError):
    code = 'CLAB_PROBE_UNSUPPORTED'


def fixed_command(name, endpoint):
    canonical = COMMANDS.get(name)
    if canonical is None:
        raise ProbeError('未対応の probe command です。')
    return (canonical[0], '--host', endpoint, *canonical[1:]) if canonical[0] == 'docker' else canonical


def repository(value):
    if not isinstance(value, str) or not value or value != value.lower() or not re.fullmatch(r'[a-z0-9][a-z0-9._:/-]*', value):
        raise ProbeError('Image repository の形式を確認してください。')
    for prefix in ('docker.io/', 'index.docker.io/'):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    if '/' not in value:
        value = 'library/' + value
    return value


def image_rows(text):
    if not isinstance(text, str) or len(text.encode()) > MAX_OUTPUT:
        raise ProbeError('Image 一覧が上限を超えています。')
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > MAX_IMAGES:
        raise ProbeError('Image 一覧件数が上限を超えています。')
    rows = {}
    dangling = 0
    try:
        for line in lines:
            item = json.loads(line)
            image_id = item['ID']
            if not isinstance(image_id, str) or not DIGEST.fullmatch(image_id):
                raise ValueError()
            if item['Repository'] == '<none>' or item['Tag'] == '<none>':
                dangling += 1
                continue
            repo, tag = repository(item['Repository']), item['Tag']
            if not isinstance(tag, str) or not TAG.fullmatch(tag):
                raise ValueError()
            digest = item.get('Digest')
            if digest in ('', '<none>', None):
                digest = None
            elif not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                raise ValueError()
            key = (repo, tag)
            if key in rows and rows[key]['image_id'] != image_id:
                raise ValueError()
            row = rows.setdefault(key, dict(repository=repo, tag=tag, image_id=image_id, repo_digests=[]))
            if digest and digest not in row['repo_digests']:
                row['repo_digests'].append(digest)
        return [dict(rows[key], repo_digests=sorted(rows[key]['repo_digests'])) for key in sorted(rows)], dangling
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ProbeError('Image 一覧の JSON／完全な ID／tag の整合を確認してください。') from exc


def _object(text):
    try:
        value = json.loads(text)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProbeError('環境確認の JSON 形式が未対応です。') from exc


def _string(data, name):
    value = data.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise ProbeError('環境確認の必須情報がありません。')
    return value


def local_image_list(endpoint):
    """Read the daemon and tags without changing the saved environment diagnosis."""
    run = LocalProbeRunner(endpoint=endpoint)

    def read(name):
        result = run(name, run.expected(name))
        if result["returncode"] != 0:
            raise ProbeError("Docker の一覧を取得できません。")
        return result["stdout"]

    def daemon():
        return _string(_object(read("docker_info")), "ID")

    ident = daemon()
    images, _ = image_rows(read("docker_images"))
    if ident != daemon():
        raise ProbeError("取得中に Docker daemon が変更されました。")
    return dict(daemon_id=ident, images=images, completed_at=datetime.now(timezone.utc).isoformat())


def probe(run, *, server_id, revision, endpoint, check=lambda: None, now=lambda: datetime.now(timezone.utc)):
    """run(name, argv) returns {returncode, stdout}; no arbitrary command input.

    The transport must pin the registered Docker endpoint and bound output/time.
    Raw stdout/stderr is deliberately absent from the persisted result.
    """
    if (not isinstance(server_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', server_id)
        or type(revision) is not int or revision < 1
        or not isinstance(endpoint, str) or not re.fullmatch(r'unix:///[A-Za-z0-9_./-]+', endpoint)
        or '..' in endpoint.removeprefix('unix://').split('/')):
        raise ProbeError('登録済み server ID／revision／Unix socket を指定してください。')
    result = dict(schema_version=1, probe_version=1, server_id=server_id, revision=revision,
        endpoint=endpoint, started_at=now().isoformat(), state='INCOMPLETE', commands={}, images=[],
        image_inventory_complete=False, runtime_ready=False)
    values = {}
    for name, argv in COMMANDS.items():
        check()
        try:
            command = (argv[0], '--host', endpoint, *argv[1:]) if argv[0] == 'docker' else argv
            response = run(name, command)
            code = response['returncode']
            text = response.get('stdout', '')
            if type(code) is not int or not isinstance(text, str) or len(text.encode()) > MAX_OUTPUT:
                raise ProbeError('環境確認の応答が上限または形式に一致しません。')
            result['commands'][name] = dict(exit_code=code, status='SUCCESS' if code == 0 else 'UNAVAILABLE')
            if code == 0:
                values[name] = text
        except (TimeoutError, ProbeError):
            result['commands'][name] = dict(exit_code=None, status='UNCONFIRMED')
    parsed = set()
    for name, text in values.items():
        try:
            if name == 'containerlab_version':
                result['containerlab_version'] = _string(_object(text), 'version')
            elif name == 'docker_version':
                docker = _object(text)
                result['docker_client_version'] = _string(docker['Client'], 'Version')
                result['docker_server_version'] = _string(docker['Server'], 'Version')
                result['docker_api_version'] = _string(docker['Server'], 'ApiVersion')
            elif name == 'docker_info':
                info = _object(text)
                result.update(daemon_id=_string(info, 'ID'), os=_string(info, 'OSType'),
                    architecture=_string(info, 'Architecture'))
            else:
                result['images'], result['untagged_rows'] = image_rows(text)
            parsed.add(name)
        except (ProbeError, KeyError, TypeError, AttributeError):
            result['commands'][name]['status'] = 'PARSE_UNSUPPORTED'
    if len(parsed) == len(COMMANDS):
        result.update(state='CONFIRMED', image_inventory_complete=True)
    else:
        result['error_code'] = 'CLAB_PROBE_UNSUPPORTED' if set(values) - parsed else 'CLAB_RUNTIME_UNCONFIRMED'
    check()
    result['completed_at'] = now().isoformat()
    return result


def image_status(snapshot, repo, tag):
    """Missing is meaningful only after complete inventory acquisition."""
    repo = repository(repo)
    if not snapshot.get('image_inventory_complete') or snapshot.get('state') != 'CONFIRMED':
        return dict(status='UNCONFIRMED', images=[])
    available = [row for row in snapshot['images'] if row['repository'] == repo]
    exact = [row for row in available if row['tag'] == tag]
    return dict(status='TAG_PRESENT' if exact else 'TAG_MISSING' if available else 'REPOSITORY_MISSING', images=exact)


class LocalProbeRunner:
    """Fixed read-only argv, local Unix endpoint, bounded pipes and cancellation."""

    def __init__(self, *, endpoint='unix:///var/run/docker.sock', binaries=None,
                 timeout=30, maximum=MAX_OUTPUT, check=lambda: None):
        import os
        import shutil
        from pathlib import Path
        if (not isinstance(endpoint, str) or not re.fullmatch(r'unix:///[A-Za-z0-9_./-]+', endpoint)
            or '..' in endpoint.removeprefix('unix://').split('/') or not 0 < timeout <= 120
            or not 0 < maximum <= MAX_OUTPUT or os.name != 'posix'):
            raise ProbeError('ローカル probe の設定を確認してください。')
        selected = {name: shutil.which(name) for name in ('containerlab', 'docker')} if binaries is None else binaries
        if not isinstance(selected, dict) or set(selected) != {'containerlab', 'docker'} or any(value is not None and (not isinstance(value, (str, os.PathLike)) or not Path(value).is_absolute()) for value in selected.values()):
            raise ProbeError('登録済み binary の絶対 path が必要です。')
        self.endpoint, self.binaries = endpoint, dict(selected)
        self.timeout, self.maximum, self.check = timeout, maximum, check
        self.before_command = None

    def expected(self,name):
        return fixed_command(name,self.endpoint)

    def __call__(self, name, argv):
        import os
        import selectors
        import signal
        import subprocess
        import time
        expected = self.expected(name)
        if tuple(argv) != expected:
            raise ProbeError('固定 probe command と一致しません。')
        return self._execute(expected)

    def _execute(self, expected, *, input_fd=None, stdout_sink=None, timeout=None, proxy_env=None):
        """Private transport hook for fixed subclass commands, never API argv."""
        import os
        import selectors
        import signal
        import subprocess
        import time
        if proxy_env and (expected[0] != "containerlab" or set(proxy_env) != {"HTTP_PROXY","HTTPS_PROXY","NO_PROXY"}):
            raise ProbeError("Proxy の設定を確認してください。")
        binary = self.binaries[expected[0]]
        (self.before_command or self.check)()
        if binary is None:
            return dict(returncode=127, stdout='')
        try:
            process = subprocess.Popen([binary, *expected[1:]], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                pass_fds=() if input_fd is None else (input_fd,),
                env={'PATH': os.defpath, 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', **(proxy_env or {})})
        except FileNotFoundError:
            return dict(returncode=127, stdout='')
        except PermissionError:
            return dict(returncode=126, stdout='')
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        output, total = bytearray(), 0
        selector, finished = None, False
        try:
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ, True)
            selector.register(process.stderr, selectors.EVENT_READ, False)
            while selector.get_map():
                self.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Containerlab 環境確認が timeout しました。')
                for key, _ in selector.select(min(0.05, remaining)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    if key.data and stdout_sink is not None:
                        stdout_sink(chunk)
                        continue
                    total += len(chunk)
                    if total > self.maximum:
                        raise ProbeError('probe の出力量が上限を超えました。')
                    if key.data:
                        output.extend(chunk)
            try:
                code = process.wait(timeout=max(0.001, deadline-time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError('Containerlab 環境確認が timeout しました。') from exc
            try:
                text = output.decode('utf-8', errors='strict')
            except UnicodeError as exc:
                raise ProbeError('probe 応答は UTF-8 で取得してください。') from exc
            finished = True
            return dict(returncode=code, stdout=text)
        finally:
            if not finished:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            if selector is not None:
                selector.close()
            process.stdout.close()
            process.stderr.close()
