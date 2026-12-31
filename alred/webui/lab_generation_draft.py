"""One private, revision-checked set of generation inputs per owner and Project."""

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .. import lab_delivery, lab_images, lab_composition
from ..secret_scan import is_secret_bearing_line
from ..project import load_text, yml, ProjectError
from .lab_projects import checked_parameters, fail, select_package


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Target(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
    revision: int = Field(ge=1)


class Build(Strict):
    scope: Literal["generate", "transfer", "start"]
    target: Target | None = None


class Network(Strict):
    server: str
    network: str
    revision: int = Field(ge=1)
    server_revision: int = Field(ge=1)
    manual: dict[str, str]


class Inputs(Strict):
    package_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    archive_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    lab_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    base: str | None
    subnet: str
    network: Network | None
    choice: Build
    hosts: list[str]
    manual: dict[Literal["cpu", "memory_mib"], int]
    overrides: dict[str, dict[Literal["cpu", "memory_mib"], int]]
    limits: dict[
        Literal[
            "cpu",
            "memory_mib",
            "disk_gib",
            "execution_gib",
            "cpu_ratio",
            "other_cpu",
            "reserve_cpu",
            "reserve_memory_mib",
            "reserve_disk_gib",
        ],
        float | int,
    ]
    image: str
    linux: str
    kind: str
    delivery: dict[str, str | bool]
    reproduction: dict[str, JsonValue] | None = None
    n9kv_startup: dict[Literal["batch", "minutes"], int] | None = None
    fabric: str
    infra: str
    fabrics_yaml: str
    parameters: str
    template: Target | None = None
    composition: dict[str, JsonValue] | None = None


class DraftRequest(Strict):
    action: Literal["save", "load"]
    version: int = Field(ge=0)
    revision: int = Field(ge=1)
    acknowledge_sensitive_config: bool = False
    inputs: Inputs | None = None


class DraftReply(Strict):
    version: int
    lab_id: str | None = None
    updated: float | None = None
    stale: bool = False
    inputs: Inputs | None = None


def _check_inputs(value):
    raw = value.model_dump_json()
    if len(raw.encode()) > 2 * 1024**2:
        fail("生成条件の下書きは 2 MiB 以下にしてください。", 422)
    try:
        for ref in (value.image, value.linux, value.kind):
            if ref:
                lab_images.image(ref)
        lab_delivery.policy(value.delivery)
        if value.reproduction is not None:
            from ..lab_reproduction import validate
            validate(value.reproduction)
        if value.n9kv_startup is not None:
            from ..lab_startup import validate as validate_startup
            validate_startup(value.n9kv_startup, len(value.hosts))
        if value.parameters:
            checked_parameters(value.parameters)
        if value.fabrics_yaml:
            load_text(yml(load_text(value.fabrics_yaml)))
        # Scan the decoded text too, including NX-OS lines inside multi-line YAML.
        for text in (
            value.parameters,
            value.fabrics_yaml,
            value.fabric,
            value.infra,
            value.subnet,
        ):
            if any(is_secret_bearing_line(line) for line in text.splitlines()):
                fail("秘密値を含む生成条件は保存できません。", 422)
        if value.composition is not None:
            lab_composition.parse(json.dumps(value.composition, ensure_ascii=False))
        if re.search(
            r'(?i)\b(?:password|passwd|token|secret|private[_ -]?key|authorization)\b\s*["\x27]?\s*[:=]|-----BEGIN .*PRIVATE KEY',
            raw.replace(r"\"", '"'),
        ):
            fail("秘密値を含む生成条件は保存できません。", 422)
    except ProjectError:
        fail(
            "Image、投入方式、追加構成、変換・Fabric 設定と秘密値の有無を確認してください。",
            422,
        )


def _slot(service, db, token, project, state, root, *, readonly):
    actor, scope, backend = service._project_access(
        db, token, project, readonly=readonly
    )
    if backend.root != root:
        fail("Project の登録先が変わりました。画面を開き直してください。")
    service._require_project(db, project, state)
    identity = [actor["user_id"], project, state["project"]["id"], str(backend.root)]
    key = (
        "lab-generation-draft:"
        + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    )
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    if row:
        cutoff = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("lab-draft-reset:" + project,)
        ).fetchone()
        if cutoff and json.loads(row[0])["revision"] <= int(cutoff[0]):
            row = None
    return (
        actor,
        scope,
        backend,
        state,
        key,
        json.loads(row[0]) if row else {"version": 0},
    )


