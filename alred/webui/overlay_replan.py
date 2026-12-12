"""Read an immutable, authorized preparation baseline for a new before plan."""

import json

from ..overlay_preparation_baseline import validate, MAX_BYTES
from ..operation import OperationStateError
from .reference_access import reference_request
from .config import WebUIError
from .large_files import MAX_MANIFEST
from .offline_analysis import checked_bytes
from .artifact_sources import path_for
from .temporary_analysis import require_data


def load(service, token, project, scope, ident):
    visible = service.inventory.read(token, project, scope)
    from .reference_access import job_reference
    with job_reference(service, token, lambda db: service.jobs.access(db, token, ident)) as row:
        payload = json.loads(row["payload"])
        if row["project"] != project or payload.get("scope_id") != scope:
            raise WebUIError(
                "WEBUI_OVERLAY_PREPARATION",
                "同じ Project・Fabric の準備計画を選択してください。",
                404,
            )
        if (
            row["state"] != "succeeded"
            or payload.get("kind") != "overlay-plan"
            or not payload.get("preparation_input")
        ):
            raise WebUIError(
                "WEBUI_OVERLAY_PREPARATION",
                "完了した準備用計画を選択してください。",
                409,
            )
        folder = service.jobs.folder(ident, payload)
        digest = json.loads(row["result"])["artifacts_sha256"]
        manifest = json.loads(
            checked_bytes(folder / "artifacts.json", digest, MAX_MANIFEST)
        )
        matches = [
            f
            for f in manifest["files"]
            if f["path"].endswith("/plan/preparation-baseline.json")
        ]
        if len(matches) != 1:
            raise WebUIError(
                "WEBUI_OVERLAY_PREPARATION",
                "比較基準がない旧形式の準備計画です。準備計画を作成し直してください。",
                409,
            )
        entry = matches[0]
        baseline = json.loads(
            checked_bytes(path_for(folder, entry), entry["sha256"], MAX_BYTES)
        )
        try:
            validate(baseline)
        except OperationStateError as exc:
            raise WebUIError("WEBUI_OVERLAY_PREPARATION", str(exc), 409) from exc
        if not set(baseline["devices"]) <= {r["hostname"] for r in visible["rows"]}:
            raise WebUIError(
                "WEBUI_OVERLAY_PREPARATION",
                "準備計画の対象が現在の公開台帳・許可範囲に含まれません。",
                409,
            )
        return baseline, (payload.get("allocation") or {}).get("id")


def reply(service, token, project, scope, ident):
    baseline, allocation = load(service, token, project, scope, ident)
    return dict(
        id=ident,
        change_set=baseline["desired"],
        targets=sorted(baseline["devices"]),
        created_at=baseline["created_at"],
        allocation_id=allocation,
    )


@reference_request
def candidates(service, token, project, scope):
    service.inventory.read(token, project, scope)
    with service.store.transaction() as db:
        service.jobs.access(db, token)
        rows = db.execute(
            "SELECT id FROM jobs WHERE project=? AND state='succeeded' AND json_extract(payload,'$.kind')='overlay-plan' AND json_extract(payload,'$.scope_id')=? AND json_type(payload,'$.preparation_input')='object' ORDER BY updated DESC LIMIT 100",
            (project, scope),
        ).fetchall()
    items = []
    for row in rows:
        try:
            value = reply(service, token, project, scope, row["id"])
            items.append(
                dict(
                    id=value["id"],
                    created_at=value["created_at"],
                    change_id=value["change_set"]["metadata"]["change_id"],
                )
            )
        except WebUIError as exc:
            if exc.status not in {403, 404, 409, 410, 413}:
                raise
    return dict(items=items)
