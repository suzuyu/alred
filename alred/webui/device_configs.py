"""IAM-scoped saved Config views; no device access and no implicit Git publish."""

from ..collection_catalog import CatalogError, sha
from ..collection_export import sanitize_log
from ..config_body import ConfigBodyError, project_config
from ..config_git import ConfigGit
from ..config_storage import read as read_policy
from ..project import ProjectError
from ..project_collections import ProjectCollections
from .config import WebUIError
from .iam import roles_for
from .role_policy import permits, permits_verbatim_export


def read_config(
    inventory,
    jobs,
    token,
    project,
    hostname,
    scope,
    mode,
    *,
    download=False,
    before=None,
    after=None,
    kind="config",
    record_id=None,
    authorization_only=False,
    comparison="git",
):
    if comparison not in {"git", "collection"}:
        raise WebUIError("WEBUI_INPUT", "比較方式が不正です。", 422)
    if kind not in {"config", "log"}:
        raise ValueError("unsupported saved artifact")
    label = "Config" if kind == "config" else "収集ログ"
    visible = inventory.read(token, project, scope)
    row = next((r for r in visible["rows"] if r["hostname"] == hostname), None)
    if row is None:
        raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "参照可能な機器がありません。", 404)
    if mode not in {"sanitized", "verbatim"}:
        raise WebUIError("WEBUI_INPUT", "Config の表示方式が不正です。", 422)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        scopes, grants = jobs.iam._graph(db, actor["user_id"])
        bindings = inventory.bindings(db, project)
        from .project_dci import ownership_candidates, within_selection
        candidates = ownership_candidates(row, project, bindings)
        relevant = [
            s
            for s in candidates
            if s in scopes and within_selection(scope, s, scopes, bindings)
        ]
        can_view = any(permits(db, project, roles_for(scopes, grants, s), "secret_read") for s in relevant)
        can_export = can_view and permits_verbatim_export(db, project, scopes, grants, relevant)
        if mode == "verbatim" and not (can_export if download else can_view):
            raise WebUIError(
                "WEBUI_IAM_FORBIDDEN", "原文の閲覧・取得権限が必要です。", 403
            )
        permissions = dict(can_view_verbatim=can_view, can_export_verbatim=can_export)
        _, project_service = inventory.registered(db, project)
        if authorization_only:
            return dict(
                root=project_service.root,
                current=visible["current"],
                permissions=permissions,
            )
        try:
            service = ProjectCollections(project_service.root)
            if service.state["current"] != visible["current"]:
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "公開台帳が変更されています。再取得してください。",
                    409,
                )
            record = (
                service.catalog.load(record_id)
                if record_id
                else service.latest(hostname, kind=kind)
            )
            if record is not None and (
                record["device_id"] != service.device(hostname)
                or record["kind"] != kind
                or record["status"] != "success"
            ):
                raise WebUIError(
                    "WEBUI_SCOPE_NOT_FOUND",
                    "対象機器の成功した成果物がありません。",
                    404,
                )
            if record is None:
                result = dict(
                    available=False,
                    hostname=hostname,
                    message=f"成功した {label} が未登録です。機器収集または CLI の collection-index sync を実行してください。",
                )
            else:
                raw = service.catalog.content(record["id"])
                content = (
                    project_config(raw, hostname=hostname, mode=mode).content
                    if kind == "config"
                    else sanitize_log(raw, record["id"])
                    if mode == "sanitized"
                    else raw
                )
                git_mode = read_policy(service.project.root)["document"]["git"]["content"]
                repository = service.catalog.path("config-git/" + git_mode)
                history, receipt, diff = [], None, None
                git_warning = None
                from ..config_history import history as saved_history, compare

                revisions = saved_history(service, hostname) if kind == "config" else []
                if kind == "config" and repository.exists():
                    try:
                        git = ConfigGit(service.catalog)
                        history = git.history(record["device_id"], mode=git_mode)
                        receipt = git.receipt(record["device_id"], mode=git_mode)
                    except CatalogError as exc:
                        git_warning = f"{exc.code}: Git の状態を確認してください。保存済み Config は参照できます。"
                if before is not None or after is not None:
                    if not before or not after:
                        raise CatalogError(
                            "CONFIG_GIT_INPUT", "比較元・比較先を指定してください。"
                        )
                    if comparison == "collection":
                        diff = compare(service, hostname, before, after, mode=mode)[
                            "diff"
                        ]
                    elif git_warning or not history:
                        raise CatalogError(
                            "CONFIG_GIT_INPUT",
                            "Git 履歴を参照できません。取得世代で比較してください。",
                        )
                    else:
                        diff = git.diff(
                            record["device_id"], before, after, mode=git_mode,
                            sanitize=mode == "sanitized" and git_mode == "verbatim"
                        ).decode("utf-8")
                result = dict(
                    available=True,
                    hostname=hostname,
                    device_id=record["device_id"],
                    record_id=record["id"],
                    mode=mode,
                    collected_at=record["collected_at"],
                    content=content.decode("utf-8"),
                    source_path=str(
                        service.catalog.object_path(record["object"]["sha256"])
                    ),
                    raw_sha256=sha(raw),
                    content_sha256=sha(content),
                    history=history,
                    revisions=revisions,
                    git_warning=git_warning,
                    git_mode=git_mode,
                    git=receipt,
                    git_current=bool(receipt and receipt["record_id"] == record["id"]),
                    diff=diff,
                )
                if kind == "log" and not download:
                    result["truncated"] = len(content) > 4 * 1024**2
                    result["content"] = content[: 4 * 1024**2].decode(
                        "utf-8", errors="ignore"
                    )
                if (
                    kind == "config"
                    and not download
                    and len(content) + len((diff or "").encode()) > 4 * 1024**2
                ):
                    raise WebUIError(
                        "WEBUI_CONFIG_DISPLAY_LIMIT",
                        f"{label} が表示上限 4 MiB を超えています。ダウンロードしてください。",
                        413,
                    )
        except (CatalogError, ConfigBodyError, ProjectError) as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        except (OSError, UnicodeError) as exc:
            raise WebUIError(
                "WEBUI_CONFIG_STORAGE", "Config 保存先の状態を確認してください。", 409
            ) from exc
        result.update(permissions)
        jobs.store.audit(
            db,
            actor["user_id"],
            f"device.{kind}.download" if download else f"device.{kind}.read",
            "success",
            project,
        )
    return result


