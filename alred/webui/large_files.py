"""Bounded-memory verified files and atomic ZIP generation."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import stat
import time
import zipfile

from .config import WebUIError

CHUNK = 1024**2
MAX_MANIFEST = 64 * CHUNK


def bulk_file_checkpoint(check):
    """Poll authorization and cancellation during private file I/O only."""
    next_poll = 0.0

    def poll():
        nonlocal next_poll
        if time.monotonic() >= next_poll:
            check()
            next_poll = time.monotonic() + 0.25

    return poll


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def strict_json(raw):
    """Reject duplicate keys and non-JSON constants before resolving any resource."""
    import json

    def reject(value):
        raise ValueError

    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=reject)


def fail():
    raise WebUIError('WEBUI_JOB_RESULT', '保存ファイルの形式・所有者・サイズ・hash を確認してください。', 409)


@contextmanager
def opened(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise WebUIError('WEBUI_JOB_RESULT', '保存ファイルを読み取れません。', 409) from exc
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
            fail()
        yield stream


def digest_file(stream, check=lambda: None):
    digest = hashlib.sha256()
    while chunk := stream.read(CHUNK):
        check()
        digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class FileSource:
    path: Path
    sha256: str
    size: int

    def __len__(self):
        return self.size

    def verify(self, check=lambda: None):
        with opened(self.path) as stream:
            if os.fstat(stream.fileno()).st_size != self.size or digest_file(stream, check) != self.sha256:
                fail()
        return self

    def copy(self, destination, check=lambda: None):
        destination = Path(destination)
        temporary = destination.with_name('.copy-' + secrets.token_hex(16))
        try:
            with opened(self.path) as source:
                if os.fstat(source.fileno()).st_size != self.size:
                    fail()
                fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'wb') as output:
                    digest, total = hashlib.sha256(), 0
                    while chunk := source.read(CHUNK):
                        check()
                        from .audit_usage import require_capacity
                        require_capacity(None, path=destination.parent, additional_bytes=2 * CHUNK)
                        total += len(chunk)
                        if total > self.size:
                            fail()
                        digest.update(chunk)
                        output.write(chunk)
                    if total != self.size or digest.hexdigest() != self.sha256:
                        fail()
                    output.flush()
                    os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def write_input(path, content):
    if isinstance(content, FileSource):
        content.copy(path)
    else:
        from ..inventory_export import write_export
        write_export(path, content)


def create_archive(folder, files, manifest, check, policy, *, progress=None):
    from .audit_usage import require_capacity
    # Store only supplies the management path to the common capacity guard.
    from types import SimpleNamespace
    store = SimpleNamespace(state=Path(policy['state']))
    source_size = sum(f['size'] for f in files)
    processed = completed = 0

    def report(stage='packing'):
        if progress:
            progress(phase='archiving', archive=dict(
                stage=stage, files_done=completed, files_total=len(files),
                bytes_done=processed, bytes_total=source_size,
            ))

    poll = bulk_file_checkpoint(check)
    poll()
    report()
    reserve = source_size + source_size // 100 + len(files) * 1024 + len(manifest) + CHUNK
    require_capacity(store, path=folder, additional_bytes=reserve)
    require_capacity(store)
    temporary, destination = folder / '.result.zip.part', folder / 'result.zip'
    if temporary.exists() or destination.exists():
        raise WebUIError('WEBUI_ARCHIVE_EXISTS', '既存の ZIP を上書きできません。', 409)
    maximum = policy['max_archive_bytes']
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as output:
            with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                for file in files:
                    poll()
                    from .artifact_sources import path_for
                    with opened(path_for(folder, file)) as source, archive.open(file['path'], 'w', force_zip64=True) as target:
                        digest, total = hashlib.sha256(), 0
                        while chunk := source.read(CHUNK):
                            poll()
                            require_capacity(store, path=folder, additional_bytes=2 * CHUNK)
                            total += len(chunk)
                            if total > file['size']:
                                fail()
                            digest.update(chunk)
                            target.write(chunk)
                            processed += len(chunk)
                            if total < file['size']:
                                report()
                            if maximum and output.tell() > maximum:
                                raise WebUIError('WEBUI_ARCHIVE_LIMIT', 'ZIP が設定上限を超えました。個別取得または設定の見直しを行ってください。', 409)
                        if total != file['size'] or digest.hexdigest() != file['sha256']:
                            fail()
                    completed += 1
                    report()
                archive.writestr('artifacts.json', manifest)
            output.flush()
            os.fsync(output.fileno())
            if maximum and output.tell() > maximum:
                raise WebUIError('WEBUI_ARCHIVE_LIMIT', 'ZIP が設定上限を超えました。', 409)
        report('verifying')
        with opened(temporary) as stream:
            size, digest = os.fstat(stream.fileno()).st_size, digest_file(stream, poll)
        # Never reuse a cached permission/cancellation check at publication.
        check()
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return dict(size=size, sha256=digest, archive_state='ready', warning_bytes=policy['warning_bytes'], size_warning=size >= policy['warning_bytes'])
