"""Immutable offline material for a reference Project, independent of any lab backend."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from datetime import datetime, timezone

from .portable_evidence import (
    _inspect_imported_evidence_directory,
    import_evidence_package,
    resolve_imported_digital_twin,
)
from .project import digest, encoded, fail


def invalid(message):
    fail(message, "PROJECT_MATERIAL_INVALID")


def _source(project, db, expected=None):
    meta = project.meta(db)
    if meta.get("purpose") != "reference" or (expected and meta["id"] != expected):
        invalid("登録済みの参照専用 Project を選択してください。")
    return meta["id"]


def _archive(project, fingerprint):
    if not isinstance(fingerprint, str) or not re.fullmatch(
        "[0-9a-f]{64}", fingerprint
    ):
        invalid("資料の SHA-256 を確認してください。")
    return project.path(f".alred/source-material/{fingerprint}.tar.gz")


def _verify(path, expected, check, destination=None):
    if path.is_symlink() or not path.is_file():
        invalid("資料ファイルが見つからないか通常ファイルではありません。")
    sha = hashlib.sha256()
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            invalid("資料には通常ファイルを使用してください。")
        while chunk := stream.read(1024**2):
            check()
            sha.update(chunk)
            if destination is not None:
                destination.write(chunk)
    if sha.hexdigest() != expected:
        invalid("資料の SHA-256 が一致しません。")


def _read(row, owner):
    if row is None or digest(row["document"]) != row["hash"]:
        invalid("資料世代が存在しないか、登録記録が変更されています。")
    item = json.loads(row["document"])
    if (
        item["schema_version"] != 1
        or item["project_id"] != owner
        or item["id"] != row["id"]
        or item["package_id"] != row["package_id"]
    ):
        invalid("資料の登録先と世代を照合できません。")
    return item


def history(project, *, expected=None):
    with project.locked(readonly=True) as db:
        owner = _source(project, db, expected)
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_material'"
        ).fetchone():
            return []
        return [
            _read(row, owner)
            for row in db.execute("SELECT * FROM source_material ORDER BY rowid DESC")
        ]


def resolve(project, material_id, *, expected=None, check=lambda: None):
    with project.locked(readonly=True) as db:
        owner = _source(project, db, expected)
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_material'"
        ).fetchone():
            invalid("資料が登録されていません。")
        item = _read(
            db.execute(
                "SELECT * FROM source_material WHERE id=?", (material_id,)
            ).fetchone(),
            owner,
        )
    if not item["archive_sha256"]:
        invalid("観測のみの資料はラボに使用できません。")
    path = _archive(project, item["archive_sha256"])
    _verify(path, item["archive_sha256"], check)
    return item, path


def register(
    project,
    imported,
    archive,
    fingerprint,
    *,
    actor,
    expected=None,
    check=lambda: None,
    provenance=None,
):
    """Publish only a complete, verified import. A crash before commit leaves no visible row."""
    with project.locked(readonly=True) as db:
        owner = _source(project, db, expected)
    imported = Path(imported)
    verified = _inspect_imported_evidence_directory(
        imported, expected_archive=fingerprint
    )
    _, configs, manifest = resolve_imported_digital_twin(imported)
    spec = manifest["spec"]
    if (
        not configs
        or verified["sensitive"]
        or spec["config_content"] != "sanitized"
        or spec["disclosure"]["preset"] != "protected-preserve"
    ):
        invalid("生成用の秘密値除去済み資料を指定してください。")
    if provenance and provenance["project_id"] != owner:
        invalid("作成元が変わりました。")
    from .evidence_yaml import load_manifest

    observations = load_manifest((imported / "collection-manifest.yaml").read_bytes())[
        "spec"
    ]["hosts"]
    acquisitions = {
        name: observations[name]["commands"]["running_config"]["collected_at"]
        for name in configs
    }
    target = _archive(project, fingerprint)
    project.capacity(Path(archive).stat().st_size + 65536)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    item = dict(
        schema_version=1,
        project_id=owner,
        id=verified["manifest_sha256"],
        package_id=verified["package_id"],
        archive_sha256=fingerprint,
        created_at=manifest["metadata"]["created_at"],
        received_at=datetime.now(timezone.utc).isoformat(),
        hosts=sorted(configs),
        acquisitions=acquisitions,
        provenance=provenance
        or {
            "kind": "package",
            "collection_id_sha256": digest(spec["source"]["id"]),
            "manifest_sha256": spec["source"]["manifest_sha256"],
        },
    )
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        temp = Path(scratch) / "archive"
        with temp.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            _verify(Path(archive), fingerprint, check, stream)
            stream.flush()
            os.fsync(stream.fileno())
        check()
        with project.locked() as db:
            _source(project, db, owner)
            _ensure(db)
            if provenance:
                row = _by_input(db, owner, provenance["sha256"])
                if row:
                    _verify(
                        _archive(project, row["archive_sha256"]),
                        row["archive_sha256"],
                        check,
                    )
                    return row
            previous = db.execute(
                "SELECT * FROM source_material WHERE package_id=?",
                (item["package_id"],),
            ).fetchone()
            if previous:
                saved = _read(previous, owner)
                if (
                    saved["id"] != item["id"]
                    or saved["archive_sha256"] != fingerprint
                    or saved["provenance"] != item["provenance"]
                ):
                    invalid("同じ Package ID の別資料は登録できません。")
                _verify(target, fingerprint, check)
                return saved
            if target.exists():
                _verify(target, fingerprint, check)
            else:
                os.link(temp, target)
                fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            check()
            document = encoded(item)
            db.execute(
                "INSERT INTO source_material VALUES(?,?,?,?)",
                (item["id"], item["package_id"], document, digest(document)),
            )
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)",
                (
                    datetime.now(timezone.utc).timestamp(),
                    actor,
                    "source.register",
                    item["id"],
                ),
            )
            db.commit()
    return item


def add(
    project,
    archive,
    checksum,
    *,
    actor,
    confirm_source=False,
    check=lambda: None,
    provenance=None,
):
    archive, checksum = Path(archive), Path(checksum)
    with project.locked(readonly=True) as db:
        owner = _source(project, db)
    if (
        not confirm_source
        or checksum.is_symlink()
        or not checksum.is_file()
        or checksum.stat().st_size > 4096
    ):
        invalid("登録先と checksum ファイルを確認してください。")
    parts = checksum.read_text(encoding="utf-8").split()
    if len(parts) != 2 or parts[1].lstrip("*") != archive.name:
        invalid("archive の名前と一致する checksum 1 件が必要です。")
    _archive(project, parts[0])
    with tempfile.TemporaryDirectory(dir=project.path(".alred")) as scratch:
        result = import_evidence_package(
            archive,
            output_dir=scratch,
            checksum_file=checksum,
            imported_at=datetime.now(timezone.utc),
            check=check,
        )
        return register(
            project,
            result["import_dir"],
            archive,
            parts[0],
            actor=actor,
            expected=owner,
            check=check,
            provenance=provenance,
        )


def use(destination, source, material_id, *, confirm_disclosure=False):
    if not confirm_disclosure:
        invalid("受取先に機器名・IP・設定を開示できることを確認してください。")
    state = destination.inspect()
    if state["project"].get("backend") != "containerlab" or state["pending"]:
        invalid("公開途中でないラボ専用 Project を指定してください。")
    item, archive = resolve(source, material_id)
    series = digest(item["project_id"])
    directory = destination.path("imported-evidence/sanitized/by-reference/" + series)
    with tempfile.TemporaryDirectory(dir=destination.path(".alred")) as scratch:
        checksum = Path(scratch) / "external.sha256"
        checksum.write_text(item["archive_sha256"] + "  " + archive.name + "\n")
        result = import_evidence_package(
            archive,
            output_dir=directory,
            checksum_file=checksum,
            imported_at=datetime.now(timezone.utc),
            reuse_identical=True,
        )
    origin = dict(
        source_id=item["project_id"],
        material_id=item["id"],
        archive_sha256=item["archive_sha256"],
    )
    with destination.locked() as db:
        if destination.meta(db) != state["project"]:
            invalid("受取先が変更されました。")
        db.execute(
            "CREATE TABLE IF NOT EXISTS source_receipts(series TEXT, material TEXT, document TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(series,material))"
        )
        doc = encoded(origin)
        db.execute(
            "INSERT OR IGNORE INTO source_receipts VALUES(?,?,?,?)",
            (series, item["id"], doc, digest(doc)),
        )
        if receipt(destination, db, Path(result["import_dir"]), item["id"]) != origin:
            invalid("採用資料の登録元が一致しません。")
        db.commit()
    return dict(**origin, import_dir=str(result["import_dir"]))


def receipt(project, db, source, material):
    if (
        source.parent.parent
        != project.root / "imported-evidence/sanitized/by-reference"
    ):
        return None
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_receipts'"
    ).fetchone():
        invalid("受領記録を確認できません。資料の受渡しを再実行してください。")
    row = db.execute(
        "SELECT * FROM source_receipts WHERE series=? AND material=?",
        (source.parent.name, material),
    ).fetchone()
    if not row or digest(row["document"]) != row["hash"]:
        invalid("受領記録と採用資料の世代が一致しません。")
    origin = json.loads(row["document"])
    if (
        digest(origin["source_id"]) != source.parent.name
        or origin["material_id"] != material
    ):
        invalid("受領記録の作成元を確認できません。")
    return origin


def _ensure(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS source_material(id TEXT PRIMARY KEY, package_id TEXT UNIQUE NOT NULL, document TEXT NOT NULL, hash TEXT NOT NULL)"
    )


def _by_input(db, owner, key):
    for row in db.execute("SELECT * FROM source_material"):
        item = _read(row, owner)
        if item["provenance"].get("sha256") == key:
            return item


def observe(project, preview, *, actor, check):
    with project.locked() as db:
        owner = _source(project, db, preview["project_id"])
        _ensure(db)
        identity = preview["sha256"]
        old = _by_input(db, owner, identity)
        if old:
            return old
        now = datetime.now(timezone.utc)
        item = dict(
            schema_version=1,
            project_id=owner,
            id=identity,
            package_id="observation-" + identity,
            archive_sha256=None,
            created_at=now.isoformat(),
            received_at=now.isoformat(),
            hosts=preview["hosts"],
            provenance=preview,
        )
        check()
        document = encoded(item)
        db.execute(
            "INSERT INTO source_material VALUES(?,?,?,?)",
            (identity, item["package_id"], document, digest(document)),
        )
        db.execute(
            "INSERT INTO audit VALUES(?,?,?,?)",
            (now.timestamp(), actor, "source.observe", identity),
        )
        db.commit()
    return item
