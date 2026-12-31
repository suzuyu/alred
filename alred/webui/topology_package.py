"""Verified import selection and fixed file copies for offline topology jobs."""

import json
import os
import re
from pathlib import Path

import yaml

from .artifact_views import resolve, verified
from .collection_exports import failure
from .config import private_directory
from .large_files import FileSource, opened, digest_file
from ..collection_catalog import encoded, sha, timestamp
from ..portable_evidence import (
    resolve_imported_collection_source,
    resolve_imported_evidence_links,
    resolve_imported_dci_boundaries,
)


def package_hashes(root):
    """Use the same ownership, file type and permission checks on every lookup."""
    if root.resolve() != root or not root.is_dir():
        failure("取込資料の保存先を確認してください。", 409)
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        with opened(path) as stream:
            files[path.relative_to(root).as_posix()] = dict(
                size=os.fstat(stream.fileno()).st_size, sha256=digest_file(stream)
            )
    return files


def authorized_import(jobs, token, project, ident, acknowledged, *, lab=False):
    payload, _, _, entry, path = resolve(jobs, token, ident)
    if payload.get("kind") != "evidence-import" or payload.get("project") != project:
        failure("同じ Project の成功済み Evidence import を選択してください。", 404)
    if entry["size"] > 1024**2:
        failure("受領結果が上限を超えています。", 413)
    with verified(jobs, token, ident, path, entry) as stream:
        info = json.loads(stream.read(1024**2 + 1))
    package_id = info["package_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.+-]*", package_id):
        failure("Package ID を確認してください。")
    if payload["sensitive"] and not acknowledged:
        failure("機密 Config を含む Package の使用を確認してください。", 422)
    from .restored_paths import resolve as restored_path
    root = restored_path(payload, payload["import_root"]) / package_id
    verification = {}
    if lab:
        result = info["verification"]
        digest = result.get("archive_sha256")
        checked = result.get("external_checksum_verified") is True
        if (not re.fullmatch(r"[a-f0-9]{64}", digest or "")
                or digest != payload.get("archive_sha256")
                or payload.get("checksum") not in (None, digest)
                or checked != bool(payload.get("checksum"))
                or (payload.get("lab") and not checked)):
            failure("取込結果と archive の照合記録が一致しません。", 409)
        verification = dict(archive_sha256=digest, external_checksum_verified=checked)
    return root, payload["sensitive"], verification


def select(jobs, token, project, ident, acknowledged, *, lab=False, resolved=None):
    root, sensitive, verification = authorized_import(jobs, token, project, ident, acknowledged, lab=lab)
    if lab:
        from ..portable_evidence import _inspect_imported_evidence_directory
        initial = package_hashes(root)
        _inspect_imported_evidence_directory(root, expected_archive=verification["archive_sha256"])
    package_id = root.name
    source, identities = resolve_imported_collection_source(
        root, acknowledge_sensitive_config=acknowledged
    )
    collection = yaml.safe_load(source.collection_manifest.read_text())
    links = resolve_imported_evidence_links(
        root, acknowledge_sensitive_config=acknowledged
    )
    if resolved is not None:
        resolved.update(configs=links[1], manifest=links[7])
    boundary = resolve_imported_dci_boundaries(root, acknowledge_sensitive_config=acknowledged)
    final = package_hashes(root)
    if lab and initial != final:
        failure("照合中に資料が変更されました。", 409)
    files = [dict(path=path, **info) for path, info in final.items()]
    return dict(
        **verification,
        **({"dci_boundaries": boundary[0]} if boundary is not None else {}),
        root=str(root),
        package_id=package_id,
        import_job=ident,
        sensitive=sensitive,
        files=files,
        size=sum(f["size"] for f in files),
        collection=collection,
        hostnames=sorted(identities),
        definitions={
            "mappings": links[3].read_text(),
            "description-rules": links[4].read_text(),
            "roles": (root / "policy/roles.resolved.yaml").read_text(),
            "sites": (root / "policy/sites.resolved.yaml").read_text(),
        },
    )


