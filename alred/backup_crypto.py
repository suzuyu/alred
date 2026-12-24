"""Streaming standard AE-2 envelope; no extraction or restore side effects."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import struct
import tempfile
import unicodedata

import pyzipper
from .runtime_capacity import DEFAULT, inspect_capacity

CHUNK = 1024**2
MEMBER = 'backup.tar.gz'
FORMAT = 'winzip-aes256-ae2-tar-gzip-v1'


class BackupCryptoError(ValueError):
    code = 'BACKUP_ENCRYPTION'


class InsufficientCapacity(BackupCryptoError):
    """A protected volume cannot accommodate the working copy."""


class DecryptionLimit(BackupCryptoError):
    """The single member exceeds the configured plaintext limit."""


def fail(message):
    raise BackupCryptoError(message)


def password(value):
    if not isinstance(value, str) or not 24 <= len(value) <= 128 or any(unicodedata.category(c).startswith('C') for c in value):
        fail('バックアップ専用 passphrase は 24〜128 文字、制御文字なしで指定してください。')
    return value.encode('utf-8')


def capacity(path, additional, policy=DEFAULT):
    result = inspect_capacity(path, additional, policy)
    if result['status'] not in {'ok', 'warning'}:
        raise InsufficientCapacity('暗号化・復号の一時領域と保護空きを確保できません。')


@contextmanager
def source(path):
    path = Path(path).absolute()
    if path.resolve() != path or path.is_symlink():
        fail('入力は実ディレクトリ内の通常 file を指定してください。')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            fail('入力は通常 file を指定してください。')
        yield stream, info


@contextmanager
def destination(path, size, check, policy):
    path = Path(path).absolute()
    if path.exists() or path.is_symlink() or path.parent.resolve() != path.parent or not path.parent.is_dir():
        fail('出力は実ディレクトリ内の新しい file を指定してください。')
    check()
    capacity(path.parent, size + 2 * CHUNK, policy)
    fd, temporary = tempfile.mkstemp(prefix='.alred-backup-', suffix='.part', dir=path.parent)
    try:
        with os.fdopen(fd, 'w+b') as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        check()
        os.link(temporary, path)
        if os.name == 'posix':
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def transfer(incoming, outgoing, maximum, parent, check, policy):
    total, digest = 0, hashlib.sha256()
    while True:
        check()
        capacity(parent, 2 * CHUNK, policy)
        data = incoming.read(min(CHUNK, maximum - total + 1))
        if not data:
            break
        total += len(data)
        if total > maximum:
            fail('入力サイズが見積りまたは復号上限を超えています。')
        digest.update(data)
        outgoing.write(data)
    return total, digest.hexdigest()


def encrypt(input_path, output_path, passphrase, *, check=lambda: None, policy=DEFAULT):
    secret = password(passphrase)
    with source(input_path) as (incoming, info):
        if incoming.read(2) != b'\x1f\x8b':
            fail('暗号化対象は準備済みの tar.gz を指定してください。')
        incoming.seek(0)
        with destination(output_path, info.st_size + 65536, check, policy) as outgoing:
            with pyzipper.AESZipFile(outgoing, 'w', compression=pyzipper.ZIP_STORED, allowZip64=True) as archive:
                archive.setpassword(secret)
                archive.setencryption(pyzipper.WZ_AES, nbits=256)
                with archive.open(MEMBER, 'w', force_zip64=True) as encrypted:
                    count, digest = transfer(incoming, encrypted, info.st_size, Path(output_path).absolute().parent, check, policy)
                if count != info.st_size:
                    fail('暗号化中に入力サイズが変更されました。')
            # Verify source stability before destination is atomically published.
            current = os.fstat(incoming.fileno())
            if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (current.st_size, current.st_mtime_ns, current.st_ctime_ns):
                fail('暗号化中に入力が変更されました。')
    return dict(format=FORMAT, plaintext_sha256=digest, plaintext_bytes=count, encrypted_bytes=Path(output_path).stat().st_size)


def _directory_bound(stream, size):
    """Reject huge/multi-entry central directories before the ZIP library parses."""
    if size < 22:
        fail('暗号化 archive が短縮されています。')
    stream.seek(-22, 2)
    raw = stream.read(22)
    sig, disk, cd_disk, disk_count, total_count, cd_size, offset, comment = struct.unpack('<4s4H2LH', raw)
    if sig != b'PK\x05\x06' or disk or cd_disk or comment or total_count != 1 or disk_count != 1 or cd_size > 65536:
        fail('単一 member の暗号化 archive ではありません。')
    end = size - 22
    if offset == 0xffffffff:
        if size < 98:
            fail('ZIP64 header が短縮されています。')
        stream.seek(size - 42)
        signature, disk, zoffset, disks = struct.unpack('<4sLQL', stream.read(20))
        if signature != b'PK\x06\x07' or disk or disks != 1 or zoffset + 56 != size - 42:
            fail('ZIP64 locator が不正です。')
        stream.seek(zoffset)
        fields = struct.unpack('<4sQ2H2L4Q', stream.read(56))
        if fields[0] != b'PK\x06\x06' or fields[1] != 44 or fields[4:8] != (0, 0, 1, 1) or fields[8] != cd_size:
            fail('ZIP64 directory が不正です。')
        offset, end = fields[9], zoffset
    if offset + cd_size != end:
        fail('ZIP directory の境界が一致しません。')
    stream.seek(0)


@contextmanager
def envelope(incoming, size, maximum_bytes):
    """Share the bounded AE-2 metadata check with upload admission."""
    try:
        _directory_bound(incoming, size)
        with pyzipper.AESZipFile(incoming, 'r') as archive:
            members = archive.infolist()
            if len(members) != 1:
                fail('暗号化 archive の member 数が一致しません。')
            member = members[0]
            if (member.filename != MEMBER or member.header_offset != 0 or member.wz_aes_version != 2
                    or member.wz_aes_vendor_id != b'AE' or member.wz_aes_strength != 3
                    or member.compress_type != pyzipper.ZIP_STORED or not member.flag_bits & 1):
                fail('AES-256 AE-2／単一 tar.gz member の形式を確認してください。')
            if member.file_size > maximum_bytes:
                raise DecryptionLimit('AES-256 AE-2／単一 tar.gz member の形式を確認してください。')
            yield archive, member
    except (pyzipper.BadZipFile, EOFError, struct.error, UnicodeDecodeError) as exc:
        raise BackupCryptoError('passphrase が一致しないか暗号化 archive が破損しています。復元先は公開していません。') from exc


def decrypt(input_path, output_path, passphrase, *, maximum_bytes, check=lambda: None, policy=DEFAULT):
    secret = password(passphrase)
    if not isinstance(maximum_bytes, int) or isinstance(maximum_bytes, bool) or maximum_bytes <= 0:
        fail('復号上限を正の byte 数で指定してください。')
    try:
        with source(input_path) as (incoming, info):
            if info.st_size > maximum_bytes + 65536:
                raise DecryptionLimit('暗号化 archive が復号上限を超えています。')
            with envelope(incoming, info.st_size, maximum_bytes) as (archive, member):
                archive.setpassword(secret)
                with destination(output_path, member.file_size, check, policy) as outgoing:
                    with archive.open(member, 'r') as plain:
                        count, digest = transfer(plain, outgoing, member.file_size, Path(output_path).absolute().parent, check, policy)
                    if count != member.file_size:
                        fail('復号したサイズが一致しません。')
                    outgoing.seek(0)
                    if outgoing.read(2) != b'\x1f\x8b':
                        fail('復号した member が tar.gz ではありません。')
                    current = os.fstat(incoming.fileno())
                    if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (current.st_size, current.st_mtime_ns, current.st_ctime_ns):
                        fail('復号中に入力が変更されました。')
        return dict(format=FORMAT, plaintext_sha256=digest, plaintext_bytes=count, verified_encryption=True, verified_backup=False)
    except RuntimeError as exc:
        if str(exc).startswith('Bad password for file '):
            raise BackupCryptoError('passphrase が一致しません。復元先は公開していません。') from exc
        raise
    except (pyzipper.BadZipFile, EOFError, struct.error) as exc:
        raise BackupCryptoError('passphrase が一致しないか暗号化 archive が破損しています。復元先は公開していません。') from exc
