"""Portable, verified Operation members. No Web database or server dependency."""
from contextlib import contextmanager
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tarfile

from .operation import OperationPathError, load_operation_location, validate_change_id

CHUNK = 1024**2


def safe(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise OperationPathError('Operation content rejects symlinks')
    return path


@contextmanager
def guard(root, *, shared=False):
    root = safe(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / '.content.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise OperationPathError('Operation content lock is invalid')
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise OperationPathError("Operation content is busy; retry after completion") from exc
        yield
    finally:
        os.close(fd)


def digest(path):
    with safe(path).open('rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OperationPathError('Operation member is not a regular file')
        value = hashlib.sha256()
        while chunk := stream.read(CHUNK):
            value.update(chunk)
    return value.hexdigest()


def signature(path):
    info = safe(path).stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=64)
def verified_archive(path, identity, expected):
    if digest(path) != expected or signature(path) != identity:
        raise OperationPathError('Operation archive checksum mismatch')
    return True


def retain(root, change_id, reference):
    validate_change_id(change_id)
    if not reference or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in reference):
        raise OperationPathError('Invalid Operation reference')
    with guard(root):
        folder = safe(Path(root) / '.references' / change_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = folder / reference
        if not target.exists():
            with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
                json.dump({'schema_version': 1, 'change_id': change_id, 'reference': reference}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        for directory in (folder, folder.parent, Path(root)):
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


def protected(root, change_id):
    validate_change_id(change_id)
    folder = safe(Path(root) / '.references' / change_id)
    return folder.exists() and any(folder.iterdir())


def _member(source, expected_hash):
    member = Path(source['member'])
    if member.is_absolute() or '..' in member.parts or not member.parts:
        raise OperationPathError('Invalid Operation member path')
    if len(expected_hash) != 64 or any(c not in '0123456789abcdef' for c in expected_hash):
        raise OperationPathError('Invalid Operation member hash')
    return member


def _location(root, change_id):
    location = load_operation_location(root, change_id)
    if not location or location['metadata']['change_id'] != change_id:
        raise OperationPathError('Operation location is missing or mismatched')
    relative = Path(location['spec']['relative_path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise OperationPathError('Invalid Operation location')
    return location['spec'], safe(root / relative)


@contextmanager
def manifest_members(source):
    """Resolve members of one live Operation under one shared location lock."""
    root = safe(Path(source['root']))
    ident = validate_change_id(source['change_id'])
    with guard(root, shared=True):
        spec, directory = _location(root, ident)
        if spec['state'] == 'live':
            def resolve(entry, digest, size):
                if entry['root'] != source['root'] or entry['change_id'] != ident:
                    raise OperationPathError('Mismatched Operation member source')
                return safe(directory / _member(entry, digest))
            yield resolve
            return
    # Archive extraction can require an exclusive lock.
    yield member_path


def member_path(source, expected_hash, expected_size):
    root = safe(Path(source['root']))
    change_id = validate_change_id(source['change_id'])
    member = _member(source, expected_hash)

    # Concurrent previews often resolve the same live Before. Only archive
    # extraction writes cache files and requires the exclusive content lock.
    with guard(root, shared=True):
        spec, path = _location(root, change_id)
        if spec['state'] == 'live':
            return safe(path / member)
    with guard(root):
        spec, path = _location(root, change_id)
        if spec['state'] == 'live':
            return safe(path / member)
        if spec['state'] != 'archived':
            raise OperationPathError('Operation location is unavailable')
        archive_hash = spec['archive_sha256'].removeprefix('sha256:')
        checksum = safe(path.with_suffix(path.suffix + '.sha256'))
        if checksum.read_text().split() != [archive_hash, path.name]:
            raise OperationPathError('Operation archive checksum mismatch')
        verified_archive(str(path), signature(path), archive_hash)
        cache = safe(root / '.read-cache')
        cache.mkdir(mode=0o700, exist_ok=True)
        target = cache / expected_hash
        if target.exists() and target.stat().st_size == expected_size and digest(target) == expected_hash:
            return target
        from .runtime_capacity import inspect_capacity
        # Archive extraction is bounded by the fixed, verified artifact size.
        if inspect_capacity(cache, additional_bytes=expected_size + CHUNK)["status"] not in {"ok", "warning"}:
            raise OperationPathError("Insufficient space for Operation read cache")
        temporary = cache / ('.part-' + secrets.token_hex(16))
        found, names = False, set()
        try:
            with tarfile.open(path, 'r|gz') as archive:
                for item in archive:
                    name = Path(item.name)
                    if item.name in names or not item.isfile() or name.is_absolute() or '..' in name.parts or (not item.name.startswith('operation/') and item.name != 'operation-archive-manifest.yaml'):
                        raise OperationPathError('Unsafe or duplicate archive member')
                    names.add(item.name)
                    if item.name != 'operation/' + member.as_posix():
                        continue
                    if item.size != expected_size:
                        raise OperationPathError('Operation member size mismatch')
                    stream = archive.extractfile(item)
                    value, size = hashlib.sha256(), 0
                    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as output:
                        while chunk := stream.read(CHUNK):
                            size += len(chunk)
                            if size > expected_size:
                                raise OperationPathError('Operation member exceeds expected size')
                            value.update(chunk)
                            output.write(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                    if size != expected_size or value.hexdigest() != expected_hash:
                        raise OperationPathError('Operation member hash mismatch')
                    found = True
            if not found:
                raise OperationPathError('Operation member missing from archive')
            os.replace(temporary, target)
            return target
        finally:
            temporary.unlink(missing_ok=True)