def plan(service, rows, package, supplement=False):
    if not rows or (not supplement and {r["hostname"] for r in rows} - set(package["hostnames"])):
        failure(
            "選択機器が Package にありません。Package 内の機器を選択してください。",
            422,
        )
    entries, paths = [], {}
    selected = {r["hostname"] for r in rows}
    for host, value in sorted(package["collection"]["spec"]["hosts"].items()):
        if host not in selected:
            continue
        for command, source in sorted(value.get("commands", {}).items()):
            if source.get("status") != "success":
                continue
            record = sha(
                encoded(dict(hostname=host, command=command, sha256=source["sha256"]))
            )
            entries.append(
                dict(
                    device_id=service.device(host),
                    kind=command,
                    record_id=record,
                    collected_at=source.get("collected_at"),
                )
            )
            paths[record] = str(Path(package["root"]) / source["file"])
    supplemental_plan=None
    if supplement:
        from ..topology_package_supplement import prepare
        supplemental_plan=prepare(service,package['collection'],rows)
        for entry in supplemental_plan['snapshot']['entries']:
            host=next(r['hostname'] for r in rows if service.device(r['hostname'])==entry['device_id'])
            commands=package['collection']['spec']['hosts'].get(host,{}).get('commands',{})
            present={cid for cid,c in commands.items() if c.get('status')=='success'}
            covered='running_config' in present if entry['kind']=='config' else bool(present-{'running_config'})
            if entry['record_id'] or not covered:
                entries.append(entry)
                if entry['record_id']:
                    record=service.catalog.load(entry['record_id'])
                    paths[entry['record_id']]=str(service.catalog.object_path(record['object']['sha256']))
    snapshot = dict(
        schema_version=1,
        kind="ImportedEvidenceInput",
        at_or_before=supplemental_plan["snapshot"]["at_or_before"] if supplemental_plan else timestamp(package["collection"]["metadata"]["completed_at"]),
        entries=entries,
    )
    snapshot["id"] = sha(encoded(snapshot))
    from ..dci_portable import build
    boundary = package.get("dci_boundaries")
    return dict(
        **({"dci_boundaries": build(boundary["domains"],selected,boundary["inventory_revision"])} if boundary is not None else {}),
        **({"supplement":supplemental_plan} if supplemental_plan else {}),
        snapshot=snapshot,
        rows=rows,
        excluded=[],
        package=package,
        origins=[
            dict(device_id=e["device_id"], kind=e["kind"], origin=("supplement" if e["record_id"] else "missing") if e["kind"] in {"config","log"} else "package")
            for e in entries
        ],
        display_names={service.device(r["hostname"]): r["hostname"] for r in rows},
        source_paths=paths,
    )


def copy(folder, package, check=lambda: None):
    target = folder / "evidence" / package["package_id"]
    private_directory(target)
    for entry in package["files"]:
        check()
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts:
            failure("Package の固定 path が不正です。")
        destination = target / relative
        private_directory(destination.parent)
        FileSource(
            Path(package["root"]) / relative, entry["sha256"], entry["size"]
        ).copy(destination, check)
    source, identities = resolve_imported_collection_source(
        target, acknowledge_sensitive_config=package["sensitive"]
    )
    if (
        set(identities) != set(package["hostnames"])
        or yaml.safe_load(source.collection_manifest.read_text())
        != package["collection"]
    ):
        failure("複製した Package と確認時の対象・収集内容が一致しません。")
    links = resolve_imported_evidence_links(
        target, acknowledge_sensitive_config=package["sensitive"]
    )
    if {
        "mappings": links[3].read_text(),
        "description-rules": links[4].read_text(),
        "roles": (target / "policy/roles.resolved.yaml").read_text(),
        "sites": (target / "policy/sites.resolved.yaml").read_text(),
    } != package["definitions"]:
        failure("複製した Package の分類規則が変更されています。")
    boundary = resolve_imported_dci_boundaries(target, acknowledge_sensitive_config=package["sensitive"])
    if (boundary[0] if boundary else None) != package.get("dci_boundaries"):
        failure("複製した Package の DCI 境界と確認時の内容が一致しません。")
    check()
    return target
