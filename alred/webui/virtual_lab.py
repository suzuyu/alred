"""Authenticated offline Lab navigation and cross-Project copies."""

import json
from contextlib import closing
import secrets
import shlex
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ..collection_catalog import encoded, sha
from ..project import ProjectError, digest, encoded as canonical
from ..virtual_lab import detail, history, selected
from .audit_usage import require_capacity
from .config import WebUIError, private_directory
from .iam import roles_for
from .lab_projects import fail
from .role_policy import permits


class CopyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    confirm_disclosure: bool
    backend: Literal["containerlab"] = "containerlab"


class SourceUse(CopyBody):
    source_project: str = Field(pattern=r"^[a-f0-9]{32}$")
    material_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    destination_mode: Literal["new", "update"]
    expected_base: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class ReferenceProject(BaseModel):
    id: str
    name: str
    can_import: bool
    can_export: bool


class ReferenceList(BaseModel):
    items: list[dict[str, JsonValue]]
    cli: str


class CloneBody(CopyBody):
    target_hosts: list[str] | None = None
    source_project: str = Field(min_length=1, max_length=128)
    source_revision: int = Field(ge=1)
    source_plan: str = Field(pattern=r"^[a-f0-9]{32}$")
    generation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    lab_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    management_subnet: str = Field(pattern=r"^[0-9.]{7,15}/[0-9]{1,2}$")


class ImportBody(CopyBody):
    confirm_sources: bool = False
    destination_mode: Literal["new", "update"] | None = None
    source_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class LabEntry(BaseModel):
    policy: dict[str, JsonValue] | None = None
    backend: Literal["containerlab"]
    id: str
    name: str
    revision: int
    can_import: bool
    can_export: bool
    initialized: bool
    published: bool
    pending: bool
    current: str | None
    generation: str | None
    origin: str | None
    lab_id: str | None = None
    ancestry: list[dict[str, str]] = Field(default_factory=list)
    published_hosts: list[str] = Field(default_factory=list)
    material_check: dict[str, JsonValue] | None = None
    source_project: str | None = None
    source_name: str | None = None
    material_sha256: str | None = None
    cloned_generation: str | None = None
    binding: str
    checked_at: str | None
    update_reason: str
    inspection: dict[str, JsonValue] | None


class UpdateInputs(BaseModel):
    endpoint_inputs: dict[str, str] = {}
    composition: dict[str, JsonValue] | None = None
    design: dict[str, JsonValue] | None = None
    base: str | None
    import_job: str | None = None
    material_sha256: str
    render_revision: int | None
    published_generation: str | None
    management_policy: dict[str, JsonValue] | None
    current_render_revision: int
    lab_id: str
    generation: str
    lab_parameters: str
    subnet: str
    profile: dict[str, JsonValue]
    fabrics: str
    endpoints: dict[str, int]
    hosts: dict[str, JsonValue]
    update_reason: str


class LabList(BaseModel):
    items: list[LabEntry]
    incomplete: bool = False


class Activity(BaseModel):
    id: str
    kind: str
    state: str
    created: str
    mode: str
    package_id: str | None = None
    acquired: str | None = None
    count: int = 0
    checksum: str | None = None
    classification: str | None = None
    issue: str = ""
    source_project: str | None = None
    source_job: str | None = None
    plan_id: str | None = None


class Activities(BaseModel):
    items: list[Activity]
    next_before: str | None


class ReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,128}$")


def receipt_job(service, token, project, body):
    """A lost response must never cause an automatic resubmission."""
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        match = db.execute(
            "SELECT id FROM jobs WHERE project=? AND actor=? AND request_key=?",
            (project, actor["user_id"], body.request_key),
        ).fetchone()
        if not match:
            fail("受付結果を確認できません。実行履歴を再確認してください。", 404)
        _, row = service.jobs.access(db, token, match["id"])
        item = service.jobs.public(row)
        if item["kind"] not in (
            "lab-project-plan",
            "evidence-import",
            "evidence-create",
        ):
            fail("この操作の受付結果ではありません。", 409)
        service.store.audit(db, actor["user_id"], "lab.receipt", "success", row["id"])
        return item


def package_metadata(jobs, token, activity):
    from .artifact_views import resolve, verified
    from .topology_package import select

    payload, _, _, entry, path = resolve(jobs, token, activity.id)
    if entry["size"] > 8 * 1024**2:
        fail("資料の書誌情報が上限を超えています。")
    with verified(jobs, token, activity.id, path, entry) as stream:
        result = json.loads(stream.read(entry["size"] + 1))
    activity.package_id = result["package_id"]
    if activity.kind == "evidence-create":
        selection = result.get("selection") or {}
        entries = selection.get("entries") or []
        activity.classification = result.get("config_content")
        if not entries or "source_job" not in selection:
            activity.issue = "旧資料。採用元を確認できないため再作成してください。"
        activity.mode = "指定収集" if selection.get("source_job") else "機器別最新"
        if selection.get("source_jobs"):
            activity.mode = "収集結果の組合せ"
        if any(entry.get("origin") == "supplement" for entry in entries):
            activity.mode += "・補完あり"
        activity.checksum = "作成時に記録"
        profile = result.get("profile")
    else:
        activity.classification = "verbatim" if payload["sensitive"] else "sanitized"
        profile = result["verification"]["profile"]
        activity.checksum = (
            "照合済み"
            if result["verification"].get("external_checksum_verified") is True
            else "外部未照合"
        )
        entries = []
        if not payload["sensitive"] and profile == "digital-twin":
            package = select(
                jobs, token, payload["project"], activity.id, False, lab=True
            )
            entries = [
                dict(hostname=host, collected_at=command.get("collected_at"))
                for host, item in package["collection"]["spec"]["hosts"].items()
                for command in item.get("commands", {}).values()
            ]
    if profile != "digital-twin" or activity.classification != "sanitized":
        activity.issue = (
            "ラボ作成には秘密値除去済みの digital-twin を選択してください。"
        )
        return set()
    hosts = {item["hostname"] for item in entries}
    activity.count = len(hosts)
    activity.acquired = max(
        (item["collected_at"] for item in entries if item.get("collected_at")),
        default=None,
    )
    return hosts


