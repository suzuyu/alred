"""Verified immutable before inputs for offline Health follow-up jobs."""

import json
from pathlib import Path
import re
import os
import secrets
import shutil

import yaml

from .reference_access import reference_request
from .config import WebUIError, private_directory
from .store import iso
from .temporary_analysis import require_data
from ..inventory_export import write_export

from .large_files import FileSource, MAX_MANIFEST

MAX_SEED = MAX_MANIFEST  # Structured metadata only; raw files are streamed.


def access_before(service, db, token, project, scope_id, ident):
    if project is None:
        return service.jobs.access(db, token, ident)
    from .saved_results import SavedResults
    return SavedResults(service.jobs, project, scope_id, sensitive=True).access(db, token, ident)


def load_before(service, token, project, scope_id, ident, current, *, include_inputs=False):
    from .offline_analysis import checked_bytes, invalid

    if not re.fullmatch(r"[a-f0-9]{32}", ident or ""):
        invalid("比較元 before を選択してください。")
    from .reference_access import job_reference
    with job_reference(service, token, lambda db: access_before(service, db, token, project, scope_id, ident)) as row:
        fixed = json.loads(row["payload"])
        if fixed.get("cli_import") and not fixed["cli_import"]["reusable_before"]:
            invalid("この CLI 結果は before 比較に使用できません。未完了収集・実行済み after・目的を確認してください。", 409)
        if (row["project"] != project or row["state"] != "succeeded"
                or fixed.get("kind") != "health-snapshot"
                or fixed.get("purpose") != "before"
                or fixed.get("scope_id") != scope_id
                or fixed["state"]["current"] != current):
            invalid("同じ Project・機器範囲・台帳版の公開済み before を選択してください。", 409)
        folder = service.jobs.folder(ident, fixed)
        if service.jobs.root.is_symlink() or folder.is_symlink():
            invalid("比較元の保存先を確認してください。", 409)
        manifest_hash = json.loads(row["result"])["artifacts_sha256"]
        manifest = json.loads(checked_bytes(folder / "artifacts.json", manifest_hash, MAX_MANIFEST))
        if fixed.get("fabric_groups"):
            from .multi_fabric import load_before as batch_before
            return batch_before(folder, fixed, manifest, manifest_hash, row)
        from .artifact_sources import manifest_paths
        seed = {}
        entries = []
        allowed = {"operations", "inputs"} if include_inputs else {"operations"}
        for item in manifest["files"]:
            path = Path(item["path"])
            if path.is_absolute() or ".." in path.parts or any((folder / p).is_symlink() for p in [path, *path.parents]):
                invalid("比較元の成果物 path が不正です。", 409)
            if path.parts and path.parts[0] in allowed:
                entries.append(item)
        with manifest_paths(folder, entries) as resolve:
            for item in entries:
                seed[Path(item["path"]).as_posix()] = FileSource(resolve(item), item["sha256"], item["size"]).verify()
        result_path = manifest["result_path"]
        if result_path not in seed or not result_path.endswith("/health/before/health-result.json"):
            invalid("比較元の正常性確認結果を確定できません。", 409)
        operation = str(Path(result_path).parents[2])
        snapshot = json.loads(checked_bytes(seed[operation + "/health/before/snapshot.json"].path, seed[operation + "/health/before/snapshot.json"].sha256, MAX_SEED))
        metadata = yaml.safe_load(checked_bytes(seed[operation + "/metadata.yaml"].path, seed[operation + "/metadata.yaml"].sha256, MAX_SEED))
        change_id = snapshot["change_id"]
        if (metadata["metadata"]["change_id"] != change_id
                or metadata["spec"]["purpose"] != "change"
                or snapshot["phase"] != "before"
                or metadata["spec"]["phases"]["before"]["status"] not in {"completed", "completed_with_warnings"}):
            invalid("比較元 before の固定条件が不正です。", 409)
        descriptor = dict(
            input_source=fixed.get("input_source", "upload"), workers=fixed.get("workers"), ssh_port=fixed.get("ssh_port"),
            id=ident, completed_at=iso(fixed.get("source_completed", row["updated"])),
            expires_at=iso(row["expires_at"]),
            hosts=[r["hostname"] for r in fixed["rows"]],
            profiles=fixed["profiles"], before_prefix=fixed["before_prefix"],
            assessment=json.loads(checked_bytes(seed[result_path].path, seed[result_path].sha256, MAX_SEED))["result"],
            change_id=change_id, operation=operation,
            artifacts_sha256=manifest_hash,
        )
        return descriptor, fixed, seed


