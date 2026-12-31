"""Bounded Docker-save inspection; layer payloads are hashed, never extracted."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import zlib

from .archive_headers import bounded_headers
from .clab_servers import ServerError
from .lab_images import image
from .project import ProjectError

MAX_JSON = 8 * 1024**2


def fail(message):
    raise ServerError(message, 'CLAB_IMAGE_ARCHIVE')


def member_name(value):
    if (not isinstance(value, str) or len(value) > 512 or not re.fullmatch(r'[A-Za-z0-9_./-]+', value)
            or any(v in {'', '.', '..'} for v in value.split('/'))):
        fail('Image archive の member path が不正です。')
    return value


Header = bounded_headers(fail)

class Reader:
    def __init__(self, stream, maximum, check):
        self.stream, self.maximum, self.check = stream, maximum, check
        self.count, self.digest = 0, hashlib.sha256()

    def read(self, size=-1):
        self.check()
        if size < 0 or size > MAX_JSON:
            fail('Image archive の読取要求が上限を超えています。')
        value = self.stream.read(min(size, self.maximum - self.count + 1))
        self.count += len(value)
        if self.count > self.maximum:
            fail('Image archive の容量上限を超えています。')
        self.digest.update(value)
        return value


def _json(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                fail('Image metadata に重複 key があります。')
            result[k] = v
        return result
    return json.loads(raw, object_pairs_hook=unique)


def inspect_archive(filename, *, maximum_archive_bytes=64 * 1024**3,
                    maximum_content_bytes=128 * 1024**3, check=lambda: None, progress=None):
    for limit in (maximum_archive_bytes, maximum_content_bytes):
        if type(limit) is not int or not 1024 <= limit <= 1024**4:
            fail('Image 検査の容量上限は 1 KiB～1 TiB の byte 数で指定してください。')
    path = Path(filename).absolute()
    if path.resolve() != path:
        fail('Image archive は symlink のない通常 file を指定してください。')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as original:
        before = os.fstat(original.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum_archive_bytes:
            fail('Image archive の file 種別または容量を確認してください。')
        magic = original.read(2); original.seek(0)
        raw = Reader(original, maximum_archive_bytes, check)
        compressed = gzip.GzipFile(fileobj=raw) if magic == b'\x1f\x8b' else None
        content = Reader(compressed or raw, maximum_content_bytes, check)
        hashes, documents, directories, sizes, json_bytes = {}, {}, set(), {}, 0
        try:
            if progress:
                progress('verify', 0, before.st_size)
            with tarfile.open(fileobj=content, mode='r|', bufsize=256*1024, tarinfo=Header) as archive:
                for item in archive:
                    check()
                    name = member_name(item.name.rstrip('/') if item.isdir() else item.name)
                    if name in hashes or name in directories or len(hashes) + len(directories) >= 4096:
                        fail('Image archive の重複 member または件数上限です。')
                    if item.isdir():
                        directories.add(name); continue
                    if not item.isfile() or item.issparse() or item.size < 0 or item.size > maximum_content_bytes:
                        fail('Image archive の外側 member は通常 file のみ許可します。')
                    keep = name.endswith('.json') or name.endswith('/json') or name in {'repositories','manifest.json'}
                    if keep and (item.size > MAX_JSON or json_bytes + item.size > 2 * MAX_JSON):
                        fail('Image metadata の容量上限を超えています。')
                    if keep: json_bytes += item.size
                    digest, chunks = hashlib.sha256(), []
                    with archive.extractfile(item) as stream:
                        while True:
                            check()
                            block = stream.read(1024**2)
                            if not block: break
                            digest.update(block)
                            if progress:
                                progress("verify", raw.count, before.st_size)
                            if keep: chunks.append(block)
                    sizes[name] = item.size
                    hashes[name] = digest.hexdigest()
                    if keep: documents[name] = b''.join(chunks)
                # Include padding in bounds/hash and validate gzip trailer; no hidden second tar.
                while True:
                    block = archive.fileobj.read(1024**2)
                    if not block: break
                    if block.strip(b'\0'):
                        fail('Image archive の末尾に未解釈の内容があります。')
            after = os.fstat(original.fileno())
            if (raw.count != before.st_size or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)
                    != (after.st_size,after.st_mtime_ns,after.st_ctime_ns)):
                fail('検査中に Image archive が変更されました。')
            result = metadata(hashes, documents, directories, sizes)
            return dict(schema_version=1, archive_sha256=raw.digest.hexdigest(), archive_bytes=raw.count,
                        content_bytes=content.count, members=len(hashes)+len(directories),
                        verified=True, trusted_source=False, runtime_ready=False, **result)
        except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, UnicodeError, json.JSONDecodeError, RecursionError, KeyError, TypeError) as exc:
            raise ServerError('Image archive の形式・metadata・欠損を確認してください。', 'CLAB_IMAGE_ARCHIVE') from exc
        finally:
            if compressed is not None: compressed.close()


def matches_id(value, observed):
    """Accept only a fixed config or reproducible uncompressed manifest ID."""
    return bool(observed) and observed in (
        value.get('image_config_digest', value.get('image_id')), value.get('manifest_digest'))


def manifest_digest(config, layers, hashes, sizes):
    # The serialized descriptor order and media types are part of this digest.
    def descriptor(media, name):
        return dict(mediaType='application/vnd.docker.' + media,
                    digest='sha256:' + hashes[name], size=sizes[name])
    manifest = dict(schemaVersion=2, mediaType='application/vnd.docker.distribution.manifest.v2+json',
                    config=descriptor('container.image.v1+json', config),
                    layers=[descriptor('image.rootfs.diff.tar', name) for name in layers])
    payload = json.dumps(manifest, separators=(',', ':')).encode()
    return 'sha256:' + hashlib.sha256(payload).hexdigest()


def metadata(hashes, documents, directories, sizes):
    manifest = _json(documents.get('manifest.json', b'null'))
    if not isinstance(manifest, list) or len(manifest) != 1 or not isinstance(manifest[0], dict):
        fail('単一 image の Docker save manifest.json が必要です。OCI index／複数 image は未対応です。')
    entry = manifest[0]
    if set(entry) != {'Config','RepoTags','Layers'} or not isinstance(entry['RepoTags'], list) or len(entry['RepoTags']) != 1:
        fail('単一 TAG の Config／RepoTags／Layers を指定した形式だけに対応します。')
    tag = entry['RepoTags'][0]
    try: image(tag)
    except ProjectError as exc: raise ServerError(str(exc), 'CLAB_IMAGE_ARCHIVE') from exc
    if '@' in tag: fail('archive の RepoTags は repository:tag を指定してください。')
    config = member_name(entry['Config'])
    config_digest = hashes.get(config)
    if config != str(config_digest) + '.json':
        fail('Config file 名と SHA-256 が一致しないか、未対応の形式です。')
    config_data = _json(documents[config])
    if not isinstance(config_data, dict) or config_data.get('os') != 'linux':
        fail('Linux platform の image config が必要です。')
    arch, variant = config_data.get('architecture'), config_data.get('variant', '')
    if not isinstance(arch, str) or not re.fullmatch(r'[a-z0-9_]{1,32}', arch) or not isinstance(variant,str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{0,32}', variant):
        fail('Image platform の形式が不正です。')
    layers, rootfs = entry['Layers'], config_data.get('rootfs')
    if not isinstance(layers, list) or len(layers) > 1024 or not isinstance(rootfs, dict) or rootfs.get('type') != 'layers':
        fail('Image layer の定義が不正です。')
    digests = rootfs.get('diff_ids')
    if not isinstance(digests, list) or len(digests) != len(layers):
        fail('Image layer と diff_ids の件数が一致しません。')
    allowed = {'manifest.json',config,'repositories'}
    for layer, digest in zip(layers,digests):
        layer = member_name(layer)
        if (not re.fullmatch(r'[a-f0-9]{64}/layer.tar', layer) or hashes.get(layer) is None
                or digest != 'sha256:' + hashes[layer]):
            fail('非圧縮 layer の SHA-256 が一致しないか、未対応の形式です。')
        directory = layer.rsplit('/',1)[0]
        allowed.update((layer,directory+'/json',directory+'/VERSION'))
    if set(hashes) - allowed or any(not any(v.startswith(d+'/') for v in allowed) for d in directories):
        fail('Image archive に未対応または未参照の member があります。')
    return dict(format='docker-save-v1', repository=tag.rsplit(':',1)[0], tag=tag.rsplit(':',1)[1],
                manifest_digest=manifest_digest(config, layers, hashes, sizes),
                reference=tag, image_config_digest='sha256:'+config_digest,
                platform='linux/'+arch+('/'+variant if variant else ''), layers=len(layers))
