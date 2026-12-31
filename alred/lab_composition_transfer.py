"""A bounded, uncompressed archive with one allowlisted logical YAML file."""

from copy import deepcopy
import os
from pathlib import Path
import stat

from .lab_composition import (
    CONFLICT,
    INTEGRITY,
    parse,
    require,
    save,
    evidence,
    _record,
)
from .project import MAX_INPUT, digest, encoded, load_text

LIMIT = MAX_INPUT + 4096


def _envelope(document, parent):
    text = encoded(document)
    parse(text)
    return encoded(
        dict(
            schema_version=1,
            kind="LabCompositionArchive",
            parent_sha256=parent,
            files=[
                dict(
                    path="composition.yaml",
                    size=len(text.encode()),
                    sha256=digest(text),
                )
            ],
            composition=document,
        )
    )


def export(record, *, disclose, revision):
    require(
        disclose is True and record["revision"] == revision,
        "開示対象の下書きと版を確認してください。",
        CONFLICT,
    )
    doc = deepcopy(record["document"])
    doc["metadata"]["revision"] = 1
    doc["metadata"].pop("draft_id", None)
    doc["spec"]["base"]["generation_id"] = None
    archive = _envelope(doc, record["binding"]["manifest_sha256"])
    return dict(archive=archive, checksum=digest(archive))


def restore(
    project,
    lab_id,
    archive,
    checksum,
    *,
    directory,
    actor,
    acknowledged=False,
    expected_project=None,
):
    require(
        isinstance(archive, str)
        and len(archive.encode()) <= LIMIT
        and isinstance(checksum, str)
        and digest(archive) == checksum.strip(),
        "構成アーカイブの checksum が一致しません。",
        INTEGRITY,
    )
    data = load_text(archive, max_bytes=LIMIT)
    require(
        data.get("schema_version") == 1 and type(data["schema_version"]) is int,
        "未対応の構成アーカイブです。",
        "SCHEMA_UNSUPPORTED",
    )
    doc = parse(encoded(data.get("composition")))
    require(
        _envelope(doc, data.get("parent_sha256")) == archive
        and doc["metadata"]["revision"] == 1
        and "draft_id" not in doc["metadata"]
        and doc["spec"]["base"].get("generation_id") is None,
        "構成アーカイブの内容または版を確認してください。",
        INTEGRITY,
    )
    state = project.inspect()
    lab = state.get("lab")
    if lab:
        require(lab["lab_id"] == lab_id, "受取先 Lab ID が異なります。", CONFLICT)
        doc["spec"]["base"]["generation_id"] = lab["generation_id"]
    verified = evidence(project, lab_id, doc, directory, acknowledged=acknowledged)
    require(
        data["parent_sha256"] == verified["manifest_sha256"],
        "対応する親資料を先に取り込んでください。",
        CONFLICT,
    )
    if lab:
        from .lab_project_diff import read_generation
        from .lab_project_sources import verify_source
        from .virtual_lab import _editable_composition

        generation = lab["generation_id"]
        root, _ = verify_source(project, lab_id, generation)
        current = read_generation(project, lab_id, generation)
        old = _editable_composition(root / "inputs", current, generation)
        if old:
            compare_definitions(doc["spec"], old["spec"])
        reservations(doc["spec"], current)
    return save(
        project,
        lab_id,
        encoded(doc),
        actor=actor,
        directory=directory,
        acknowledged=acknowledged,
        expected_project=expected_project or state["project"]["id"],
        receiving=verified,
    )


def reservations(spec, current):
    from .lab_composition_links import port, base_id

    ids = {item["id"]: item.get("hostname") for item in spec.get("nodes", [])}
    kinds = {item.get("hostname"): item.get("kind") for item in spec.get("nodes", [])}
    occupied = {}
    for row in current["links"]:
        if base_id(row) in spec.get("removed_links", []):
            continue
        for left, right in (("src", "dst"), ("dst", "src")):
            occupied[row[left + "_node"], row[left + "_if"]] = (
                row[right + "_node"],
                row[right + "_if"],
            )
    for link in spec.get("links", []):
        pair = []
        for side in ("a", "b"):
            end = link.get(side, {})
            node = end.get("node")
            pair.append(
                (
                    ids.get(node, node),
                    port(end.get("port", ""), {}, kinds.get(ids.get(node, node))),
                )
            )
        for a, b in (pair, list(reversed(pair))):
            require(
                a not in occupied or occupied[a] == b,
                f"{a[0]} {a[1]} は受取先の別の結線で予約されています。",
                CONFLICT,
            )
            occupied[a] = b


def compare_definitions(spec, old):
    from .lab_composition_templates import ref

    local = {ref(r): r for r in old.get("templates", [])}
    for row in spec.get("templates", []):
        require(
            ref(row) not in local or local[ref(row)] == row,
            f"{ref(row)} は受取先と異なる固定版です。",
            CONFLICT,
        )
    for section in ("roles", "functions", "profiles"):
        wanted = {row["id"]: row for row in spec.get(section, [])}
        for other in old.get(section, []):
            item = wanted.get(other["id"])
            require(
                item is None or other == item,
                f"{section} の {other['id']} は同名の定義と異なります。",
                CONFLICT,
            )


def conflicts(db, project_id, lab_id, doc):
    """Never replace a differently defined local name by importing a draft."""
    prefix = "lab.composition."
    if not any(
        doc["spec"].get(section)
        for section in ("roles", "functions", "profiles", "templates")
    ):
        return
    for row in db.execute(
        "SELECT key,value FROM metadata WHERE key LIKE 'lab.composition.%'"
    ):
        value = load_text(row[1], max_bytes=LIMIT)
        if value.get("lab_id") != lab_id:
            continue
        before = _record(db, project_id, lab_id, row[0][len(prefix) :])["document"][
            "spec"
        ]
        compare_definitions(doc["spec"], before)


def write_archive(result, path):
    path = Path(path)
    checksum = Path(str(path) + ".sha256")
    require(
        not path.exists() and not checksum.exists(),
        "未使用の出力名を指定してください。",
    )
    for name, content in [
        (path, result["archive"]),
        (checksum, result["checksum"] + "\n"),
    ]:
        with os.fdopen(
            os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as fp:
            fp.write(content.encode())
    return dict(
        checksum=result["checksum"], archive=str(path), checksum_file=str(checksum)
    )


def read(path, limit):
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb"
    ) as fp:
        require(
            stat.S_ISREG(os.fstat(fp.fileno()).st_mode),
            "通常ファイルを指定してください。",
        )
        raw = fp.read(limit + 1)
        require(len(raw) <= limit, "入力サイズが上限を超えています。")
        return raw.decode("utf-8")
