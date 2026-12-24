"""Bounded snapshot archive and isolated inspection; never activates a restore."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import zlib

from .archive_headers import bounded_headers
from .backup_crypto import capacity, destination, source
from .backup_snapshot import BackupSnapshotError, fail, relative, _integrity, private_parents
from .runtime_capacity import DEFAULT

MAX_MANIFEST = 16 * 1024**2


class ExpansionLimit(BackupSnapshotError):
    """The expanded archive exceeds the configured limit."""


def validate_manifest(value):
    if not isinstance(value, dict) or value.get('schema_version') != 1 or not isinstance(value.get('files'), list):
        fail('backup manifest の schema が不正です。')
    if not 1 <= len(value['files']) <= 100000 or value.get('restores_runtime') is not False or value.get('requires_restore_finalize') is not True:
        fail('backup manifest の対象数・復旧契約が不正です。')
    names, total = set(), 0
    for entry in value['files']:
        if not isinstance(entry, dict) or set(entry) != {'path', 'kind', 'category', 'size', 'sha256'}:
            fail('backup manifest の file 項目が不正です。')
        name = relative(entry['path'])
        if (name in names or entry['kind'] not in {'file', 'sqlite'} or type(entry['size']) is not int
                or entry['size'] < 0 or not isinstance(entry['category'], str) or len(entry['category']) > 64
                or not isinstance(entry['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', entry['sha256'])):
            fail('backup manifest の file 型・重複・hash が不正です。')
        names.add(name); total += entry['size']
    for name in names:
        if any(parent.as_posix() in names for parent in Path(name).parents if parent.as_posix() != '.'):
            fail('backup manifest に file／directory の衝突があります。')
    return total


def create(folder, manifest, output, *, check, policy=DEFAULT):
    total = validate_manifest(manifest)
    raw = (json.dumps(manifest, sort_keys=True, ensure_ascii=False) + '\n').encode()
    if len(raw) > MAX_MANIFEST:
        fail('backup manifest が上限を超えています。')
    folder = Path(folder).absolute()
    if folder.resolve() != folder or not folder.is_dir():
        fail('snapshot の実 directory を指定してください。')
    overhead = (len(manifest['files']) + 1) * 2048 + len(raw) + 65536
    with destination(output, total + overhead, check, policy) as stream:
        with gzip.GzipFile(fileobj=stream, mode='wb', filename='', mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode='w|', format=tarfile.PAX_FORMAT, copybufsize=1024**2) as tar:
                header = tarfile.TarInfo('manifest.json'); header.size = len(raw); header.mode = 0o600
                tar.addfile(header, io.BytesIO(raw))
                for entry in manifest['files']:
                    check()
                    with source(folder / entry['path']) as (incoming, info):
                        if info.st_size != entry['size']:
                            fail('snapshot の file size が変わっています。')
                        digest = hashlib.sha256()
                        class Reader:
                            def read(self, count):
                                check(); capacity(Path(output).absolute().parent, 2 * 1024**2, policy)
                                data = incoming.read(count); digest.update(data); return data
                        header = tarfile.TarInfo(entry['path']); header.size = info.st_size; header.mode = 0o600
                        tar.addfile(header, Reader())
                        if incoming.read(1) or digest.hexdigest() != entry['sha256']:
                            fail('snapshot の file hash が一致しません。')
    return dict(files=len(manifest['files']), logical_bytes=total, archive_bytes=Path(output).stat().st_size)


def inspect_archive(archive_path, output_folder, *, maximum_bytes, check, policy=DEFAULT, prepare_web_restore=False):
    if type(prepare_web_restore) is not bool:
        fail('Web 復元準備の指定は boolean にしてください。')
    if type(maximum_bytes) is not int or maximum_bytes <= 0:
        fail('復元準備の総サイズ上限を指定してください。')
    output = Path(output_folder).absolute()
    if output.exists() or output.is_symlink() or output.parent.resolve() != output.parent or not output.parent.is_dir():
        fail('復元準備は実 directory 配下の新しい保存先を指定してください。')
    check()
    temporary = Path(tempfile.mkdtemp(prefix='.alred-restore-', dir=output.parent))
    try:
        with source(archive_path) as (incoming, info):
            # Includes file padding/PAX header budget, independent of compression ratio.
            limit = maximum_bytes + MAX_MANIFEST + 100001 * 2048 + 65536
            with gzip.GzipFile(fileobj=incoming, mode='rb') as uncompressed:
                class Reader:
                    read_bytes = 0
                    def read(self, count):
                        check()
                        data = uncompressed.read(min(count, limit - self.read_bytes + 1))
                        self.read_bytes += len(data)
                        if self.read_bytes > limit:
                            raise ExpansionLimit('展開サイズが上限を超えています。')
                        return data
                reader = Reader()
                with tarfile.open(fileobj=reader, mode='r|', tarinfo=bounded_headers(fail)) as tar:
                    first = tar.next()
                    if first is None or first.name != 'manifest.json' or not first.isfile() or first.size > MAX_MANIFEST or first.size <= 0:
                        fail('先頭に有効な backup manifest がありません。')
                    try:
                        manifest = json.load(tar.extractfile(first))
                    except (ValueError, UnicodeError):
                        fail('backup manifest の JSON が不正です。')
                    total = validate_manifest(manifest)
                    if total > maximum_bytes:
                        raise ExpansionLimit('復元予定サイズが上限を超えています。')
                    capacity(temporary, total + 2 * 1024**2, policy)
                    expected = {entry['path']: entry for entry in manifest['files']}
                    seen = set()
                    for member in tar:
                        if member.name == 'manifest.json' and not seen:
                            # TarFile iteration re-yields the first member after next().
                            if member is first:
                                continue
                        check()
                        if member.name not in expected or member.name in seen or not member.isfile():
                            fail('余分・重複・link／特殊 member を含む backup です。')
                        entry = expected[member.name]
                        if member.size != entry['size']:
                            fail('backup member のサイズが manifest と一致しません。')
                        seen.add(member.name)
                        target = temporary / member.name
                        private_parents(temporary, target.parent)
                        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                        digest, count = hashlib.sha256(), 0
                        with os.fdopen(fd, 'wb') as copied, tar.extractfile(member) as original:
                            while True:
                                check(); capacity(temporary, 2 * 1024**2, policy)
                                data = original.read(min(1024**2, member.size - count + 1))
                                if not data: break
                                count += len(data); digest.update(data); copied.write(data)
                            copied.flush(); os.fsync(copied.fileno())
                        if count != entry['size'] or digest.hexdigest() != entry['sha256']:
                            fail('backup member の hash が一致しません。')
                        if entry['kind'] == 'sqlite':
                            _integrity(target)
                    if seen != expected.keys():
                        fail('backup に不足した member があります。')
                    if tar.fileobj.buf.strip(b'\0'):
                        fail('tar 終端の後に余分なデータがあります。')
                # Read through gzip trailer so truncation/CRC failure cannot publish.
                while True:
                    tail = reader.read(1024**2)
                    if not tail: break
                    if tail.strip(b'\0'):
                        fail('tar 終端の後に余分なデータがあります。')
                current = os.fstat(incoming.fileno())
                if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (current.st_size, current.st_mtime_ns, current.st_ctime_ns):
                    fail('検査中に backup が変更されました。')
        check()
        if prepare_web_restore:
            from .webui.config import atomic_private
            private_parents(temporary, temporary/'web')
            marker=temporary/'web/restore-required.json'
            if marker.exists() or marker.is_symlink():
                fail('未完了の Web 復元 marker を含む archive は有効化できません。')
            atomic_private(marker,b'{"schema_version":1,"phase":"extracted","ready_for_activation":false}\n')
        # Never replace an existing restoration target, including concurrent creation.
        output.mkdir(mode=0o700)
        try:
            os.rename(temporary, output)
        except BaseException:
            output.rmdir()
            raise
        return dict(manifest=manifest, folder=str(output), verified_files=True, activated=False)
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError) as exc:
        from .backup_snapshot import BackupSnapshotError
        raise BackupSnapshotError('backup archive が不正または短縮されています。') from exc
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
