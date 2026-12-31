"""Import a pinned Docker TAG from an enabled local server without a pull."""

import gzip
import io
import zlib
import os
import json
import re
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

from . import clab_image_catalog as catalog
from . import clab_servers as servers
from .clab_environment import (
    DIGEST,
    TAG,
    LocalProbeRunner,
    ProbeError,
    probe,
    repository,
)
from .clab_image_archive import Header, MAX_JSON, _json, member_name
from .clab_registry_store import readonly, transaction
from .clab_image_archive import matches_id
from .clab_servers import ServerError
from .lab_image_preflight import architecture
from .runtime_capacity import DEFAULT
from .webui.config import WebUIError

LIMIT = 64 * 1024**3
BLOCK_BYTES = 2 * 1024**2
SPACE_INTERVAL = 16 * 1024**2


def drain(stream, previous):
    """Bound dirty data shared with SQLite on slow, virtualised disks."""
    if stream.tell() - previous >= SPACE_INTERVAL:
        stream.flush()
        getattr(os, "fdatasync", os.fsync)(stream.fileno())
        return stream.tell()
    return previous


class SaveBlocks(io.RawIOBase):
    """Bounded random access to a Docker stream whose manifest can arrive last."""

    def __init__(self, scratch):
        self.scratch = scratch
        self.offsets = [0]
        self.pending = bytearray()
        self.size = self.position = 0
        self.cached = b""
        self.index = -1

    def append(self, chunk):
        self.size += len(chunk)
        if self.size > LIMIT:
            raise ServerError("Image の容量上限を超えました。")
        view = memoryview(chunk)
        while view:
            n = min(len(view), BLOCK_BYTES - len(self.pending))
            self.pending.extend(view[:n])
            view = view[n:]
            if len(self.pending) == BLOCK_BYTES:
                self.finish_block()

    def finish_block(self):
        if self.pending:
            self.scratch.write(zlib.compress(self.pending, 1))
            self.offsets.append(self.scratch.tell())
            self.pending.clear()

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=os.SEEK_SET):
        pos = {os.SEEK_SET: 0, os.SEEK_CUR: self.position, os.SEEK_END: self.size}[
            whence
        ] + offset
        if pos < 0:
            raise ValueError("negative Docker save offset")
        self.position = pos
        return pos

    def readinto(self, buf):
        if self.position >= self.size:
            return 0
        index, offset = divmod(self.position, BLOCK_BYTES)
        if index != self.index:
            start, end = self.offsets[index : index + 2]
            self.scratch.seek(start)
            decoder = zlib.decompressobj()
            expected = min(BLOCK_BYTES, self.size - index * BLOCK_BYTES)
            block = decoder.decompress(self.scratch.read(end - start), expected + 1)
            if len(block) != expected or not decoder.eof or decoder.unused_data:
                raise ServerError("Docker save の一時データが破損しています。")
            self.cached, self.index = block, index
        count = min(len(buf), len(self.cached) - offset)
        buf[:count] = memoryview(self.cached)[offset : offset + count]
        self.position += count
        return count


def canonical(reference):
    repo, sep, tag = reference.rpartition(":")
    if not sep or not TAG.fullmatch(tag) or len(reference) > 512:
        raise ServerError("repository:tag を指定してください。")
    try:
        return repository(repo) + ":" + tag
    except ProbeError as exc:
        raise ServerError(str(exc)) from exc


def source(db, pin, projects):
    server = servers.get(db, pin["server_id"])
    if (
        not server["enabled"]
        or server["transport"] != "local"
        or server["revision"] != pin["server_revision"]
    ):
        raise ServerError("有効なローカル実行サーバーと登録版を再確認してください。")
    allowed = server["allowed_projects"]
    if not projects or ("*" not in allowed and not set(projects) <= set(allowed)):
        raise ServerError("取得元の利用可能 Project の範囲で登録してください。")
    ref = canonical(pin["reference"])
    if not DIGEST.fullmatch(pin["image_id"]) or not pin["daemon_id"]:
        raise ServerError("Docker daemon と Image ID を指定してください。")
    for row in catalog.listing(db):
        meta = row["inspection"]
        if canonical(meta["reference"]) == ref:
            msg = (
                "登録済みです。"
                if matches_id(meta, pin["image_id"])
                else "同じ TAG の別 Image が登録済みです。"
            )
            raise ServerError(
                ref + " は" + msg + "一覧を確認してください。", "CLAB_IMAGE_CONFLICT"
            )
    return server


