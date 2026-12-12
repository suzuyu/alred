"""A distinct, revalidated session for each explicitly allowed SSH purpose."""
from contextlib import contextmanager
from pathlib import Path
import re

from .ssh_bastion import Credentials, Session, fail, load_session


@contextmanager
def session_for_purpose(source, record, purpose, *, check=None):
    """Reuse ephemeral authentication, never a transport or a mutated purpose.

    The caller owns the original session. This adapter owns and closes only the
    new session. Loading both identities performs no network authentication.
    """
    if (not isinstance(source, Session) or not isinstance(record, dict)
            or purpose not in {'server', 'bastion'}):
        fail('実際の SSH session と固定参照、明示した接続用途が必要です。', 'SSH_ROUTE_INVALID')
    if check is None:
        check = source.check
    check()
    path = record.get('source_path')
    digest = record.get('source_sha256')
    if (not isinstance(path, str) or path != str(Path(path).absolute())
            or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
            or Path(path).parent != source.base):
        fail('SSH 定義の固定 path・hash が一致しません。再確認してください。', 'SSH_ROUTE_CHANGED')
    with source._guard:
        if (source._closed or source._failed or source.credentials is None
                or source._transport is not None and (
                    not source._transport.is_active() or not source._transport.is_authenticated())):
            fail('元の SSH session は終了しています。用途切替で自動再認証しません。', 'SSH_BASTION_CLOSED')
        actual = dict(source.description(), source_path=path, source_sha256=digest)
        if actual != record:
            fail('SSH session と固定参照が一致しません。再確認してください。', 'SSH_ROUTE_CHANGED')
        original = source.credentials
        credentials = Credentials(original.method, original.username, original.password, original.key_passphrase)
    # Changing only the explicit purpose in the expected descriptor still lets
    # the normal constructor enforce Project, origin, user, method and trust.
    expected = dict(record)
    if purpose == 'bastion':
        expected.pop('purpose', None)
    else:
        expected['purpose'] = purpose
    session, descriptor = load_session(
        path, source.route_id, credentials, expected=expected,
        project=source.project, origin=source.origin, timeout=source.timeout,
        check=check, purpose=purpose,
    )
    try:
        check()
        # Source closure during local validation cannot silently start a new
        # execution from an expired one-shot credential.
        with source._guard:
            if (source._closed or source._failed or source._transport is not None and (
                    not source._transport.is_active() or not source._transport.is_authenticated())):
                fail('元の SSH session は終了しています。', 'SSH_BASTION_CLOSED')
        yield session, descriptor
    finally:
        session.close()
