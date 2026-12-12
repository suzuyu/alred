"""Shared post-collection publication; no Web state or server dependency."""

import json

from .collection_catalog import CatalogError
from .config_body import ConfigBodyError
from .config_git import ConfigGit
from .config_storage import read as read_policy
from .project import ProjectError
from .runtime_locks import LockError


def publish(
    service,
    manifest,
    *,
    raw_root,
    source_store_id,
    target_hosts,
    policy=None,
    job_id=None,
    check=lambda: None,
):
    """Keep verified originals even when an optional Git publication fails."""
    policy = read_policy(service.project.root) if policy is None else policy
    check()
    result = service.import_manifest(
        manifest,
        raw_root=raw_root,
        source_store_id=source_store_id,
        target_hosts=target_hosts,
        job_id=job_id,
    )
    result.update(git_saved=0, warnings=[])
    for error in result.get("log_errors", []):
        result["warnings"].append(
            dict(
                code=error["code"],
                message="機器別ログの登録が未完了です。収集原本を確認して再登録してください。",
            )
        )
    if not policy["document"]["git"]["enabled"]:
        return result
    for record in result["records"]:
        if record["kind"] != "config" or record["status"] != "success":
            continue
        check()
        try:
            if read_policy(service.project.root) != policy:
                raise CatalogError(
                    "CONFIG_STORAGE_POLICY", "保存設定が変更されています。"
                )
            ConfigGit(service.catalog).publish(
                record["id"], mode=policy["document"]["git"]["content"]
            )
            result["git_saved"] += 1
        except (CatalogError, ConfigBodyError, ProjectError, LockError, OSError) as exc:
            result["warnings"].append(
                dict(
                    code=getattr(exc, "code", "CONFIG_GIT_FAILED"),
                    message=(f"{record['hostname']}: Config 原本は登録済みですが Git 保存が未完了です。{exc} 保存済み原本を確認して再登録してください。" if isinstance(exc, ConfigBodyError) else f"{record['hostname']}: Config 原本は登録済みですが Git 保存が未完了です。保存設定・保存先を確認して再登録してください。"),
                )
            )
    return result


def saved_status(service, hostnames):
    """Read metadata under one catalog lock; content is verified when opened."""
    policy = read_policy(service.project.root)["document"]["git"]
    mode = policy["content"]
    result = {}
    with service.catalog.lock.guard(), service.catalog.db() as index:
        for hostname in hostnames:
            try:
                ident = service.device(hostname)
                item = {}
                for kind in ("config", "log"):

                    def brief(success):
                        record = service.catalog._latest(
                            index, ident, kind, success, None, verify_content=False
                        )
                        return (
                            None
                            if record is None
                            else {
                                key: record[key]
                                for key in ("id", "collected_at", "status")
                            }
                        )

                    item[kind] = dict(latest=brief(True), last_attempt=brief(False))
                receipt_path = service.catalog.path(
                    "config-git/receipts-" + mode + "/" + ident + ".json"
                )
                receipt = (
                    json.loads(service.catalog.read(receipt_path, 16384))
                    if receipt_path.exists()
                    else None
                )
                if receipt is not None and (
                    not isinstance(receipt, dict)
                    or receipt.get("device_id") != ident
                    or receipt.get("scope_id") != service.catalog.scope_id
                    or receipt.get("mode") != mode
                ):
                    raise CatalogError(
                        "CONFIG_GIT_INPUT", "Git 保存記録の対象が一致しません。"
                    )
                item["git"] = (
                    "missing"
                    if not receipt
                    else "current"
                    if item["config"]["latest"]
                    and receipt.get("record_id") == item["config"]["latest"]["id"]
                    else "stale"
                )
                item["git_mode"] = mode
                item["git_enabled"] = policy["enabled"]
                result[hostname] = item
            except (CatalogError, OSError, json.JSONDecodeError) as exc:
                result[hostname] = dict(
                    error=getattr(exc, "code", "COLLECTION_INDEX_INTEGRITY")
                )
    return result