def activities(service, token, project, kind, query, before):
    from ..portable_evidence import EvidencePackageError
    from .store import iso
    from .jobs import restored_data_available

    jobs = service.jobs
    items = []
    kinds = [kind] if kind else ["lab-project-plan", "evidence-import"]
    with service.store.read_snapshot() as db:
        actor = jobs.access(db, token, readonly=True)
        cursor = 2**63 - 1
        if before:
            _, boundary = jobs.access(db, token, before, readonly=True)
            if (
                boundary["project"] != project
                or json.loads(boundary["payload"])["kind"] not in kinds
            ):
                fail("履歴の範囲が変わりました。一覧を再取得してください。")
            cursor = db.execute(
                "SELECT rowid FROM jobs WHERE id=?", (before,)
            ).fetchone()[0]
        rows = db.execute(
            """SELECT * FROM jobs
            WHERE project=? AND rowid<? AND (actor=? OR ?) AND json_extract(payload,'$.kind') IN (?,?)
            ORDER BY rowid DESC""",
            (
                project,
                cursor,
                actor["user_id"],
                bool(actor["system_admin"]),
                kinds[0],
                kinds[-1],
            ),
        )
        page = []
        # An unfinished SELECT can retain a shared lock even after connection
        # close, blocking the following verification and audit transactions.
        with closing(rows):
            for row in rows:
                if jobs.readable(db, actor["user_id"], json.loads(row["payload"])):
                    page.append(row)
                    if len(page) == 21:
                        break
    next_page = page[19]["id"] if len(page) > 20 else None
    for row in page[:20]:
        payload = json.loads(row["payload"])
        result = json.loads(row["result"] or "{}")
        mode = (
            "複製"
            if "clone" in payload
            else "生成"
            if payload["kind"] == "lab-project-plan"
            else ("直接受渡し" if payload.get("web_origin") else "外部取込")
        )
        activity = Activity(
            id=row["id"],
            kind=payload["kind"],
            created=iso(row["created"]),
            state=row["state"],
            mode=mode,
            plan_id=(result.get("lab_plan") or {}).get("plan_id"),
        )
        hosts = set()
        if result.get("purge") or not restored_data_available(payload):
            activity.issue = "期限切れ・削除済みまたは復元対象外"
        elif row["state"] != "succeeded":
            activity.issue = "未完了。実行状態を確認してください。"
        elif kind or activity.kind == "evidence-import":
            try:
                hosts = package_metadata(jobs, token, activity)
            except (WebUIError, EvidencePackageError, OSError, ProjectError, json.JSONDecodeError, UnicodeError):
                activity.issue = "資料の取得・照合に失敗しました。"
        if query and not any(
            query.casefold() in field.casefold()
            for field in (
                activity.id,
                activity.created,
                activity.acquired or "",
                activity.package_id or "",
                *hosts,
            )
        ):
            continue
        items.append(activity)
    with service.store.transaction() as db:
        actor = jobs.access(db, token)
        for item in items:
            _, now = jobs.access(db, token, item.id)
            if now["project"] != project or now["state"] != item.state:
                fail("実行状態が変わりました。一覧を再取得してください。")
            payload = json.loads(now["payload"])
            if json.loads(now["result"] or "{}").get(
                "purge"
            ) or not restored_data_available(payload):
                if item.package_id:
                    fail("資料の保管状態が変わりました。一覧を再取得してください。")
                continue
            if item.state not in ("failed", "cancelled"):
                continue
            origin = payload.get("web_origin") or {}
            if item.mode in ("複製", "直接受渡し") and origin.get("kind") in (
                "clone",
                "package",
            ):
                item.source_project = origin["project"]
            source = payload.get("package", {}).get("import_job")
            if source:
                try:
                    _, prior = jobs.access(db, token, source)
                    if (
                        prior["project"] == project
                        and prior["state"] == "succeeded"
                        and not json.loads(prior["result"] or "{}").get("purge")
                    ):
                        item.source_job = source
                except WebUIError as exc:
                    if exc.status != 404:
                        raise
        service.store.audit(db, actor["user_id"], "lab.activity", "success", project)
    return dict(items=items, next_before=next_page)


class HistoryEntry(BaseModel):
    plan_id: str
    base: str | None
    lab_id: str
    generation_id: str
    created: float
    devices: int
    status: str
    publishable: bool
    reason: str


class RuntimeNode(BaseModel):
    hostname: str
    state: str
    management_ip_matches: bool


class LastBinding(BaseModel):
    id: str
    server_id: str
    instance_id: str
    observed_at: str
    registration_matches: bool
    nodes: list[RuntimeNode]


class LabHistory(BaseModel):
    project_id: str
    revision: int
    current: str | None
    pending: str | None
    binding: LastBinding | None
    plans: list[HistoryEntry]
    has_more: bool
    offset: int
    cli: str


class LabDetail(BaseModel):
    data: dict[str, JsonValue]
    files: list[dict[str, JsonValue]]
    cli: str


def allowed(jobs, db, actor, target, origin):
    """Recheck both ends without taking a Project lock inside worker callbacks."""
    if not origin:
        return True
    if origin["kind"] == "update":
        return bool(origin["inputs"]) and all(
            allowed(jobs, db, actor, target, item) for item in origin["inputs"]
        )
    scopes, grants = jobs.iam._graph(db, actor)
    source = origin["project"]
    if source not in scopes or target not in scopes or source == target:
        return False
    for ident, expected in [
        (source, origin["source_id"]),
        (target, origin["target_id"]),
    ]:
        row = db.execute(
            "SELECT COALESCE(i.metadata_id,p.scope_id) FROM project_registry p LEFT JOIN project_identities i ON p.scope_id=i.scope_id WHERE p.scope_id=?",
            (ident,),
        ).fetchone()
        if not row or row[0] != expected:
            return False
    if not jobs.lab_scope_allowed(db, actor, dict(project=target)) or not permits(
        db, target, roles_for(scopes, grants, target), "evidence_import"
    ):
        return False
    if origin["kind"] == "clone":
        if not allowed(jobs, db, actor, source, origin.get("parent")):
            return False
        return jobs.lab_scope_allowed(db, actor, dict(project=source)) and permits(
            db, source, roles_for(scopes, grants, source), "secret_export"
        )
    if origin["kind"] == "reference":
        from .role_policy import reference_only
        return reference_only(db, source) and all(
            permits(db, source, roles_for(scopes, grants, source), permission)
            for permission in ("secret_read", "secret_export")
        )
    return (
        origin["kind"] == "package"
        and bool(origin["required_scopes"])
        and all(
            any(
                s in scopes
                and permits(db, source, roles_for(scopes, grants, s), "secret_read")
                for s in group
            )
            for group in origin["required_scopes"]
        )
    )


def require_origin(jobs, db, actor, project, origin):
    if not allowed(jobs, db, actor, project, origin):
        fail("元の参照・搬出権限と受取先の取込権限を確認してください。", 403)


def generation_origin(service, db, actor, project, backend, lab_id, generation_id):
    from ..lab_project_sources import verify_source

    _, source = verify_source(backend, lab_id, generation_id)
    return checked_origin(service, db, actor, project, source)


def checked_origin(service, db, actor, project, record):
    """Use the same two-sided authorization for CLI and Web receipts."""
    origin = record.get("web_origin")
    if not origin and record.get("reference_origin"):
        ref = record["reference_origin"]
        links = db.execute(
            "SELECT scope_id FROM project_identities WHERE metadata_id=?",
            (ref["source_id"],),
        ).fetchall()
        if len(links) != 1 or record["package_manifest_sha256"] != ref["material_id"]:
            fail("登録元と採用資料の世代を確認できません。", 403)
        origin = dict(
            kind="reference",
            project=links[0][0],
            source_id=ref["source_id"],
            material_id=ref["material_id"],
            target_id=record["project_id"],
        )
    require_origin(service.jobs, db, actor["user_id"], project, origin)
    return origin


def runtime_status(backend, state):
    from ..lab_runtime_bindings import active, registration_binding

    if state["pending"]:
        return "公開途中", None, "公開途中の計画を履歴から復旧してください。"
    if state["drift"]:
        return "照合不能", None, "台帳の差異を確認してください。"
    try:
        binding = active(backend)
        if not binding:
            if state.get("lab_policy",{}).get("pinned"):
                return "未登録", None, "採用世代は固定中です。更新には固定の解除が必要です。"
            return "未登録", None, ""
        record = binding["record"]
        if (
            record["project_id"] != state["project"]["id"]
            or record["inventory_revision"] != state["current"]
            or record["lab"] != state["lab"]
        ):
            return (
                "照合不能",
                None,
                "稼働先と台帳が一致しません。別ラボへ複製してください。",
            )
        registration_binding(backend, record)
        return "登録済み", binding, "稼働先が登録済みです。別ラボへ複製してください。"
    except (ProjectError, OSError):
        return (
            "照合不能",
            None,
            "稼働先の登録を照合できません。別ラボへ複製してください。",
        )


