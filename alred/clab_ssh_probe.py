"""Read-only remote probe on an explicitly authorized common server session."""
import shlex
import time

import paramiko

from .clab_environment import MAX_OUTPUT, ProbeError, fixed_command
from .clab_servers import _path
from .ssh_bastion import Session


class SSHProbeRunner:
    def __init__(self, session, *, endpoint='unix:///var/run/docker.sock',
                 timeout=30, maximum=MAX_OUTPUT, check=lambda: None):
        if (not isinstance(session, Session) or session.purpose != 'server'
                or not isinstance(endpoint, str) or not endpoint.startswith('unix://')
                or not _path(endpoint[7:]) or type(timeout) not in (int, float)
                or not 0 < timeout <= 120 or type(maximum) is not int or not 0 < maximum <= MAX_OUTPUT):
            raise ProbeError('server 用途で許可した SSH session と固定 Unix socket を指定してください。')
        self.session, self.endpoint = session, endpoint
        self.timeout, self.maximum, self.check = timeout, maximum, check
        self.before_command = None

    def expected(self,name):
        return fixed_command(name,self.endpoint)

    def __call__(self, name, argv):
        expected = self.expected(name)
        if tuple(argv) != expected:
            raise ProbeError('固定 probe command と一致しません。')
        return self._execute(expected)

    def filesystem(self, directory):
        if not _path(directory):
            raise ProbeError('固定した実行 root の絶対 path を指定してください。')
        response = self._execute(('stat', '-f', '-c', '%S %b %a %c %d', '--', directory))
        identity = self._execute(('id', '-u'))
        fields = response['stdout'].strip().split()
        if response['returncode'] != 0 or identity['returncode'] != 0 or len(fields) != 5 or any(not v.isdigit() for v in fields) or not identity['stdout'].strip().isdigit():
            raise ProbeError('実行 root の容量・inode・実行 user を確認できません。')
        unit,total,available,inodes,free_inodes=map(int,fields)
        if not unit or not total or available>total or free_inodes>inodes:
            raise ProbeError('実行 root の容量応答が不正です。')
        return dict(total_bytes=unit*total,available_bytes=unit*available,
                    inode_available_percent=100*free_inodes/inodes if inodes else None,uid=int(identity['stdout'].strip()))

    def _execute(self, expected, *, input_stream=None, input_size=None, keep_output=True, capture_stderr=False,
                 timeout=None):
        if input_stream is not None and (type(input_size) is not int or input_size < 0):
            raise ProbeError("固定した入力サイズが必要です。")
        self.check()
        # Session verifies host key before authentication and never reconnects.
        transport = self.session.connect()
        channel = None
        output, errors, total = bytearray(), bytearray(), 0
        pending, sent, closed_input = b"", 0, input_stream is None
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        try:
            channel = transport.open_session(timeout=self.timeout)
            channel.settimeout(max(0.001, min(self.timeout, deadline - time.monotonic())))
            (self.before_command or self.check)()
            command = shlex.join(('env', '-i', 'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                                  'LANG=C.UTF-8', 'LC_ALL=C.UTF-8', *expected))
            channel.exec_command(command)
            if input_stream is None:
                channel.shutdown_write()
            while True:
                self.check()
                self.session.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError('SSH 環境確認が timeout しました。')
                received = False
                if not closed_input and channel.send_ready():
                    if not pending:
                        pending = input_stream.read(min(65536, input_size-sent+1))
                        if len(pending)+sent > input_size:
                            raise ProbeError('固定した SSH load 入力が増加しました。')
                    if pending:
                        count = channel.send(pending)
                        if type(count) is not int or not 0 < count <= len(pending):
                            raise ProbeError('SSH load の入力送信が中断されました。')
                        sent += count; pending = pending[count:]; received = True
                    else:
                        if sent != input_size:
                            raise ProbeError('SSH load の入力が固定サイズに達していません。')
                        channel.shutdown_write(); closed_input = True
                for ready, receive, keep in ((channel.recv_ready, channel.recv, True),
                                              (channel.recv_stderr_ready, channel.recv_stderr, False)):
                    if ready():
                        block = receive(65536)
                        received |= bool(block)
                        total += len(block)
                        if total > self.maximum:
                            raise ProbeError('probe の出力量が上限を超えました。')
                        if keep and keep_output:
                            output.extend(block)
                        elif not keep and capture_stderr:
                            errors.extend(block)
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    if not closed_input:
                        raise ProbeError("SSH load が入力送信完了前に終了しました。")
                    code = channel.recv_exit_status()
                    try:
                        text = output.decode('utf-8', errors='strict')
                    except UnicodeError:
                        raise ProbeError('probe 応答は UTF-8 で取得してください。') from None
                    self.check()
                    result = dict(returncode=code, stdout=text)
                    if capture_stderr:
                        try:
                            result["stderr"] = errors.decode("utf-8", errors="strict")
                        except UnicodeError:
                            raise ProbeError("probe 標準エラーは UTF-8 で取得してください。") from None
                    return result
                if not received:
                    time.sleep(min(0.025, max(0, deadline - time.monotonic())))
        except (InterruptedError, TimeoutError):
            raise
        except (OSError, EOFError, paramiko.SSHException):
            raise ProbeError('SSH 環境確認の応答を取得できません。接続状態を確認してください。') from None
        finally:
            if channel is not None:
                channel.close()