def inventory(server, check):
    run = LocalProbeRunner(endpoint=server["docker_endpoint"], check=check)
    value = probe(
        run,
        server_id=server["id"],
        revision=server["revision"],
        endpoint=server["docker_endpoint"],
        check=check,
    )
    return run, value


def verify(server, pin, check):
    run, value = inventory(server, check)
    if (
        not value["image_inventory_complete"]
        or value.get("daemon_id") != pin["daemon_id"]
        or not any(
            row["repository"] + ":" + row["tag"] == canonical(pin["reference"])
            and row["image_id"] == pin["image_id"]
            for row in value["images"]
        )
    ):
        raise ServerError(
            "Docker daemon・TAG・Image ID が変化したか未確認です。再取得してください。",
            "CLAB_IMAGE_CONFLICT",
        )
    return run


def normalize(source, output, check, progress):
    """Repack only the referenced content of a local Docker blob-layout save.
    Never extract paths or forward a second manifest/index to the target.
    The result still has to pass the complete legacy inspector.
    """
    with tarfile.open(fileobj=source, mode="r:", tarinfo=Header) as src:
        members = {}
        for item in src:
            check()
            name = member_name(item.name.rstrip("/") if item.isdir() else item.name)
            if (
                len(members) >= 4096
                or name in members
                or item.issparse()
                or not (item.isdir() or item.isfile())
                or item.size < 0
            ):
                raise ServerError("Docker save の member が不正です。")
            members[name] = item
        manifest = members.get("manifest.json")
        if not manifest or not manifest.isfile() or manifest.size > MAX_JSON:
            raise ServerError("Docker save の manifest.json を確認してください。")
        entries = _json(src.extractfile(manifest).read())
        if (
            not isinstance(entries, list)
            or len(entries) != 1
            or not isinstance(entries[0], dict)
        ):
            raise ServerError("単一 Image のみ取得できます。")
        entry = entries[0]
        config = entry.get("Config")
        if not isinstance(config, str) or not config.startswith("blobs/"):
            # Legacy layout: preserve all original tar bytes for the strict inspector.
            total = source.seek(0, os.SEEK_END)
            source.seek(0)
            progress("normalize", 0, total)
            while chunk := source.read(1024**2):
                check()
                output.write(chunk)
                progress("normalize", source.tell(), total)
            return
        layers = entry.get("Layers")
        if not isinstance(layers, list) or len(layers) > 1024:
            raise ServerError("Docker save の Layers を確認してください。")
        total = sum(
            members[n].size
            for n in {config, *(n for n in layers if isinstance(n, str))}
            if n in members
        )
        done = 0
        progress("normalize", done, total)
        with tarfile.open(
            fileobj=output, mode="w", format=tarfile.USTAR_FORMAT, copybufsize=1024**2
        ) as out:

            def copy(blob, suffix):
                if (
                    not isinstance(blob, str)
                    or not re.fullmatch(r"blobs/sha256/[a-f0-9]{64}", blob)
                    or blob not in members
                    or not members[blob].isfile()
                ):
                    raise ServerError("Docker save の blob を確認してください。")
                name = blob.rsplit("/", 1)[1] + suffix
                if name in copied:
                    return name
                copied.add(name)
                info = tarfile.TarInfo(name)
                info.size = members[blob].size
                with src.extractfile(members[blob]) as data:

                    class Checked:
                        def read(self, size):
                            nonlocal done
                            check()
                            progress("normalize", done, total)
                            chunk = data.read(size)
                            done += len(chunk)
                            return chunk

                    out.addfile(info, Checked())
                return name

            copied = set()
            value = dict(
                Config=copy(config, ".json"),
                RepoTags=entry.get("RepoTags"),
                Layers=[copy(blob, "/layer.tar") for blob in layers],
            )
            raw = json.dumps([value]).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(raw)
            out.addfile(info, io.BytesIO(raw))
        progress("normalize", done, total)