def last_inspection(service, db, actor, ident, current, binding):
    from .saved_results import SavedResults
    from .jobs import has_published_result, restored_data_available
    from .store import iso

    reader = SavedResults(service.jobs, ident, sensitive=True)
    for row in db.execute(
        """SELECT * FROM jobs WHERE project=?
        AND json_extract(payload,'$.purpose')='inspection'
        AND json_extract(payload,'$.input_source')='device'
        AND json_extract(payload,'$.lab_runtime.id') IS NOT NULL
        ORDER BY updated DESC, rowid DESC""",
        (ident,),
    ):
        if not reader.allowed(db, actor, row):
            continue
        payload = json.loads(row["payload"])
        result = json.loads(row["result"] or "{}")
        available = (
            has_published_result(row)
            and not result.get("purge")
            and restored_data_available(payload)
        )
        plan = payload["state"]["current"]
        return dict(
            id=row["id"],
            plan=plan,
            at=iso(row["updated"]),
            state=row["state"],
            assessment=result.get("assessment") if available else None,
            available=available,
            matches=bool(
                binding
                and plan == current
                and payload["lab_runtime"]["id"] == binding["id"]
            ),
        )
    return None


def _edit_source(service, db, actor, project, backend, state, plan_id, restore=False):
    lab = state.get("lab")
    if lab:
        generation_origin(service, db, actor, project, backend, lab["lab_id"], lab["generation_id"])
    if restore:
        if not lab or not plan_id or plan_id == state["current"] or runtime_status(backend, state)[2]:
            fail("現行台帳・固定状態と稼働先を確認し、過去の公開世代を選んでください。")
        with backend.locked(readonly=True) as conn:
            if not conn.execute("SELECT 1 FROM audit WHERE action='publish.complete' AND plan_id=?", (plan_id,)).fetchone():
                fail("公開したことのある計画を指定してください。")
    if not plan_id:
        if not lab:
            fail("更新元の Lab が公開されていません。")
        return state
    plan = backend.saved_plan(plan_id)
    chosen = plan.get("lab")
    if (not chosen or plan["project_id"] != state["project"]["id"]
            or (lab and chosen["lab_id"] != lab["lab_id"])
            or (not restore and plan_id != state["current"] and plan["base"] != state["current"])):
        fail("公開台帳が変わりました。現行台帳か、その台帳に基づく公開候補を選んでください。")
    if chosen != lab:
        generation_origin(service, db, actor, project, backend, chosen["lab_id"], chosen["generation_id"])
    return dict(state, lab=chosen, rows=state["rows"] if restore else plan["rows"])


def _import_hint(service, db, actor, project, plan_id):
    row = db.execute("""SELECT json_extract(payload,'$.package.import_job') FROM jobs
        WHERE actor=? AND project=? AND state='succeeded'
        AND json_extract(result,'$.lab_plan.plan_id')=? LIMIT 1""",
        (actor["user_id"], project, plan_id)).fetchone()
    if row and row[0]:
        source = db.execute("SELECT payload,result FROM jobs WHERE id=? AND project=? AND actor=? AND state='succeeded'",
                            (row[0], project, actor["user_id"])).fetchone()
        if (source and not json.loads(source[1] or "{}").get("purge")
                and service.jobs.readable(db, actor["user_id"], json.loads(source[0]))):
            return row[0]
    return None


def update_options(service, token, project, plan_id=None, restore=False):
    from ..virtual_lab import update_inputs

    with service.store.read_snapshot() as db:
        actor, scope, backend = service._project_access(db, token, project, readonly=True)
        state = backend.inspect()
        service._require_project(db, project, state)
        source = _edit_source(service, db, actor, project, backend, state, plan_id, restore)
    value = update_inputs(backend, source)
    value["published_generation"] = (state.get("lab") or {}).get("generation_id")
    if value["composition"]:
        value["composition"]["spec"]["base"]["generation_id"] = value["published_generation"]
    with service.store.transaction() as db:
        actor, now, target, after = service.authorize(db, token, project)
        if (now["revision"] != scope["revision"] or after["current"] != state["current"]
                or target.root != backend.root
                or _edit_source(service, db, actor, project, target, after, plan_id, restore)["lab"] != source["lab"]):
            fail("公開台帳が変わりました。設定を再取得してください。")
        if plan_id:
            value["import_job"] = _import_hint(service, db, actor, project, plan_id)
        value["update_reason"] = runtime_status(target, after)[2]
        service.store.audit(db, actor["user_id"], "lab.restore.preview" if restore else "lab.update.read", "success", project)
    return value


def compare_plans(service, token, project, before, after):
    """Independent, read-only comparison. No synthetic publication base."""
    from ..lab_device_review import topology_view
    from ..lab_project_diff import compare
    from ..lab_project_inventory import verify_fixed_plan

    if before == after:
        fail("比較する別の世代を選んでください。")
    with service.store.read_snapshot() as db:
        actor, scope, backend = service._project_access(db, token, project, readonly=True)
    state = backend.inspect()
    plans = [backend.saved_plan(i) for i in (before, after)]
    if any(not p.get("lab") or p["project_id"] != state["project"]["id"] for p in plans):
        fail("同じ Project のラボ計画を選んでください。")
    old, new = (p["lab"] for p in plans)
    if old["lab_id"] != new["lab_id"]:
        fail("同じ Lab ID の世代を選んでください。")

    def check_access(db, current):
        user, latest, registered = service._project_access(db, token, project, readonly=True)
        service._require_project(db, project, current)
        if (actor["user_id"] != user["user_id"] or registered.root != backend.root
                or scope["revision"] != latest["revision"] or state["current"] != current["current"]
                or state["project"]["id"] != current["project"]["id"]):
            fail("比較中に登録が変わりました。一覧を更新してください。")
        for lab in (old, new):
            generation_origin(service, db, user, project, registered, lab["lab_id"], lab["generation_id"])

    with service.store.read_snapshot() as db:
        check_access(db, state)
    with backend.locked(readonly=True) as db:
        for lab in (old, new):
            verify_fixed_plan(backend, db, lab)
    diff = compare(backend, new["lab_id"], old["generation_id"], new["generation_id"])
    yaml_diff = topology_view(backend, new, old)["diff"]
    left, right = ({r["hostname"]: r["ip"] for r in p["rows"]} for p in plans)
    addresses = [dict(host=h, before=left.get(h), after=right.get(h))
                 for h in sorted(left.keys() | right.keys()) if left.get(h) != right.get(h)]
    current = backend.inspect()
    with service.store.transaction() as db:
        check_access(db, current)
        service.store.audit(db, actor["user_id"], "lab.generation.compare", "success",
                            json.dumps(dict(project=project, before=before, after=after)))
    rows = {key: [dict(hostname=h, ip=ip) for h, ip in values.items()]
            for key, values in ((before, left), (after, right))}
    return dict(diff=diff, yaml_diff=yaml_diff, addresses=addresses, rows=rows)


