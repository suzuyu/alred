"""Publish authorized device collection Configs to the Project common catalog."""

from pathlib import Path

from ..collection_catalog import CatalogError
from ..project import ProjectError
from ..runtime_locks import LockError
from ..project_collections import ProjectCollections, parse_manifest
from .offline_analysis import opened


def register_result(folder, payload, check):
    if payload.get("input_source") != "device":
        return None
    status = dict(registered=0, warnings=[])
    try:
        service = ProjectCollections(payload["project_root"])
        if service.state["current"] != payload["state"]["current"]:
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "公開台帳が変更されています。"
            )
        phase = payload["purpose"] if payload.get("purpose") in {"after", "rollback"} else "before"
        sources = sorted(
            (Path(folder) / "operations").glob(
                "live/*/*/*/*/health/" + phase + "/collection-manifest.yaml"
            )
        )
        if payload.get('shared_operation'):
            from .shared_operations import workspace
            sources = [workspace(payload).operation_root / 'health' / phase / 'collection-manifest.yaml']
        if payload.get("managed_operation"):
            sources = [Path(payload["managed_operation"]) / "health" / phase / "collection-manifest.yaml"]
        if len(sources) != 1:
            raise CatalogError(
                "COLLECTION_INDEX_INVALID",
                "Collection Manifest を一意に解決できません。",
            )
        check()
        with opened(sources[0]) as stream:
            manifest = parse_manifest(stream.read(16 * 1024**2 + 1))
        from ..collection_publication import publish

        result = publish(
            service,
            manifest,
            raw_root=payload["project_root"] if payload.get("shared_operation") or payload.get("managed_operation") else folder,
            source_store_id="web-" + service.catalog.scope_id,
            target_hosts=[row["hostname"] for row in payload["rows"]],
            policy=payload.get("config_storage_policy"),
            check=check,
            job_id=Path(folder).parent.parent.name
            if Path(folder).parent.name == "fabrics"
            else Path(folder).name,
        )
        status["registered"] = sum(r["kind"] == "config" for r in result["records"])
        status["logs_registered"] = sum(r["kind"] == "log" for r in result["records"])
        status["warnings"] = result["warnings"]
        status["missing_config"] = result["missing_config"]
        status["git_saved"] = result["git_saved"]

    except (CatalogError, ProjectError, LockError, OSError) as exc:
        status["warnings"].append(
            dict(
                code=getattr(exc, "code", "COLLECTION_INDEX_STORAGE"),
                message="共通 Config 管理への登録が未完了です。収集原本は保持されています。台帳・保存先を確認して再登録してください。",
            )
        )
    return status


def saved_configs(project_service, rows, diagnostics):
    """Read only identities already authorized by the observation API."""
    configs, provenance = {}, {}
    try:
        service = ProjectCollections(project_service.root)
    except (CatalogError, ProjectError, LockError, OSError) as exc:
        for row in rows:
            diagnostics[row["hostname"]] = [
                dict(
                    code=getattr(exc, "code", "COLLECTION_INDEX_STORAGE"),
                    cause="共通 Config 管理の台帳・保存先を確認できません。",
                    action="Project の公開台帳と collections の整合性を確認してください。",
                )
            ]
        return configs, provenance
    remaining = 128 * 1024**2
    for row in rows:
        host = row["hostname"]
        try:
            current = service.rows.get(host)
            if not current or any(
                current.get(key) != row.get(key)
                for key in ("ip", "device_type", "fabric_ids")
            ):
                raise CatalogError(
                    "CONFIG_IDENTITY_MISMATCH",
                    "公開台帳が変更されています。候補を再取得してください。",
                )
            record = service.latest(host)
            if record is None:
                raise CatalogError(
                    "CONFIG_NOT_FOUND",
                    "共通 Config 管理に成功した Config がありません。Web で収集するか、CLI の collection-index sync で登録してください。",
                )
            if record["object"]["size"] > min(16 * 1024**2, remaining):
                raise CatalogError(
                    "CONFIG_READ_LIMIT",
                    "参照容量を超えています。対象 Fabric を絞ってください。",
                )
            remaining -= record["object"]["size"]
            content = service.catalog.content(record["id"])
            configs[host] = content.decode("utf-8")
            provenance[host] = dict(
                record_id=record["id"],
                device_id=record["device_id"],
                job_id=record.get("provenance", {}).get("job_id", "CLI / import"),
                sha256=record["object"]["sha256"],
                collected_at=record["collected_at"],
                path=str(service.catalog.object_path(record["object"]["sha256"])),
                artifact_id=record["id"],
                source_path=record.get("provenance", {}).get("source_file"),
            )
            diagnostics.pop(host, None)
        except (CatalogError, ProjectError, OSError, UnicodeError) as exc:
            configs.pop(host, None)
            diagnostics[host] = [
                dict(
                    code=getattr(exc, "code", "CONFIG_READ_OR_VERIFY_FAILED"),
                    cause=str(exc)
                    if isinstance(exc, CatalogError)
                    else "保存済み Config の読み取り・検証に失敗しました。",
                    action="公開台帳と対象機器の保存原本を確認してください。破損時は再収集し、新しい成果物を登録してください。",
                )
            ]
    return configs, provenance


def storage_policy(project_dir):
    from ..config_storage import read
    from .config import WebUIError

    try:
        return read(project_dir)
    except (CatalogError, ProjectError, OSError) as exc:
        raise WebUIError(
            "CONFIG_STORAGE_POLICY",
            "Config 保存設定の形式・path・権限を確認してください。",
            409,
        ) from exc
