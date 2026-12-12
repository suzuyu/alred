"""Resolve exact catalog log generations belonging to a Health manifest pair."""

from .collection_catalog import CatalogError, encoded, sha
from .schema import validate_document
from .log_comparison import selection


def resolve_pair(service, before, after):
    for manifest in (before, after):
        validate_document(manifest, kind="CollectionManifest")
    if (
        before["metadata"]["phase"] != "before"
        or after["metadata"]["phase"] != "after"
        or before["metadata"]["change_id"] != after["metadata"]["change_id"]
    ):
        raise CatalogError(
            "HEALTH_LOG_COMPARISON", "同じ変更 ID の before／after が必要です。"
        )
    results = []
    for host in sorted(set(before["spec"]["hosts"]) | set(after["spec"]["hosts"])):
        identity = service.device(host)
        pair = {}
        for phase, manifest in [("before", before), ("after", after)]:
            matches = []
            digest = sha(encoded(manifest))
            with service.catalog.db() as db:
                candidates = db.execute(
                    "SELECT id FROM records WHERE device=? AND kind='log' AND status='success'",
                    (identity,),
                ).fetchall()
            for candidate in candidates:
                record = service.catalog.load(candidate[0], verify_content=False)
                origin = record.get("provenance", {})
                if (
                    origin.get("phase") == phase
                    and origin.get("collection_id")
                    == manifest["metadata"]["collection_id"]
                    and origin.get("manifest_sha256") == digest
                ):
                    matches.append(record["id"])
            pair[phase] = matches[0] if len(matches) == 1 else None
        if not all(pair.values()):
            results.append(
                dict(
                    hostname=host,
                    available=False,
                    message="この before／after の成功ログを一意に確認できません。元 Manifest から collection-index sync で登録してください。最新ログへの置換は行いません。",
                )
            )
        else:
            results.append(
                dict(
                    hostname=host,
                    available=True,
                    selection=selection(service, host, pair["after"], pair["before"]),
                )
            )
    return results