def _adopted(source):
    while source and source["kind"] == "update":
        index = source.get("adopted_index")
        if index is None:
            return None
        if type(index) is not int or not 0 <= index < len(source["inputs"]):
            fail("採用した資料の作成元を確認できません。")
        source = source["inputs"][index]
    return source


def lineage_path(source, target, scopes):
    """Walk the already authorized snapshot. Never join to a parent's newer plan."""
    path = []
    seen = {target}
    while source := _adopted(source):
        ident = source["project"]
        if ident in seen or ident not in scopes:
            fail("作成元の関係を照合できません。")
        seen.add(ident)
        path.append(dict(id=ident, name=scopes[ident]["name"], kind=source["kind"]))
        source = source.get("parent") if source["kind"] == "clone" else None
    return path[::-1]


def material_status(items, adopted):
    """Source history is newest receipt first. Log-only observations cannot replace Config."""
    available = [item for item in items if item["archive_sha256"]]
    prior = next((item for item in available if item["id"] == adopted), None)
    if not prior:
        return dict(status="unknown")
    latest = available[0]
    same_scope = set(prior["hosts"]) == set(latest["hosts"])
    return dict(
        status="same" if latest is prior else "new" if same_scope else "scope_changed",
        latest=latest["id"] if same_scope else None,
        kind=prior["provenance"]["kind"],
        received_at=prior["received_at"],
        acquisitions=prior.get("acquisitions", {}),
    )


def catalog_origin(service, db, actor, ident, backend, lab, scopes, receipts):
    """Read only the published generation, without inferring identity from labels."""
    from ..lab_project_sources import verify_source

    _, record = verify_source(backend, lab["lab_id"], lab["generation_id"])
    if digest(canonical(record)) != lab["source_sha256"]:
        fail("公開計画と固定した入力が一致しません。")
    source = checked_origin(service, db, actor, ident, record)
    fields = dict(material_sha256=record.get("package_manifest_sha256"),
                  ancestry=lineage_path(source, ident, scopes))
    if source and source["kind"] == "update":
        source = _adopted(source)
        if not source:
            return "資料更新 ／ 作成元不明", fields
    if not source:
        return (
            "複製" if record.get("clone_origin") else "取込済み資料"
        ) + " ／ 作成元不明", fields
    name = scopes[source["project"]]["name"]
    fields.update(source_project=source["project"], source_name=name)
    if source["kind"] == "reference":
        if fields["material_sha256"] != source["material_id"]:
            fail("登録元と採用資料の世代が一致しません。")
        from ..source_material import history as material_history

        key = (source["project"], source["source_id"])
        if key not in receipts:
            _, parent = service.inventory.registered(db, source["project"])
            receipts[key] = material_history(parent, expected=source["source_id"])
        fields["material_check"] = material_status(receipts[key], source["material_id"])
        return "参照専用 ／ " + name, fields
    if source["kind"] == "clone":
        fields["cloned_generation"] = record.get("clone_origin", {}).get(
            "source_generation_id"
        )
        return "複製 ／ " + name, fields
    return "管理中の収集結果 ／ " + name, fields


def catalog(service, token):
    items = []
    receipts = {}
    incomplete = False
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
        for ident, scope in scopes.items():
            if scope["kind"] != "project" or not service.jobs.lab_scope_allowed(
                db, actor["user_id"], dict(project=ident)
            ):
                continue
            try:
                _, backend = service.inventory.registered(db, ident)
                if not backend.path("project.yaml").is_file():
                    continue
                state = backend.inspect()
                service.inventory.require_identity(db, ident, state)
                if state["project"].get("backend") != "containerlab":
                    continue
                service.jobs.iam._scope(db, actor, ident, write=True)
            except (ProjectError, WebUIError, OSError):
                incomplete = True
                continue
            roles = roles_for(scopes, grants, ident)
            origin = inspection = None
            lineage = {}
            lab = state.get("lab")
            status, binding, reason = runtime_status(backend, state)
            if lab:
                try:
                    origin, lineage = catalog_origin(service, db, actor, ident, backend, lab, scopes, receipts)
                except (WebUIError, ProjectError, OSError):
                    reason = "元資料または参照権限を確認できません。"
                    lab = None
                else:
                    inspection = last_inspection(
                        service, db, actor, ident, state["current"], binding
                    )
            items.append(
                dict(
                    id=ident,
                    backend=state["project"]["backend"],
                    name=scope["name"],
                    revision=scope["revision"],
                    can_import=permits(db, ident, roles, "evidence_import"),
                    can_export=permits(db, ident, roles, "secret_export"),
                    initialized=True,
                    published=bool(state["current"]),
                    pending=bool(state["pending"]),
                    current=state["current"] if lab else None,
                    generation=lab["generation_id"] if lab else None,
                    origin=origin,
                    lab_id=lab["lab_id"] if lab else None,
                    published_hosts=sorted(row["hostname"] for row in state["rows"]) if lab else [],
                    **lineage,
                    policy=state.get("lab_policy") if lab else None,
                    inspection=inspection,
                    binding=status,
                    checked_at=binding["record"]["observation"]["observed_at"]
                    if binding and lab
                    else None,
                    update_reason=reason,
                )
            )
    return dict(
        incomplete=incomplete,
        items=sorted(items, key=lambda value: (value["name"], value["id"])),
    )


def command(project, plan):
    root = shlex.quote(str(project.root))
    return f"cd {root}\nalred project diff --project-dir . --plan-id {plan['id']}\nalred project publish --project-dir . --plan-id {plan['id']}"


def read(service, token, project, *, plan_id=None, offset=0, limit=50):
    with service.store.transaction() as db:
        actor, scope, backend, state = service.authorize(
            db, token, project, allow_pending=True
        )
        service.store.audit(
            db, actor["user_id"], "lab.history.read", "success", project
        )
    if plan_id:
        plan = backend.saved_plan(plan_id)
        if not plan.get("lab"):
            fail("Lab の計画を指定してください。")
        value = dict(
            data=json.loads(encoded(detail(backend, plan))),
            files=[],
            cli=command(backend, plan),
        )
        entries = [plan["lab"]]
        if plan["base"]:
            entries.append(backend.saved_plan(plan["base"])["lab"])
    else:
        value = history(backend, offset=offset, limit=limit, allow_unverified=True)
        value.update(
            revision=scope["revision"],
            cli=shlex.join(
                [
                    "alred",
                    "project",
                    "lab-history",
                    "--project-dir",
                    str(backend.root),
                    "--offset",
                    str(offset),
                    "--limit",
                    str(limit),
                ]
            ),
        )
        entries = list(value["plans"])
        if value["current"] and not any(
            v["plan_id"] == value["current"] for v in entries
        ):
            entries.append(backend.saved_plan(value["current"])["lab"])
    with service.store.transaction() as db:
        _, current, _, after = service.authorize(db, token, project, allow_pending=True)
        if (
            current["revision"] != scope["revision"]
            or state["current"] != after["current"]
            or state["pending"] != after["pending"]
        ):
            fail("台帳が変更されました。一覧を更新してください。")
        for item in entries:
            try:
                generation_origin(
                    service,
                    db,
                    actor,
                    project,
                    backend,
                    item["lab_id"],
                    item["generation_id"],
                )
            except (WebUIError, ProjectError):
                # A revoked or damaged old candidate cannot obstruct access to
                # the current, independently verified publication.
                if (
                    plan_id
                    or not item.get("plan_id")
                    or item["plan_id"] in (state["current"], state["pending"])
                ):
                    raise
                value["plans"].remove(item)
    return value