def prepare(
    server,
    pin,
    root,
    check=lambda: None,
    progress=lambda phase, done=0, total=None: None,
):
    root = catalog.root_directory(root)
    try:
        progress("probe")
        run = verify(server, pin, check)
        with tempfile.TemporaryDirectory(dir=root, prefix=".docker-save-") as folder:
            staged = Path(folder) / "image.tar"
            progress("save")
            with tempfile.TemporaryFile(dir=folder) as scratch:
                blocks = SaveBlocks(scratch)
                boundary = synced = 0

                def write(chunk):
                    nonlocal boundary, synced
                    if blocks.size >= boundary:
                        check()
                        boundary = blocks.size + SPACE_INTERVAL
                        catalog.require_space(root, boundary + SPACE_INTERVAL, DEFAULT)
                    blocks.append(chunk)
                    synced = drain(scratch, synced)
                    progress("save", blocks.size)

                result = run._execute(
                    (
                        "docker",
                        "--host",
                        server["docker_endpoint"],
                        "image",
                        "save",
                        canonical(pin["reference"]),
                    ),
                    stdout_sink=write,
                    timeout=3600,
                )
                if result["returncode"] or not blocks.size:
                    raise ServerError(
                        "ローカル Docker からの Image 取得に失敗しました。"
                    )
                blocks.finish_block()
                catalog.require_space(root, blocks.size + SPACE_INTERVAL, DEFAULT)
                with (
                    io.BufferedReader(blocks, buffer_size=1024**2) as source,
                    staged.open("xb") as target,
                    gzip.GzipFile(
                        filename="", mode="wb", compresslevel=1, fileobj=target, mtime=0
                    ) as output,
                ):
                    next_check = SPACE_INTERVAL
                    synced = 0

                    def conversion_progress(phase, done, total):
                        nonlocal next_check, synced
                        synced = drain(target, synced)
                        if done >= next_check:
                            catalog.require_space(root, SPACE_INTERVAL, DEFAULT)
                            next_check = done + SPACE_INTERVAL
                        progress(phase, done, total)

                    normalize(source, output, check, conversion_progress)
            staged.chmod(0o600)
            size = staged.stat().st_size
            progress("sync", size, size)
            with staged.open("rb") as stream:
                os.fsync(stream.fileno())
            check()

            def validate(meta):
                if canonical(meta["reference"]) != canonical(
                    pin["reference"]
                ) or not matches_id(meta, pin["image_id"]):
                    raise ServerError(
                        "取得した Image の TAG または ID が一致しません。",
                        "CLAB_IMAGE_CONFLICT",
                    )
                progress("recheck")
                verify(server, pin, check)

            return catalog._publish_staged(
                root,
                Path(folder),
                LIMIT,
                128 * 1024**3,
                check,
                DEFAULT,
                progress,
                validate=validate,
            )
    except (
        OSError,
        TimeoutError,
        ProbeError,
        tarfile.TarError,
        zlib.error,
        ValueError,
        RecursionError,
        EOFError,
    ) as exc:
        if isinstance(exc, ServerError):
            raise
        raise ServerError(
            "ローカル Docker の応答、archive 形式、保存容量を確認してください。",
            "CLAB_IMAGE_STORAGE",
        ) from exc


