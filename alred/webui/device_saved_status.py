"""Page-bounded saved-record metadata; payload hashes are checked on opening."""

from ..collection_catalog import CatalogError
from ..collection_publication import saved_status
from ..project_collections import ProjectCollections
from ..project import ProjectError
from ..runtime_locks import LockError
from .config import WebUIError


def listing(inventory, jobs, token, project, scope, hostnames):
    visible = inventory.read(token, project, scope)
    requested = hostnames.split(",") if hostnames else []
    known = {row["hostname"] for row in visible["rows"]}
    if not requested or len(requested) > 50 or len(set(requested)) != len(requested):
        raise WebUIError(
            "WEBUI_INPUT", "保存状態の取得対象は 1～50 台にしてください。", 422
        )
    if not set(requested) <= known:
        raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照範囲外の機器があります。", 404)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        _, registered = inventory.registered(db, project)
        try:
            service = ProjectCollections(registered.root)
            if service.state["current"] != visible["current"]:
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "台帳が更新されています。再取得してください。",
                    409,
                )
            result = saved_status(service, requested)
            jobs.store.audit(
                db, actor["user_id"], "device.saved-status.read", "success", project
            )
            return dict(
                current=visible["current"], items=result, content_verified=False
            )
        except (CatalogError, ProjectError, LockError) as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
