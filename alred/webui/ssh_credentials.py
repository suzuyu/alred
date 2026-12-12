"""Write-only administrator provisioning of existing SSH executor key files."""
import io
import os
from pathlib import Path
import secrets
import paramiko
from .audit_usage import require_capacity
from .config import WebUIError, private_directory
from .definition_editor import source_lock


def validate(raw):
    if len(raw) > 65536:
        raise WebUIError('WEBUI_SSH_CREDENTIAL', '秘密鍵は 64 KiB 以下にしてください。', 422)
    for kind in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            kind.from_private_key(io.StringIO(raw.decode('utf-8')))
            return
        except paramiko.PasswordRequiredException:
            # Passphrase is supplied to the existing SSH executor at runtime.
            return
        except (paramiko.SSHException, ValueError, UnicodeError):
            continue
    raise WebUIError('WEBUI_SSH_CREDENTIAL', '対応する OpenSSH／PEM 秘密鍵の形式を確認してください。', 422)


def save(definitions, token, body, ip):
    source = definitions.source(token, body.source_id)
    if source['kind'] != 'ssh_bastion':
        raise WebUIError('WEBUI_SSH_CREDENTIAL', 'SSH 接続先の定義を選択してください。', 422)
    try:
        raw = body.content.encode('utf-8')
    except UnicodeError as exc:
        raise WebUIError('WEBUI_SSH_CREDENTIAL', '秘密鍵は UTF-8 のテキストで指定してください。', 422) from exc
    validate(raw)
    base = Path(source['path']).parent
    ref = '.ssh-credentials/' + secrets.token_hex(16) + '.key'
    path = base / ref
    written = False
    with source_lock(definitions.store, base / '.ssh-credentials'):
        def operation(db, actor):
            nonlocal written
            require_capacity(definitions.store, path=base, additional_bytes=len(raw) * 2)
            private_directory(path.parent)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            written = True
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            return dict(credential_ref=ref), dict(source_id=source['id'], credential_ref=ref)
        try:
            return definitions.store._admin_mutation(token, body.current_password, body.reason, ip,
                'ssh.credential.register', operation)
        except BaseException:
            if written:
                path.unlink(missing_ok=True)
            raise