def enqueue(service, db, actor, project, body, payload, action):
    jobs, store = service.jobs, service.store
    # Preserve the hashes of pre-UX requests which omit both new fields.
    inputs = body.model_dump(exclude={"request_key"}, exclude_defaults=True)
    fingerprint = sha(encoded(dict(action=action, inputs=inputs)))
    prev = db.execute(
        "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
        (actor["user_id"], project, body.request_key),
    ).fetchone()
    if prev:
        if not jobs.readable(db, actor["user_id"], json.loads(prev["payload"])):
            fail("元と先の権限を確認してください。", 403)
        if prev["request_hash"] != fingerprint:
            fail("同じ受付キーで入力が変わりました。")
        return jobs.public(prev)
    if not body.confirm_disclosure:
        fail("転送先と機器名・IP を含む情報の開示を確認してください。", 422)
    if not jobs.permitted(db, actor["user_id"], payload):
        fail("元と先の権限を確認してください。", 403)
    if (
        db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]
        >= 100
        or db.execute(
            "SELECT count(*) FROM jobs WHERE actor=? AND state='queued'",
            (actor["user_id"],),
        ).fetchone()[0]
        >= 10
    ):
        fail("待機ジョブの上限です。", 429)
    required = payload["source_bytes"] * 4 + 64 * 1024**2
    require_capacity(
        store, path=Path(payload["project_root"]), additional_bytes=required
    )
    require_capacity(store, additional_bytes=required)
    ident = secrets.token_hex(16)
    private_directory(jobs.root)
    private_directory(jobs.root / ident)
    now = store.clock()
    db.execute(
        "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
        (
            ident,
            actor["user_id"],
            project,
            body.request_key,
            fingerprint,
            json.dumps(payload),
            now,
            now,
        ),
    )
    store.audit(
        db,
        actor["user_id"],
        action,
        "success",
        json.dumps(
            dict(
                job=ident,
                project=project,
                source=payload["web_origin"]["project"],
                **(
                    {
                        k: inputs[k]
                        for k in ("destination_mode", "confirm_sources")
                        if k in inputs
                    }
                ),
            )
        ),
    )
    return jobs.public(db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone())


def clone(service, token, project, body, preview=False):
    with service.store.transaction() as db:
        actor, scope, dest, state = service.authorize(db, token, project)
        _, original, source, prior = service.authorize(db, token, body.source_project)
        service.jobs.iam._revision(scope, body.revision)
        service.jobs.iam._revision(original, body.source_revision)
        origin = dict(
            kind="clone",
            project=body.source_project,
            source_id=prior["project"]["id"],
            target_id=state["project"]["id"],
        )
        require_origin(service.jobs, db, actor["user_id"], project, origin)
        if state["current"]:
            fail("未公開の専用 Project を複製先に選択してください。")
        plan = source.saved_plan(body.source_plan)
        binding = plan.get("lab", {})
        if binding.get("generation_id") != body.generation_id:
            fail("複製元の計画と世代を確認してください。")
        data = selected(source, binding["lab_id"], body.generation_id)
        parent = checked_origin(service, db, actor, body.source_project, data["source"])
        if parent:
            origin["parent"] = parent
        from ..virtual_lab import _network

        _network(body.management_subnet)
        if body.target_hosts is not None:
            from ..virtual_lab import clone_hosts
            clone_hosts(data, body.target_hosts)
        if digest(canonical(data["state"])) != binding["generation_sha256"]:
            fail("元の世代が変更されました。")
        if preview:
            return dict(
                executed=False,
                cli=shlex.join(
                    [
                        "alred",
                        "project",
                        "lab-clone",
                        "--project-dir",
                        str(dest.root),
                        "--source-project-dir",
                        str(source.root),
                        "--source-lab-id",
                        binding["lab_id"],
                        "--generation-id",
                        body.generation_id,
                        "--lab-id",
                        body.lab_id,
                        "--management-subnet",
                        body.management_subnet,
                    ] + (["--target-hosts", *body.target_hosts] if body.target_hosts else [])
                ),
            )
        payload = dict(
            kind="lab-project-plan",
            project=project,
            project_root=str(dest.root),
            project_metadata_id=state["project"]["id"],
            owner=actor["user_id"],
            required_scopes=[[project]],
            rows=[],
            state=dict(current=None),
            web_origin=origin,
            lab_id=body.lab_id,
            source_bytes=sum(v["size"] for v in data["source"]["files"].values()),
            clone=dict(
                root=str(source.root),
                source_lab_id=binding["lab_id"],
                generation_id=body.generation_id,
                management_subnet=body.management_subnet,
                target_hosts=body.target_hosts,
                expected_hash=binding["generation_sha256"],
            ),
        )
        return enqueue(service, db, actor, project, body, payload, "lab.clone.accept")


def reference_projects(service, token):
    from .role_policy import reference_only

    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
        result = []
        for ident, scope in scopes.items():
            if scope["kind"] != "project" or not reference_only(db, ident):
                continue
            roles = roles_for(scopes, grants, ident)
            if permits(db, ident, roles, "secret_read"):
                result.append(
                    dict(
                        id=ident,
                        name=scope["name"],
                        can_import=permits(db, ident, roles, "evidence_import"),
                        can_export=permits(db, ident, roles, "secret_export"),
                    )
                )
        return sorted(result, key=lambda row: (row["name"], row["id"]))


def reference_access(service, db, token, ident, *, export=False):
    from .role_policy import reference_only

    actor = service.jobs.access(db, token)
    scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
    if (
        ident not in scopes
        or not reference_only(db, ident)
        or not all(
            permits(db, ident, roles_for(scopes, grants, ident), permission)
            for permission in (
                ("secret_read", "secret_export") if export else ("secret_read",)
            )
        )
    ):
        fail("作成元の資料を利用できません。", 403)
    _, backend = service.inventory.registered(db, ident)
    return backend, service.inventory.expected_identity(db, ident)


def materials(service, token, project):
    from ..source_material import history as material_history

    with service.store.transaction() as db:
        backend, expected = reference_access(service, db, token, project)
        items = material_history(backend, expected=expected)
        actor = service.jobs.access(db, token)
        service.store.audit(db, actor["user_id"], "source.list", "success", project)
        return dict(
            items=items,
            cli=shlex.join(
                ["alred", "project", "source-list", "--project-dir", str(backend.root)]
            ),
        )


def use_material(service, token, project, body):
    from ..source_material import resolve
    from .evidence_imports import policy

    with service.store.transaction() as db:
        backend, expected = reference_access(
            service, db, token, body.source_project, export=True
        )
    item, archive = resolve(backend, body.material_id, expected=expected)
    with service.store.transaction() as db:
        again, now = reference_access(
            service, db, token, body.source_project, export=True
        )
        if again.root != backend.root or now != expected:
            fail("資料の登録先が変更されました。")
        actor, scope, dest, state = service.authorize(db, token, project)
        service.jobs.iam._revision(scope, body.revision)
        if (
            body.destination_mode != ("update" if state["current"] else "new")
            or state["current"] != body.expected_base
        ):
            fail("受取先の公開状態が変わりました。選択し直してください。")
        if state["current"]:
            reason = runtime_status(dest, state)[2]
            if reason:
                fail(reason)
            generation_origin(
                service,
                db,
                actor,
                project,
                dest,
                state["lab"]["lab_id"],
                state["lab"]["generation_id"],
            )
        origin = dict(
            kind="reference",
            project=body.source_project,
            source_id=expected,
            target_id=state["project"]["id"],
            material_id=item["id"],
        )
        payload = dict(
            kind="evidence-import",
            project=project,
            owner=actor["user_id"],
            project_root=str(dest.root),
            source_root=str(backend.root),
            required_scopes=[[project]],
            rows=[],
            state=dict(current=state["current"]),
            web_origin=origin,
            source_archive=str(archive),
            archive_sha256=item["archive_sha256"],
            source_bytes=archive.stat().st_size,
            sensitive=False,
            checksum=item["archive_sha256"],
            import_root=str(dest.path("imported-evidence/sanitized")),
            limits=policy(service.store.state),
            control_root=str(service.store.state),
            lock_root=str(service.jobs.lock_path),
        )
        return enqueue(service, db, actor, project, body, payload, "source.use.accept")


