"""Resolve an IP observation against the same authorized, immutable Health capture."""

import json
from pathlib import PurePosixPath

from ..collection_catalog import CatalogError, encoded, sha
from ..collection_export import sanitize_log
from ..config_history import history
from ..health.transcript import _clean_transcript
from ..project import ProjectError
from ..project_collections import ProjectCollections, parse_manifest
from .artifact_sources import path_for
from .artifact_views import resolve, verified
from .config import WebUIError
from .ipam import missing, read, stale
from .ipam_history import MAX_FILE, _snapshot_entry
from .role_policy import permits


def _record(root, host, snapshot, phase, manifest_bytes):
    """An optional jump to the exact integrated log, never just the closest date."""
    try:
        catalog = ProjectCollections(root)
        digest = sha(encoded(parse_manifest(manifest_bytes)))
        found = []
        for item in history(catalog, host, kind="log"):
            record = catalog.catalog.load(item["id"], verify_content=False)
            provenance = record.get("provenance", {})
            if (
                provenance.get("collection_id") == snapshot["collection_id"]
                and provenance.get("phase") == phase
                and provenance.get("manifest_sha256") == digest
            ):
                found.append(record["id"])
        return found[0] if len(found) == 1 else None
    except (CatalogError, ProjectError, OSError):
        return None


def _command(raw, source):
    lines = raw.decode("utf-8").splitlines()
    # Missing transcript boundaries must never expose another command.
    start = source.get("output_start_line")
    end = source.get("output_end_line")
    if (
        type(start) is not int
        or type(end) is not int
        or not 1 <= start <= end <= len(lines)
    ):
        missing()
    body = "\n".join(
        _clean_transcript(line) for line in lines[start - 1 : end]
    ).encode()
    return sanitize_log(body, source["sha256"]).decode()


def evidence(service, token, project, scope, generation, space, ip, job, host, source):
    view = read(service, token, project, scope, address=ip)
    if generation != view["generation"]:
        stale()
    g = next((r for r in view["generations"] if r["id"] == job), None)
    if not g:
        missing()
    fabrics = {
        f["fabric"]
        for f in g["facts"]
        if f["space"] == space
        and f["ip"] == ip
        and any(
            r["host"] == host and r["source"] == source
            for r in (f, *f.get("attachments", []))
        )
    }
    if len(fabrics) != 1:
        missing()
    fabric = fabrics.pop()
    q = next(
        (
            q
            for q in g["quality"]
            if q["host"] == host
            and q["fabric"] == fabric
            and q["source"] == source
            and q["status"] == "成功"
        ),
        None,
    )
    if not q or not q["sha256"]:
        missing()
    del g, view
    jobs = service.jobs
    payload, _, manifest, _, _ = resolve(jobs, token, job)
    phase = "after" if payload.get("purpose") == "after" else "before"
    group = fabric if payload.get("fabric_groups") else None
    folder = jobs.folder(job, payload)

    def load(entry):
        if not entry or not 0 < entry["size"] <= MAX_FILE:
            missing()
        with verified(jobs, token, job, path_for(folder, entry), entry) as stream:
            return stream.read(entry["size"])

    def authorize():
        with service.store.transaction() as db:
            actor, registered, allowed, state = service.context(
                db, token, project, scope
            )
            _, row = jobs.access(db, token, job)
            if (
                row["project"] != project
                or fabric not in allowed
                or not permits(db, project, allowed[fabric]["roles"], "secret_read")
                or state["current"] != payload["state"]["current"]
            ):
                stale()
            return actor["user_id"], registered.root

    actor, root = authorize()
    try:
        entry = _snapshot_entry(manifest, group, phase)
        snapshot = json.loads(load(entry))
        src = snapshot["hosts"][host]["sources"][source]
        if (
            src["sha256"] != q["sha256"]
            or src["collected_at"] != q["at"]
            or src["status"] != "success"
            or snapshot["phase"] != phase
        ):
            stale()
        files = manifest["files"]
        prefix = f"fabrics/{group}/" if group else ""
        source_path = "/" + src["file"].replace("\\", "/").lstrip("/")
        # Only read a manifest entry. Snapshot file names are never opened.
        (target,) = [
            r
            for r in files
            if r["sha256"] == q["sha256"]
            and r["path"].startswith(prefix)
            and source_path.endswith("/" + r["path"].removeprefix(prefix))
        ]
        content = _command(load(target), src)
        if len(content.encode()) > 4 * 1024**2:
            raise WebUIError(
                "IPAM_LOG_LIMIT", "コマンド出力が表示上限の 4 MiB を超えています。", 413
            )
        record = None
        if src.get("source") == "alred_collect":
            path = str(
                PurePosixPath(entry["path"]).with_name("collection-manifest.yaml")
            )
            matches = [r for r in files if r["path"] == path]
            if len(matches) == 1:
                record = _record(root, host, snapshot, phase, load(matches[0]))
        command = src.get("normalized_command") or src["command"]
    except (KeyError, OSError, ValueError, TypeError, CatalogError) as exc:
        raise WebUIError(
            "IPAM_LOG_SOURCE", "収集ログの保存状態・対応を確認できません。", 409
        ) from exc
    if authorize() != (actor, root):
        stale()
    return dict(
        command=command,
        content=content,
        record=record,
        at=q["at"],
        output_start_line=src["output_start_line"],
    )