def draft(service, token, project, body=None):
    # File validation and package parsing must not hold the Web DB writer lock.
    with service.store.read_snapshot() as db:
        _, _, backend = service._project_access(db, token, project, readonly=True)
    state = backend.inspect()
    with service.store.read_snapshot() as db:
        actor, scope, backend, state, key, saved = _slot(
            service, db, token, project, state, backend.root, readonly=True
        )
        old = saved.get("inputs", {})
        stale = bool(
            old
            and (
                old["base"] != state["current"]
                or saved["revision"] != scope["revision"]
            )
        )
        if body is None:
            return dict(
                version=saved["version"],
                updated=saved.get("updated"),
                lab_id=old.get("lab_id"),
                stale=stale,
            )
        service.jobs.iam._revision(scope, body.revision)
        if body.version != saved["version"]:
            fail("別の画面で下書きが更新されました。保存状態を再取得してください。")
        saving = body.action == "save"
        if saving != (body.inputs is not None) or (not saving and (not old or stale)):
            fail("下書きまたは基準台帳が変わりました。生成条件を確認してください。")
        value = body.inputs if saving else Inputs.model_validate(old)
        if value.base != state["current"] or (
            state.get("lab") and state["lab"]["lab_id"] != value.lab_id
        ):
            fail("基準台帳と Lab ID を確認してください。")
    _check_inputs(value)
    package = select_package(
        service.jobs,
        token,
        project,
        value.package_job,
        body.acknowledge_sensitive_config,
    )
    if package["archive_sha256"] != value.archive_sha256 or set(value.hosts) - set(
        package["hostnames"]
    ):
        fail("下書きの資料と選択機器が一致しません。")
    state = backend.inspect()
    with service.store.transaction() as db:
        current, latest, backend, state, slot, record = _slot(
            service, db, token, project, state, backend.root, readonly=False
        )
        if key != slot or saved != record or state["current"] != value.base:
            fail(
                "確認中に下書きまたは台帳が変わりました。保存状態を再取得してください。"
            )
        service.jobs.iam._revision(latest, body.revision)
        service.jobs.access(db, token, value.package_job)
        if state.get("lab"):
            from .virtual_lab import generation_origin

            generation_origin(
                service,
                db,
                current,
                project,
                backend,
                value.lab_id,
                state["lab"]["generation_id"],
            )
        from .lab_management import candidates, reservation_count

        if not value.network and reservation_count(
            db, state["project"]["id"], value.lab_id
        ):
            fail("管理 IP が予約されています。管理網と予約を確認してください。")
        target = value.choice.target
        if target:
            from ..clab_servers import get, ServerError

            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='clab_servers'"
            ).fetchone():
                fail("転送先の登録を確認してください。")
            try:
                row = get(db, target.id)
            except ServerError:
                fail("転送先の登録を確認してください。")
            if (
                not row["enabled"]
                or row["revision"] != target.revision
                or not set(row["allowed_projects"]).intersection({"*", project})
            ):
                fail("転送先の版または利用条件が変わりました。選び直してください。")
        if value.network:
            options = candidates(db, project, state["project"]["id"], value.lab_id)
            ref = value.network.model_dump(exclude={"manual"})
            if not any(
                all(o["profile"][k] == v for k, v in ref.items())
                for o in options["items"]
            ):
                fail(
                    "下書きの管理網の版または利用条件が変わりました。管理網を選び直してください。"
                )
        if saving:
            record = dict(
                version=body.version + 1,
                inputs=value.model_dump(),
                updated=service.store.clock(),
                revision=body.revision,
            )
            db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (slot, json.dumps(record, ensure_ascii=False, allow_nan=False)),
            )
        service.store.audit(
            db,
            current["user_id"],
            "lab.generation.draft." + body.action,
            "success",
            project,
        )
        return dict(
            version=record["version"],
            updated=record["updated"],
            lab_id=value.lab_id,
            inputs=None if saving else value,
        )