def copy_package(service, token, project, body):
    from .artifact_views import resolve
    from .evidence_imports import policy

    source, _, manifest, _, _ = resolve(service.jobs, token, body.source_job)
    opts = source.get("evidence_options", {})
    data = source.get("evidence_selection") or {}
    if (
        source.get("kind") != "evidence-create"
        or source.get("project") == project
        or opts.get("profile") != "digital-twin"
        or opts.get("config_content") != "sanitized"
        or opts.get("disclosure_preset") != "protected-preserve"
        or not data.get("entries")
        or "source_job" not in data
    ):
        fail("別の Project のラボ生成用・秘密値除去済み資料を指定してください。", 422)
    origins = {entry.get("origin") for entry in data["entries"]}
    if not origins <= {"selected", "missing", "latest", "supplement"}:
        fail("作成時の採用元を確認できません。資料を作り直してください。", 422)
    if (
        not data["source_job"] or origins & {"latest", "supplement"}
    ) and not body.confirm_sources:
        fail("機器別の取得日時と補完元を確認してください。", 422)
    missing = [
        x["hostname"]
        for x in data["entries"]
        if x["kind"] == "config" and not x["record_id"]
    ]
    if missing:
        fail("Config 不足の機器を確認してください。" + ", ".join(missing[:20]), 422)
    archives = [
        f
        for f in manifest["files"]
        if f["path"].startswith("packages/") and f["path"].endswith(".tar.gz")
    ]
    if len(archives) != 1 or archives[0]["sha256"] != body.sha256:
        fail("指定した転送資料と照合値が一致しません。")
    _, _, _, entry, path = resolve(
        service.jobs, token, body.source_job, archives[0]["id"]
    )
    limits = policy(service.store.state)
    if entry != archives[0] or entry["size"] > limits["archive_bytes"]:
        fail("受領資料の hash または容量上限を確認してください。")
    with service.store.transaction() as db:
        service.jobs.access(db, token, body.source_job)
        actor, scope, backend, state = service.authorize(db, token, project)
        service.jobs.iam._revision(scope, body.revision)
        if state["current"]:
            reason = runtime_status(backend, state)[2]
            if reason:
                fail(reason)
            generation_origin(
                service,
                db,
                actor,
                project,
                backend,
                state["lab"]["lab_id"],
                state["lab"]["generation_id"],
            )
        if body.destination_mode and body.destination_mode != (
            "update" if state["current"] else "new"
        ):
            fail("受取先の公開状態が変わりました。新規作成・更新を選び直してください。")
        origin = dict(
            kind="package",
            package_job=body.source_job,
            project=source["project"],
            required_scopes=source["required_scopes"],
            source_id=service.inventory.expected_identity(db, source["project"]),
            target_id=state["project"]["id"],
        )
        payload = dict(
            kind="evidence-import",
            project=project,
            project_root=str(backend.root),
            owner=actor["user_id"],
            required_scopes=[[project]],
            rows=[],
            state=dict(current=state["current"]),
            web_origin=origin,
            source_job=body.source_job,
            source_archive=str(path),
            archive_sha256=body.sha256,
            source_bytes=entry["size"],
            sensitive=False,
            checksum=body.sha256,
            import_root=str(backend.path("imported-evidence") / "sanitized"),
            limits=limits,
            control_root=str(service.store.state),
            lock_root=str(service.jobs.lock_path),
        )
        return enqueue(service, db, actor, project, body, payload, "lab.copy.accept")


class GuideRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    confirm_manual_kind: bool = False


class StartGuide(BaseModel):
    cli: str
    valid_seconds: int
    login: Literal["local", "ssh", "web", "jump"]
    login_cli: str | None = None


def start_guide(service, token, ident, *, confirm_manual_kind=False):
    from .lab_start_guide import login_step, require_kind_handoff, kind_command
    from ..lab_management import verify_transfer
    from ..clab_servers import ServerError
    from .offline_analysis import artifacts
    from ..lab_start_resources import guidance_decision, inspection_window

    value = artifacts(service.jobs, token, ident)
    if value["kind"] != "lab-transfer":
        fail("起動前確認を指定してください。", 422)
    with service.store.transaction() as db:
        actor, row = service.jobs.access(db, token, ident)
        payload = json.loads(row["payload"])
        if (
            not payload.get("inspect_start")
            or row["actor"] != actor["user_id"]
            or row["state"] != "succeeded"
            or not service.jobs.permitted(db, row["actor"], payload)
        ):
            fail("起動前確認を再実施してください。")
        _, _, backend, state = service.authorize(db, token, row["project"])
        if (
            state["current"] != payload["state"]["current"]
            or str(backend.root) != payload["project_root"]
        ):
            fail("公開済みの生成世代を再確認してください。")
        newer = db.execute(
            """SELECT 1 FROM jobs WHERE rowid > (SELECT rowid FROM jobs WHERE id=?)
            AND json_extract(payload,'$.kind')='lab-transfer'
            AND json_extract(payload,'$.server.id')=? LIMIT 1""",
            (ident, payload["server"]["id"]),
        ).fetchone()
        if newer:
            fail("同じ実行先に新しい操作があります。起動前確認を再実施してください。")
        data = value["data"]
        from ..clab_servers import cpu_policy, get
        if data.get("cpu_policy") != cpu_policy(get(db, payload["server"]["id"], include_cpu=True)):
            fail("CPU 許容倍率を再確認するため、同じ転送履歴から起動前確認をやり直してください。")
        context = data["context"]
        if (any(context[k] != payload[k] for k in ("lab_id", "generation_id", "transfer_id",
                                                   "workspace_id", "instance_id"))
                or context["server_id"] != payload["server"]["id"]
                or context["server_revision"] != payload["server"]["revision"]):
            fail("起動前確認と元の転送記録が一致しません。")
        kind = any("cluster" in n for n in data["images"]["nodes"].values())
        if kind:
            source = db.execute("SELECT actor, state FROM jobs WHERE id=? AND project=?",
                                (payload["transfer_id"], row["project"])).fetchone()
            if not source or source["state"] != "succeeded" or source["actor"] != actor["user_id"]:
                fail("本人が配置した完了済みの転送を選択してください。")
            require_kind_handoff(data, payload, actor["system_admin"], confirm_manual_kind)
        elif confirm_manual_kind:
            fail("起動前確認の構成が一致しません。")
        cli, problems = guidance_decision(data, backend, expected_revision=payload["state"]["current"], managed=kind)
        if not cli:
            fail(" ".join(problems))
        login = login_step(payload)
        try:
            verify_transfer(db, payload["server"], backend, payload["lab_id"],
                            payload["generation_id"], for_start=True)
        except (ServerError, ProjectError, OSError) as exc:
            fail("管理 IP の予約と転送元の世代を再確認してください。")
        if kind:
            cli = kind_command(data)
        remaining, issue = inspection_window(data, manual=True)
        if remaining < 1:
            fail(issue or "手順の表示期限まで 1 秒未満です。同じ転送記録で起動前確認をやり直してください。")
        service.store.audit(
            db, actor["user_id"], "lab.start.guidance", "success", ident
        )
        return dict(cli=cli, valid_seconds=remaining, **login)


