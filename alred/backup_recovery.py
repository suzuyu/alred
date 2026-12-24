"""Shared offline/HTTP recovery pipeline. Activation is always a separate operation."""

from pathlib import Path
import tempfile

from .backup_archive import inspect_archive
from .backup_crypto import decrypt
from .backup_snapshot import fail
from . import backup_restore_management as management


def _metadata(manifest):
    from .backup_web_targets import TRANSIENT

    for entry in manifest["files"]:
        parts = Path(entry["path"]).parts
        if len(parts) > 1 and parts[0] == "web" and parts[1] in TRANSIENT:
            fail("復元できない一時管理データが含まれています。")
    meta = manifest.get("metadata")
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("project_mapping"), dict)
        or not isinstance(meta.get("collections"), list)
    ):
        fail("管理 backup の Project 対応・collection 選択 metadata がありません。")
    return meta


def describe(target, manifest, check):
    """Management-only review of the temporary, verified copy. No session changes."""
    from .backup_collections import PROFILES

    meta = _metadata(manifest)
    profile = meta.get("profile")
    if (
        not isinstance(profile, str)
        or profile not in PROFILES
        or any(
            type(meta.get(key)) is not bool
            for key in ("include_operations", "include_images", "include_config_git")
        )
        or meta.get("config_history") not in ("latest", "all")
    ):
        fail("backup の選択範囲を確認できません。")
    info = management._prepare(
        target, manifest, meta["project_mapping"], check=check, inspect_only=True
    )
    return dict(
        **info,
        profile=profile,
        operations=profile == "full" or meta["include_operations"],
        images=meta["include_images"],
        config_git=meta["include_config_git"],
        config_history=meta["config_history"],
        files=len(manifest["files"]),
        logical_bytes=sum(e["size"] for e in manifest["files"]),
        snapshot_at=manifest["snapshot_at"],
        version=meta.get("product_version"),
    )


def prepare(target, manifest, check):
    from . import (
        backup_catalog_restore,
        backup_operation_aliases,
        backup_restore_settings,
        backup_restore_artifacts,
        backup_restore_job_references,
        backup_restore_finalize,
    )

    meta = _metadata(manifest)
    for selected in meta["collections"]:
        backup_catalog_restore.prepare(target, manifest, selected, check=check)
    report = management.prepare(target, manifest, meta["project_mapping"], check=check)
    aliases = backup_operation_aliases.restore(target, manifest, check=check)
    settings = backup_restore_settings.prepare(target, manifest, report, check=check)
    artifacts = backup_restore_artifacts.prepare(target, manifest, report, check=check)
    references = backup_restore_job_references.prepare(
        target, manifest, report, artifacts, check=check
    )
    final = backup_restore_finalize.seal(target, manifest, check=check)
    return dict(
        report,
        folder=str(target),
        operation_aliases=aliases,
        settings=settings,
        artifacts=dict(
            summary=artifacts["summary"], report=str(target / "restore-artifacts.json")
        ),
        job_references=references,
        final_review=final,
        ready_for_activation=True,
        pending_gates=[],
    )


def inspect_backup(
    archive,
    passphrase,
    *,
    maximum_bytes,
    output_directory=None,
    review_management=False,
    scratch=None,
    check=lambda: None,
):
    restoring = output_directory is not None
    parent = Path(
        output_directory if restoring else scratch or tempfile.gettempdir()
    ).absolute()
    if not parent.is_dir() or parent.resolve() != parent:
        fail("既存の実出力 directory を指定してください。")
    with tempfile.TemporaryDirectory(
        prefix=".alred-backup-verify-", dir=scratch or parent
    ) as temp:
        plaintext = Path(temp) / "backup.tar.gz"
        decrypt(
            archive, plaintext, passphrase, maximum_bytes=maximum_bytes, check=check
        )
        target = parent / "restored" if restoring else Path(temp) / "snapshot"
        manifest = inspect_archive(
            plaintext,
            target,
            maximum_bytes=maximum_bytes,
            check=check,
            prepare_web_restore=restoring,
        )["manifest"]
        if restoring:
            return prepare(target, manifest, check)
        if review_management:
            return describe(target, manifest, check)
        return dict(
            verified_files=True,
            activated=False,
            files=len(manifest["files"]),
            snapshot_at=manifest["snapshot_at"],
        )