def search_configs(inventory, jobs, token, project, scope, query):
    """Search only the same sanitized Config visible in the device directory."""
    from ..collection_publication import saved_status
    from ..config_search import VERSION, search_lines
    from ..runtime_locks import LockError
    from .reference_access import authorized

    with authorized(jobs, token) as auth:
        visible = inventory.read(token, project, scope)
        names = sorted(row["hostname"] for row in visible["rows"])
        if len(names) > 1000:
            raise WebUIError(
                "WEBUI_INPUT", "検索範囲を 1,000 台以内に絞ってください。", 413
            )
        with jobs.store.transaction() as db:
            auth.check(db)
            _, registered = inventory.registered(db, project)
        # Do not keep the Web management DB locked during Config verification.
        try:
            service = ProjectCollections(registered.root)
            if service.state["current"] != visible["current"]:
                raise WebUIError(
                    "WEBUI_CONFLICT", "台帳が変更されました。再検索してください。", 409
                )
            auth.project_state(registered, service.state)
            snapshot = saved_status(service, names)
            items = []
            remaining = 32 * 1024**2
            for host in names:
                state = snapshot[host]
                item = dict(hostname=host, status="unknown")
                items.append(item)
                if "error" in state:
                    continue
                latest = state["config"]["latest"]
                if not latest:
                    item["status"] = "missing"
                    continue
                try:
                    record = service.catalog.load(latest["id"], verify_content=False)
                    if (
                        record["device_id"] != service.device(host)
                        or record["hostname"] != host
                        or record["kind"] != "config"
                        or record["status"] != "success"
                        or record["collected_at"] != latest["collected_at"]
                    ):
                        continue
                    size = record["object"]["size"]
                    if size > 4 * 1024**2:
                        continue
                    remaining -= size
                    if remaining < 0:
                        raise WebUIError(
                            "WEBUI_INPUT",
                            "Config が合計 32 MiB を超えます。範囲を絞ってください。",
                            413,
                        )
                    raw = service.catalog.content(record["id"])
                    view = project_config(raw, hostname=host, mode="sanitized")
                    item.update(
                        search_lines(view, hostname=host, query=query),
                        record_id=latest["id"],
                        collected_at=latest["collected_at"],
                        newer_unsuccessful=state["config"]["last_attempt"] != latest,
                    )
                except (ConfigBodyError, CatalogError, OSError, UnicodeError):
                    # An unreadable record must not contribute a negative result.
                    continue
        except OSError as exc:
            raise WebUIError(
                "WEBUI_CONFIG_STORAGE", "Config 保存先を確認してください。", 409
            ) from exc
        except (CatalogError, ProjectError, LockError) as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        with jobs.store.transaction() as db:
            actor = auth.check(db)
            jobs.store.audit(
                db, actor["user_id"], "device.config.search", "success", project
            )
        return dict(current=visible["current"], version=VERSION, items=items)