@reference_request
def candidates(service, token, project, scope_id):
    from .temporary_analysis import require
    if project is None:
        with service.store.transaction() as db:
            actor = service.jobs.access(db, token)
            require(db, actor["user_id"])
        if scope_id:
            raise WebUIError("WEBUI_OFFLINE_INPUT", "一時解析では機器範囲を指定できません。", 422)
        current = None
    else:
        visible = service.inventory.read(token, project, scope_id)
        if not visible.get("current") or visible.get("identity_link"):
            return {"items": []}
        current = visible["current"]
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        service.store.audit(db, actor["user_id"], "offline.before.list", "success", project or "temporary")
        rows = db.execute(
            "SELECT id FROM jobs WHERE project IS ? AND state='succeeded' AND (? IS NOT NULL OR actor=?) "
            "AND json_extract(payload,'$.purpose')='before' "
            "AND json_extract(payload,'$.scope_id') IS ? ORDER BY COALESCE(json_extract(payload,'$.source_completed'),updated) DESC,id DESC LIMIT 100",
            (project, project, actor["user_id"], scope_id),
        ).fetchall()
    items, exclusions = [], {}
    for row in rows:
        try:
            item, _, _ = load_before(service, token, project, scope_id, row["id"], current)
            items.append(item)
        except WebUIError as exc:
            if exc.status not in {403, 404, 409, 410, 413}:
                raise
            if exc.status in {403, 404}:
                continue
            # Recheck authorization before reporting even the existence of an
            # excluded result. Never expose storage paths or exception details.
            try:
                with service.store.transaction() as db:
                    _, excluded = access_before(service, db, token, project, scope_id, row["id"])
                    fixed = json.loads(excluded["payload"])
            except WebUIError as access_error:
                if access_error.status in {403, 404}:
                    continue
                raise
            code = (
                "EXPIRED" if exc.status == 410 else
                "INVENTORY_CHANGED" if fixed.get("state", {}).get("current") != current else
                "UNAVAILABLE"
            )
            exclusions[code] = exclusions.get(code, 0) + 1
    messages = {
        "INVENTORY_CHANGED": "台帳更新前の before のため利用できません。現在の台帳で before を新規収集してください。",
        "EXPIRED": "保存期限が切れた before のため利用できません。before を新規収集してください。",
        "UNAVAILABLE": "before の保存データを検証できません。収集結果と保存状態を確認するか、before を新規収集してください。",
    }
    return {"items": items, **({"exclusions": [
        dict(code=code, count=count, message=messages[code])
        for code, count in sorted(exclusions.items())
    ]} if exclusions else {})}


def clone_before(folder, payload, destination, *, reuse=False):
    """Rebase only the copy's metadata; publish an entire verified copy atomically."""
    from .offline_analysis import checked_bytes, invalid, sha
    before = payload["before_ref"]
    root = folder / destination
    exists = root.exists()
    if exists and not reuse:
        invalid("比較用の実行領域が既に存在します。新しい実行で再確認してください。", 409)
    staging = folder / (".before-copy-" + secrets.token_hex(16))
    private_directory(root if exists else staging)
    try:
        for name, digest in payload["seed_hashes"].items():
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or path.parts[0] != "operations":
                invalid("固定 before の保存先が不正です。", 409)
            source = folder / "inputs/before-seed" / path
            ref = FileSource(source, digest, source.stat().st_size)
            relative = Path(*path.parts[1:])
            final = root / relative
            if name == before["operation"] + "/metadata.yaml":
                metadata = yaml.safe_load(checked_bytes(source, digest, MAX_SEED))
                metadata["spec"]["output_root"] = str(final.parent.resolve())
                raw = yaml.safe_dump(metadata, sort_keys=False).encode()
            elif payload.get("cli_before") and name == before["operation"] + "/health/execution-context.yaml":
                context = yaml.safe_load(checked_bytes(source, digest, MAX_SEED))
                # Rebase the execution copy only. The imported original stays immutable.
                for key in ("inventory", "policy", "sites", "mappings", "description_rules"):
                    if context["spec"].get(key):
                        context["spec"][key]["path"] = str(folder / "inputs" / ("cli-" + key + ".yaml"))
                connection = context["spec"]["collection"]
                for key in ("ssh_known_hosts", "runtime_config"):
                    connection.pop(key, None)
                connection["allow_hostname_mismatch"] = False
                connection["skip_connect_check"] = False
                context["spec"]["authentication"] = dict(username=None, credentials_file=None, ask_pass=False,
                    ask_become_pass=False, password_was_cli=False, enable_secret_was_cli=False)
                raw = yaml.safe_dump(context, sort_keys=False).encode()
            elif payload.get("cli_before") and name == before["operation"] + "/health/resolved-roles.yaml":
                roles = yaml.safe_load(checked_bytes(source, digest, MAX_SEED))
                roles["spec"]["source"]["path"] = str(folder / "inputs/cli-roles.yaml")
                raw = yaml.safe_dump(roles, sort_keys=False).encode()
            elif payload.get("cli_before") and name.endswith("/current.json"):
                pointer = json.loads(checked_bytes(source, digest, MAX_SEED))
                original = payload["cli_before"]["operation"]
                replacement = str(root / Path(before["operation"]).relative_to("operations"))
                for key in ("artifact_dir", "snapshot_path"):
                    if isinstance(pointer.get(key), str) and pointer[key].startswith(original + "/"):
                        pointer[key] = replacement + pointer[key][len(original):]
                raw = (json.dumps(pointer, ensure_ascii=False) + "\n").encode()
            else:
                raw = None
            if exists:
                if any((root / p).is_symlink() for p in [relative, *relative.parents]):
                    invalid("比較用 CLI 領域の保存先が不正です。", 409)
                if raw is not None:
                    checked_bytes(final, sha(raw), MAX_SEED)
                else:
                    FileSource(final, digest, ref.size).verify()
            else:
                target = staging / relative
                target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if raw is not None:
                    write_export(target, raw)
                else:
                    ref.copy(target)
        if not exists:
            for directory in [p for p in staging.rglob("*") if p.is_dir()] + [staging]:
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            staging.rename(root)
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
