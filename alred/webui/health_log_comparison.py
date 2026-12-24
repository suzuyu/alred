"""Authorized fixed Health before/after log comparison selection."""

from .artifact_views import resolve, verified
from .artifact_sources import path_for
from .saved_results import ScopedResults
from .config import WebUIError
from ..project_collections import ProjectCollections, parse_manifest
from ..health_log_comparison import resolve_pair


def selection(inventory, jobs, token, project, ident, scope, fabric):
    reader = ScopedResults(jobs, project, scope, sensitive=True)
    payload, _, manifest, _, _ = resolve(reader, token, ident)
    if payload.get("purpose") != "after":
        raise WebUIError(
            "HEALTH_LOG_COMPARISON", "after の結果を選択してください。", 409
        )
    prefix = "operations/"
    if payload.get("fabric_groups"):
        if fabric not in {g["id"] for g in manifest["fabric_results"]}:
            raise WebUIError(
                "HEALTH_LOG_COMPARISON", "比較する Fabric を選択してください。", 409
            )
        prefix = "fabrics/" + fabric + "/operations/"
    elif fabric:
        raise WebUIError("HEALTH_LOG_COMPARISON", "単一 Fabric の結果です。", 409)
    values = {}
    folder = reader.folder(ident, payload)
    for phase in ("before", "after"):
        entries = [
            e
            for e in manifest["files"]
            if e["path"].startswith(prefix)
            and e["path"].endswith("/health/" + phase + "/collection-manifest.yaml")
        ]
        if len(entries) != 1 or entries[0]["size"] > 16 * 1024**2:
            raise WebUIError(
                "HEALTH_LOG_COMPARISON",
                "比較元・比較先の Collection Manifest を一意に確認できません。",
                409,
            )
        entry = entries[0]
        with verified(reader, token, ident, path_for(folder, entry), entry) as stream:
            values[phase] = parse_manifest(stream.read(16 * 1024**2 + 1))
    authorized = inventory.read(token, project, scope)
    names = set(values["before"]["spec"]["hosts"]) | set(
        values["after"]["spec"]["hosts"]
    )
    if not names <= {r["hostname"] for r in authorized["rows"]}:
        raise WebUIError(
            "WEBUI_IAM_FORBIDDEN", "比較対象全体の参照権限が必要です。", 403
        )
    with jobs.store.transaction() as db:
        _, registered = inventory.registered(db, project)
        service = ProjectCollections(registered.root)
    if payload["state"]["current"] != service.state["current"]:
        raise WebUIError(
            "HEALTH_LOG_COMPARISON",
            "元の公開台帳版が現在と異なります。機器 identity の対応確認が必要です。",
            409,
        )
    items = resolve_pair(service, values["before"], values["after"])
    with jobs.store.transaction() as db:
        reader.access(db, token, ident)
    return dict(project=project, scope=scope, items=items)