class LabPath(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    pattern: Literal["basic","l2","l3","ipv6","vxlan","kind","endpoints"]
    source: str = Field(max_length=253)
    destination: str = Field(max_length=253)
    reference: bool


class CompareBody(BaseModel):
    probe: LabPath | None = None
    report_format: Literal["html","csv"] | None = None
    comparison_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    model_config = ConfigDict(extra="forbid", strict=True)
    binding_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    job_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    inspection_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Comparison(BaseModel):
    cli: str
    data: dict[str, JsonValue]


def comparison(service, token, project, body):
    from ..lab_comparison import compare, pin, receipt
    from ..lab_runtime_bindings import checked
    from .evidence_packages import selected_sources
    from .saved_results import SavedResults
    from .jobs import has_published_result

    export = bool(body.report_format or body.probe)
    if (export != bool(body.comparison_sha256) or (export and not body.inspection_id)
            or (body.report_format and body.probe)):
        fail("レポートには照合済みの点検を選択してください。",422)
    if bool(body.inspection_id) == bool(body.job_id):
        fail("点検 job または点検 ID を一つ指定してください。", 422)
    reader = SavedResults(service.jobs, project, project, sensitive=True)

    def authorize(db, job):
        actor, _, backend, state = service.authorize(db, token, project)
        if state["current"] != body.plan_id or not state["lab"]:
            fail("現在の公開台帳での点検を選択してください。")
        lab = state["lab"]
        generation_origin(
            service, db, actor, project, backend, lab["lab_id"], lab["generation_id"]
        )
        if job:
            _, row = reader.access(db, token, job)
            saved = json.loads(row["payload"])
            if (
                row["state"] != "succeeded"
                or not has_published_result(row)
                or json.loads(row["result"]).get("purge")
                or saved.get("input_source") != "device"
                or saved.get("purpose") != "inspection"
                or (saved.get("lab_runtime") or {}).get("id") != body.binding_id
                or saved["state"]["current"] != body.plan_id
            ):
                fail("同じ稼働先で取得した成功済みの通常点検を選択してください。")
        return actor, backend

    with service.store.transaction() as db:
        actor, backend = authorize(db, body.job_id)
    checked(backend, expected_id=body.binding_id)
    if body.job_id:
        sources = selected_sources(service.jobs, token, project, project, body.job_id)
        with service.store.transaction() as db:
            authorize(db, body.job_id)
        ident = pin(
            backend,
            body.binding_id,
            body.plan_id,
            sources,
            job_id=body.job_id,
            actor="web:" + actor["user_id"],
        )
    else:
        ident = body.inspection_id
    value = receipt(backend, ident)
    if value["binding_id"] != body.binding_id or value["plan_id"] != body.plan_id:
        fail("点検の稼働先または計画が異なります。")
    with service.store.transaction() as db:
        authorize(db, value["job_id"])
    data = compare(backend, ident)
    if export:
        from ..lab_report import render
        from ..lab_communication import preview
        if data["comparison_sha256"] != body.comparison_sha256:
            fail("照合結果が変わりました。もう一度点検を選択してください。")
        data = preview(data, body.probe.model_dump()) if body.probe else render(data,body.report_format)

    with service.store.transaction() as db:
        authorize(db, value["job_id"])
        service.store.audit(db, actor["user_id"], ("lab.report."+body.report_format if body.report_format else "lab.probe.preview" if body.probe else "lab.compare"), "success", ident)
    return dict(
        data=json.loads(encoded(data)),
        cli=shlex.join(
            [
                "alred",
                "project",
                "lab-compare",
                "--project-dir",
                str(backend.root),
                "--inspection-id",
                ident,
                *(["--report-format",body.report_format] if body.report_format else []),
                *(["--probe-plan",canonical(body.probe.model_dump())] if body.probe else []),
            ]
        ),
    )


class SourceFiles(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    files: list[str] = Field(min_length=1, max_length=128)
    mapping: str | None = Field(default=None, max_length=262144)
    acquired_at: str | None = Field(default=None, max_length=64)
    include_from: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    accept: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirm_source: bool = False


class FilesResult(BaseModel):
    data: dict[str, JsonValue]
    cli: str


def external_files(service, token, project, body):
    from ..source_files import review
    from ..portable_evidence import EvidencePackageError
    from ..project import load_text
    from ..schema import DocumentValidationError

    def authorize(db):
        backend, expected = reference_access(service, db, token, project)
        actor = service.jobs.access(db, token)
        scopes, grants = service.jobs.iam._graph(db, actor["user_id"])
        if not permits(
            db, project, roles_for(scopes, grants, project), "evidence_import"
        ):
            fail("資料の取込権限が必要です。", 403)
        return backend, expected, actor["user_id"]

    with service.store.transaction() as db:
        backend, expected, actor = authorize(db)

    def check():
        with service.store.transaction() as db:
            current, identity, user = authorize(db)
            if (current.root, identity, user) != (backend.root, expected, actor):
                fail("作成元を再確認してください。")

    try:
        result = review(
            backend,
            body.files,
            expected=expected,
            actor=actor,
            inventory=load_text(body.mapping) if body.mapping else None,
            acquired_at=body.acquired_at,
            include_from=body.include_from,
            accept=body.accept,
            confirm_source=body.confirm_source,
            check=check,
        )
    except (EvidencePackageError, DocumentValidationError, OSError, UnicodeError):
        fail("資料の形式・整合性・空き容量を確認してください。", 422)
    check()
    args = ["alred", "project", "source-files", "--project-dir", str(backend.root)]
    for n in range(len(body.files)):
        args.extend(["--input", f"input-{n + 1}.txt"])
    if body.mapping:
        args.extend(["--mapping", "mapping.yaml"])
    if body.acquired_at:
        args.extend(["--acquired-at", body.acquired_at])
    if body.include_from:
        args.extend(["--include-from", body.include_from])
    if body.accept:
        args.extend(["--accept", body.accept, "--confirm-source"])
    with service.store.transaction() as db:
        authorize(db)
        service.store.audit(
            db,
            actor,
            "source.files" if body.accept else "source.review",
            "success",
            project,
        )
    return dict(data=result, cli=shlex.join(args))


class PolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    revision: int = Field(ge=0)
    base: str = Field(pattern=r"^[a-f0-9]{32}$")
    purpose: Literal["normal", "incident", "recovered", "design", "unspecified"]
    pinned: bool
    observed_from: str | None = Field(default=None, max_length=64)
    observed_until: str | None = Field(default=None, max_length=64)


def update_policy(service, token, project, body):
    from ..lab_policy import policy

    with service.store.transaction() as db:
        actor, _, target, state = service.authorize(db, token, project)
        if not state["lab"]:
            fail("ラボの公開世代を確認してください。")
        generation_origin(
            service,
            db,
            actor,
            project,
            target,
            state["lab"]["lab_id"],
            state["lab"]["generation_id"],
        )
        value = policy(
            target,
            actor="web:" + actor["user_id"],
            expected=state["project"]["id"],
            **body.model_dump(exclude={"request_key"}),
        )
        service.store.audit(db, actor["user_id"], "lab.policy", "success", project)
        args = [
            "alred",
            "project",
            "lab-policy",
            "--project-dir",
            str(target.root),
            "--base",
            body.base,
            "--revision",
            str(body.revision),
            "--purpose",
            body.purpose,
            "--pinned" if body.pinned else "--no-pinned",
        ]
        if body.observed_from:
            args.extend(
                [
                    "--observed-from",
                    body.observed_from,
                    "--observed-until",
                    body.observed_until,
                ]
            )
        return dict(data=value, cli=shlex.join(args))


class SourceStatusBody(ReceiptRequest):
    base: str = Field(pattern=r"^[a-f0-9]{32}$")


def collection_change(prior, latest):
    from ..collection_catalog import timestamp

    if not prior["record_id"] or not latest or not latest["record_id"]:
        return "unknown"
    before = timestamp(prior["collected_at"])
    after = timestamp(latest["collected_at"])
    if prior["record_id"] == latest["record_id"]:
        return "same" if before == after else "unknown"
    return "new" if before and after and after > before else "unknown"


def source_status(service, token, project, body, evidence_body):
    """Compare metadata only. Keep catalog verification outside Web database locks."""
    from ..collection_catalog import CatalogError
    from .evidence_packages import EvidencePackages

    def authorized(db):
        actor, _, backend, state = service.authorize(db, token, project)
        lab = state["lab"]
        if not lab or state["current"] != body.base or state["drift"]:
            fail("公開世代を選び直してください。")
        origin = _adopted(generation_origin(
            service, db, actor, project, backend, lab["lab_id"], lab["generation_id"]
        ))
        if not origin or origin["kind"] != "package" or not origin.get("package_job"):
            fail("作成時の収集記録を確認できません。資料を選んで比較してください。")
        _, job = service.jobs.access(db, token, origin["package_job"])
        payload = json.loads(job["payload"])
        if (job["state"] != "succeeded" or job["project"] != origin["project"]
                or payload["kind"] != "evidence-create"):
            fail("採用資料の作成記録を再確認してください。")
        return actor["user_id"], job["project"], payload["evidence_selection"]["entries"]

    with service.store.transaction() as db:
        initial = authorized(db)
    actor, source, entries = initial
    try:
        packages = EvidencePackages(service.inventory, service.jobs)
        packages.permission = "secret_read"
        fixed, _ = packages.fixed_input(
            token, source, evidence_body(hostnames=sorted({e["hostname"] for e in entries}))
        )
        plan = fixed["payload"]["plan"]
        current = {(e["device_id"], e["kind"]): e for e in plan["snapshot"]["entries"]}
        results = []
        for prior in entries:
            if plan["display_names"].get(prior["device_id"]) != prior["hostname"]:
                fail("機器 ID または対象範囲が変更されています。資料を選び直してください。")
            latest = current.get((prior["device_id"], prior["kind"]))
            results.append(dict(
                hostname=prior["hostname"], kind=prior["kind"],
                status=collection_change(prior, latest),
                adopted_at=prior["collected_at"],
                latest_at=latest["collected_at"] if latest else None,
            ))
    except (ProjectError, CatalogError):
        fail("収集元の台帳と保存済み資料を確認できません。")
    with service.store.transaction() as db:
        if authorized(db) != initial:
            fail("照合中に作成元が変更されました。")
        _, parent = service.inventory.registered(db, source)
        if (parent.inspect()["current"] != fixed["payload"]["state"]["current"]
                or not service.jobs.readable(db, actor, fixed["payload"])):
            fail("収集元の台帳または閲覧権限が変更されました。", 403)
        service.store.audit(db, actor, "lab.source.status", "success", project)
    return dict(base=body.base, rows=results)


class MaterialDiffBody(ReceiptRequest):
    base: str = Field(pattern=r"^[a-f0-9]{32}$")
    kind: Literal["reference", "package", "lab"]
    source_project: str = Field(pattern=r"^[a-f0-9]{32}$")
    generation: str = Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")


def material_difference(service, token, project, body):
    from ..lab_material_diff import compare
    from ..portable_evidence import EvidencePackageError
    from .artifact_views import resolve
    from .evidence_imports import policy

    def authorized():
        with service.store.transaction() as db:

            def lab(ident, base):
                actor, _, backend, state = service.authorize(db, token, ident)
                if not state["lab"] or base != state["current"]:
                    fail("公開版を再確認してください。")
                generation_origin(
                    service,
                    db,
                    actor,
                    ident,
                    backend,
                    state["lab"]["lab_id"],
                    state["lab"]["generation_id"],
                )
                return backend

            target = lab(project, body.base)
            other = body.source_project
            if body.kind == "lab":
                peer = lab(other, body.generation)
            elif body.kind == "reference":
                peer, identity = reference_access(service, db, token, other)
                with peer.locked(readonly=True) as connection:
                    if peer.meta(connection)["id"] != identity:
                        fail("作成元を確認できません。")
            else:
                _, row = service.jobs.access(db, token, body.generation)
                if row["project"] != other:
                    fail("比較先を確認できません。", 403)
                peer = None
            return target, peer

    target, peer = authorized()
    args = [
        "alred",
        "project",
        "lab-material-diff",
        "--project-dir",
        str(target.root),
        "--base",
        body.base,
    ]
    if body.kind == "lab":
        options = dict(other=peer, candidate=body.generation)
        args += ["--other-lab-dir", str(peer.root), "--candidate", body.generation]
    elif body.kind == "reference":
        options = dict(source=peer, material_id=body.generation)
        args += [
            "--source-project-dir",
            str(peer.root),
            "--material-id",
            body.generation,
        ]
    else:
        source, _, manifest, _, _ = resolve(service.jobs, token, body.generation)
        opts = source.get("evidence_options", {})
        files = [
            f
            for f in manifest["files"]
            if f["path"].startswith("packages/") and f["path"].endswith(".tar.gz")
        ]
        if (
            source.get("kind") != "evidence-create"
            or opts.get("profile") != "digital-twin"
            or opts.get("config_content") != "sanitized"
            or opts.get("disclosure_preset") != "protected-preserve"
            or len(files) != 1
            or files[0]["size"] > policy(service.store.state)["archive_bytes"]
        ):
            fail("比較可能なラボ用資料を選択してください。", 422)
        _, _, _, entry, path = resolve(
            service.jobs, token, body.generation, files[0]["id"]
        )
        options = dict(archive=path, sha256=entry["sha256"])
        args += ["--archive", str(path), "--sha256", entry["sha256"]]
    try:
        result = compare(target, body.base, **options)
    except (EvidencePackageError, OSError, UnicodeError):
        fail("比較先の固定資料を照合できません。", 422)
    latest, other = authorized()
    if latest.root != target.root or (peer and peer.root != other.root):
        fail("比較先が変更されました。")
    with service.store.transaction() as db:
        actor = service.jobs.access(db, token)
        service.store.audit(
            db, actor["user_id"], "lab.material.diff", "success", project
        )
    return dict(data=result, cli=shlex.join(args))