def status(view, items):
    server = view["server"]
    snap = (view.get("latest") or {}).get("result") or {}
    known = (
        server["enabled"]
        and view["environment_confirmed"]
        and snap.get("image_inventory_complete")
        and isinstance(snap.get("images"), list)
    )
    ids = {
        r["repository"] + ":" + r["tag"]: r["image_id"]
        for r in snap.get("images") or []
    }
    result = {}
    for row in items:
        meta = row["inspection"]
        found = ids.get(canonical(meta["reference"]))
        state = "UNCONFIRMED"
        permitted = server["allowed_projects"]
        scope = row.get("allowed_projects", permitted)
        shared = (
            "*" in permitted or "*" in scope or bool(set(permitted).intersection(scope))
        )
        if shared and known and snap.get("os") == "linux":
            try:
                if architecture(meta["platform"].split("/")[1]) != architecture(
                    snap["architecture"]
                ):
                    state = "BLOCKED_PLATFORM"
                elif not found:
                    state = "MISSING"
                else:
                    state = (
                        "PRESENT"
                        if matches_id(meta, found)
                        else "BLOCKED_TAG_COLLISION"
                    )
            except (ProbeError, KeyError, IndexError, TypeError):
                pass
        result[row["id"]] = state
    return dict(
        id=server["id"],
        revision=server["revision"],
        observed_at=snap.get("completed_at"),
        placements=result,
    )


def compare(args):
    with readonly(args.store) as db:
        if args.refresh_local:
            server = servers.get(db, args.refresh_local)
            if not server["enabled"] or server["transport"] != "local":
                raise ServerError("有効なローカル実行サーバーを指定してください。")
        else:
            items = catalog.listing(db)
            report = []
            for (ident,) in db.execute("SELECT id FROM clab_servers ORDER BY id"):
                view = servers.view(db, ident)
                if view["server"]["transport"] == "ssh":
                    # The CLI cannot revalidate Web IAM and SSH host-key context.
                    view["environment_confirmed"] = False
                report.append(status(view, items))
            return report
    _, snap = inventory(server, lambda: None)
    with readonly(args.store) as db:
        if servers.get(db, server["id"]) != server:
            raise ServerError("診断中に実行サーバーが変更されました。")
        view = dict(
            server=server,
            environment_confirmed=snap["state"] == "CONFIRMED",
            latest=dict(result=snap),
        )
        return [status(view, catalog.listing(db))]


def cli(args):
    try:
        if args.clab_server_command == "image-status":
            print(json.dumps(compare(args), ensure_ascii=False))
            return 0
        with transaction(args.store) as db:
            servers.initialize(db)
            catalog.initialize(db)
            pin = {
                key: getattr(args, key)
                for key in (
                    "server_id",
                    "server_revision",
                    "daemon_id",
                    "reference",
                    "image_id",
                )
            }
            server = source(db, pin, args.project_id)
        prepared = prepare(server, pin, args.root)
        with transaction(args.store) as db:
            if source(db, pin, args.project_id) != server:
                raise ServerError("取得元が変更されました。")
            record = catalog.register(
                db,
                prepared,
                projects=args.project_id,
                source_note=args.source_note,
                actor="cli",
                expected_revision=0,
            )
        print(json.dumps(record, ensure_ascii=False))
        return 0
    except (ServerError, WebUIError) as exc:
        print(
            json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False),
            file=sys.stderr,
        )
    except (OSError, sqlite3.Error):
        print(
            "CLAB_IMAGE_STORAGE: 管理 DB と保存容量を確認してください。",
            file=sys.stderr,
        )
    return 2


def add_parser(commands):
    status_parser = commands.add_parser(
        "image-status",
        help="Compare registered images with saved local observations; SSH requires Web context",
    )
    status_parser.add_argument("--store", required=True)
    status_parser.add_argument(
        "--refresh-local",
        metavar="ID",
        help="Read one local Docker inventory without changing saved observations",
    )
    status_parser.set_defaults(func=cli)
    parser = commands.add_parser(
        "image-import",
        help="Save and verify one pinned local Docker TAG into the private catalog",
    )
    for key in (
        "store",
        "server-id",
        "daemon-id",
        "reference",
        "image-id",
        "source-note",
    ):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--root", default=".alred/image-artifacts")
    parser.add_argument("--project-id", action="append", required=True)
    parser.add_argument("--server-revision", type=int, required=True)
    parser.set_defaults(func=cli)
