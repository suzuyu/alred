"""Lab composition input and revision-checked Project drafts shared by CLI and Web."""

from __future__ import annotations

import json
from pathlib import Path
import re
import secrets
import time

from . import lab_policy, lab_sizing
from .lab_project_diff import read_generation
from .lab_project_sources import verify_source
from .portable_evidence import (
    _inspect_imported_evidence_directory,
    resolve_imported_digital_twin,
)
from .project import ProjectError, digest, encoded, fail, fields, key, load_text, title
from .secret_scan import is_secret_bearing_line

KIND = "LabComposition"
VERSION = "alred/v1"
INVALID = "PROJECT_LAB_COMPOSITION"
CONFLICT = "PROJECT_CONFLICT"
INTEGRITY = "PROJECT_INTEGRITY"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
ROLE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
SECTIONS = ("nodes", "links", "bundles", "roles", "profiles", "functions")


def require(condition, message, code=INVALID):
    if not condition:
        fail(message, code)


def identifier(value):
    require(
        isinstance(value, str) and NAME.fullmatch(value),
        "機器名または参照 ID が不正です。",
    )
    return value


def unique(values, label):
    require(
        isinstance(values, list) and len(values) <= 10000,
        f"{label} は 10000 件以内の一覧で指定してください。",
    )
    require(
        len({identifier(v).lower() for v in values}) == len(values),
        f"{label} が重複しています。",
    )


def _role(value):
    require(
        isinstance(value, str) and len(value) <= 64 and ROLE.fullmatch(value),
        "Role・Function は小文字の英数字とハイフンで指定してください。",
    )


def _expectations(values):
    require(isinstance(values, dict), "機能ごとに期待値を指定してください。")
    for name, value in values.items():
        _role(name)
        require(
            value in ("required", "optional", "forbidden"), "機能の期待値が不正です。"
        )


def _revision(value):
    require(type(value) is int and value > 0, "正の整数で版を指定してください。")
    return value


def _node(item):
    fields(
        item,
        (
            "id",
            "hostname",
            "copied_from",
            "image",
            "os_version",
            "disk_gib",
            "kind",
            "management",
            "role",
            "site",
            "fabric",
            "profile",
            "config_mode",
            "config",
            "preset",
            "features",
            "values",
            "pair",
            "allocation",
            "functions",
        ),
    )
    if "pair" in item:
        identifier(item["pair"])
    if "copied_from" in item:
        identifier(item["copied_from"])
    if item.get("hostname", "") != "":
        identifier(item["hostname"])
    from .lab_composition_platforms import spec_kind

    spec_kind(item)
    require(
        item.get("management", "managed") in ("managed", "simulation"),
        "管理区分を確認してください。",
    )
    require(
        item.get("config_mode", "basic") in ("basic", "manual", "templates"),
        "Config の指定方法を確認してください。",
    )
    require(
        isinstance(item.get("config", ""), str), "Config は文字列で指定してください。"
    )
    for field in ("site", "fabric"):
        if field in item:
            key(item[field])
    if "role" in item:
        _role(item["role"])
    if "profile" in item:
        p = item["profile"]
        fields(p, ("id", "revision"))
        key(p.get("id"))
        _revision(p.get("revision"))
    if "preset" in item:
        require(
            item["preset"] in ("minimum", "recommended"), "割当プリセットが不正です。"
        )
    lab_sizing.allocation(item.get("allocation", {}))
    _expectations(item.get("functions", {}))


def _definition(section, item):
    if section == "nodes":
        _node(item)
    elif section == "links":
        fields(item, ("id", "a", "b", "mode", "features", "values"))
        require(
            not item["id"].startswith(("base-", "suggest-")),
            "基準・候補の結線 ID は予約済みです。",
        )
        require(
            item.get("mode", "cable-only") in ("cable-only", "l2", "l3"),
            "結線方式を確認してください。",
        )
        for side in ("a", "b"):
            endpoint = item.get(side, {})
            fields(endpoint, ("node", "port", "confirm_sha256"))
            if "confirm_sha256" in endpoint:
                require(
                    isinstance(endpoint["confirm_sha256"], str)
                    and re.fullmatch(r"[a-f0-9]{64}", endpoint["confirm_sha256"]),
                    "ポート設定の確認値が不正です。",
                )
            if "node" in endpoint:
                identifier(endpoint["node"])
            if "port" in endpoint:
                require(
                    isinstance(endpoint["port"], str) and len(endpoint["port"]) <= 64,
                    "ポート名を確認してください。",
                )
    elif section == "bundles":
        fields(item, ("id", "a", "b", "members", "mode", "features", "values"))
        unique(item.get("members", []), "メンバー")
        require(
            item.get("mode", "lacp") in ("lacp", "static"),
            "集約方式を確認してください。",
        )
        for side in ("a", "b"):
            endpoint = item.get(side, {})
            fields(endpoint, ("node", "number"))
            if "node" in endpoint:
                identifier(endpoint["node"])
            if "number" in endpoint:
                lab_sizing.integer(endpoint["number"], 1, 4096)
    else:
        _role(item["id"])
        if "label" in item:
            title(item["label"])
        if section == "functions":
            fields(item, ("id", "label"))
        elif section == "profiles":
            fields(
                item,
                ("id", "label", "revision", "role", "functions", "features", "values"),
            )
            _revision(item.get("revision"))
            _role(item.get("role"))
            _expectations(item.get("functions", {}))
        else:
            fields(
                item,
                (
                    "id",
                    "label",
                    "priority",
                    "startswith",
                    "endswith",
                    "contains",
                    "functions",
                ),
            )
            lab_sizing.integer(item.get("priority", 0))
            for field in ("startswith", "endswith", "contains"):
                unique(item.get(field, []), "判定条件")
            _expectations(item.get("functions", {}))


def _scan(value):
    if isinstance(value, str):
        require(
            all(not is_secret_bearing_line(line) for line in value.splitlines()),
            "秘密値を除去してから保存してください。",
        )
    elif isinstance(value, dict):
        for item in value.values():
            _scan(item)
    elif isinstance(value, list):
        for item in value:
            _scan(item)


def parse(text):
    """Validate the wire format. Incomplete edits may be saved, never generated."""
    try:
        import yaml

        require(
            isinstance(text, str) and len(text.encode()) <= 2 * 1024**2,
            "構成定義のサイズを確認してください。",
        )
        require(
            not any(
                isinstance(t, (yaml.tokens.TagToken, yaml.tokens.AnchorToken))
                for t in yaml.scan(text)
            ),
            "タグやアンカーを使用できません。",
        )
        doc = load_text(text)
    except (UnicodeError, OverflowError, ValueError, yaml.YAMLError) as exc:
        if isinstance(exc, ProjectError):
            raise
        fail("構成定義の文字列または数値を確認してください。", INVALID)
    fields(doc, ("api_version", "kind", "metadata", "spec"))
    require(
        doc.get("api_version") == VERSION,
        "未対応の構成定義です。",
        "SCHEMA_UNSUPPORTED",
    )
    require(doc.get("kind") == KIND, "LabComposition を指定してください。")
    meta = doc.get("metadata")
    fields(meta, ("name", "revision", "draft_id"))
    if "draft_id" in meta:
        key(meta["draft_id"])
    title(meta.get("name"))
    _revision(meta.get("revision"))
    spec = doc.get("spec")
    fields(
        spec,
        (
            *SECTIONS,
            "selected",
            "base",
            "removed_links",
            "endpoints",
            "kind_options",
            "templates",
            "parameters",
            "pools",
            "reserved",
            "assignments",
        ),
    )
    base = spec.get("base")
    fields(base, ("material_id", "generation_id"))
    require(
        isinstance(base.get("material_id"), str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+:-]{0,511}", base["material_id"]),
        "資料 ID を確認してください。",
    )
    if base.get("generation_id") is not None:
        key(base["generation_id"])
    unique(spec.get("selected"), "再現対象")
    require(spec["selected"], "再現する機器を選択してください。")
    unique(spec.get("removed_links", []), "除去する結線")
    if "kind_options" in spec:
        from .lab_kind_options import options
        options(spec["kind_options"])
    endpoints = spec.get("endpoints", {})
    fields(endpoints, ("linux_csv", "kind_cluster_csv", "image_profile"))
    require(
        all(isinstance(s, str) for s in endpoints.values()),
        "Endpoint の各定義は文字列で指定してください。",
    )
    for section in SECTIONS:
        rows = spec.get(section, [])
        require(
            isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
            f"{section} の一覧を確認してください。",
        )
        unique([row.get("id") for row in rows], section)
        for row in rows:
            _definition(section, row)
    unique(spec["selected"] + [row["id"] for row in spec.get("nodes", [])], "機器 ID")
    from .lab_composition_templates import validate

    validate(spec)
    _scan(doc)
    require(
        len(encoded(doc).encode()) <= 2 * 1024**2 - 16384,
        "構成定義のサイズが大きすぎます。",
    )
    return doc


def _state(project, db, lab_id, expected_project=None):
    key(lab_id)
    state = project._inspect(db)
    meta = state["project"]
    require(
        meta.get("backend") == "containerlab" and meta["environment"].lower() == "lab",
        "専用 Lab Project が必要です。",
        "PROJECT_LAB_BACKEND",
    )
    require(
        not expected_project or expected_project == meta["id"],
        "Project が変更されました。",
        CONFLICT,
    )
    require(
        not state.get("lab") or state["lab"]["lab_id"] == lab_id,
        "公開済み Lab ID と一致しません。",
        CONFLICT,
    )
    return state


def check_generation_material(base, source, supplied):
    require(
        supplied["manifest_sha256"] == source["package_manifest_sha256"]
        or (
            source["package_id"] != base["material_id"]
            and supplied["package_id"] == base["material_id"]
        ),
        "更新候補と基準世代の資料 ID を確認してください。",
        CONFLICT,
    )


def check_material(doc, package_id, configs):
    require(package_id == doc["spec"]["base"]["material_id"], "資料 ID が一致しません。", CONFLICT)
    require(set(doc["spec"]["selected"]) <= configs.keys(), "対象機器の Config が資料にありません。")


def evidence(project, lab_id, doc, directory=None, *, acknowledged=False):
    """Bind to the selected verified import or to an immutable local generation."""
    base = doc["spec"]["base"]
    generation = base.get("generation_id")
    if generation:
        root, source = verify_source(project, lab_id, generation)
        state = read_generation(project, lab_id, generation)["state"]
        if directory is not None:
            directory = Path(directory).absolute()
            supplied = _inspect_imported_evidence_directory(directory)
            check_generation_material(base, source, supplied)
        else:
            directory = root / "inputs/evidence" / source["package_id"]
    else:
        require(directory is not None, "初回の資料には検証済みの取込先が必要です。")
        directory = Path(directory).absolute()
    require(
        directory.resolve() == directory, "取込先は実ディレクトリを指定してください。"
    )
    info = _inspect_imported_evidence_directory(directory)
    _, configs, _ = resolve_imported_digital_twin(
        directory, acknowledge_sensitive_config=acknowledged
    )
    check_material(doc, info["package_id"], configs)
    return dict(
        material_id=info["package_id"],
        manifest_sha256=info["manifest_sha256"],
        generation_id=generation,
        generation_sha256=digest(encoded(state)) if generation else None,
    )


def _record(db, project_id, lab_id, draft_id):
    key(draft_id)
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("lab.composition." + draft_id,)
    ).fetchone()
    require(row is not None, "指定した下書きがありません。", "PROJECT_NOT_FOUND")
    try:
        data = json.loads(row[0])
        valid = (
            data["schema_version"] == 1
            and data["draft_id"] == draft_id
            and data["project_id"] == project_id
            and data["lab_id"] == lab_id
            and data["revision"] == data["document"]["metadata"]["revision"]
            and type(data["revision"]) is int
            and db.execute(
                "SELECT plan_id FROM audit WHERE action=? ORDER BY rowid DESC LIMIT 1",
                ("lab.composition.save." + draft_id,),
            ).fetchone()[0]
            == digest(row[0])
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    require(valid, "下書きの保存記録が一致しません。", INTEGRITY)
    return data


def show(project, lab_id, draft_id, *, expected_project=None):
    with project.locked(readonly=True) as db:
        state = _state(project, db, lab_id, expected_project)
        return _record(db, state["project"]["id"], lab_id, draft_id)


def save(
    project,
    lab_id,
    text,
    *,
    actor,
    directory=None,
    acknowledged=False,
    draft_id=None,
    expected_revision=None,
    expected_project=None,
    check=lambda: None,
    receiving=None,
):
    doc = parse(text)
    supplied = doc["metadata"].pop("draft_id", None)
    require(
        supplied is None or supplied == draft_id,
        "保存先の下書き ID が異なります。",
        CONFLICT,
    )
    check()
    with project.locked(readonly=True) as db:
        state = _state(project, db, lab_id, expected_project)
        project_id = state["project"]["id"]
        policy = lab_policy.allow_update(db)
    binding = evidence(project, lab_id, doc, directory, acknowledged=acknowledged)
    with project.locked() as db:
        current = _state(project, db, lab_id, project_id)
        lab_policy.allow_update(db, policy)
        require(
            not current["drift"]
            and not current["pending"]
            and current["current"] == state["current"],
            "公開状態が変わりました。再確認してください。",
            CONFLICT,
        )
        if receiving is not None:
            from .lab_composition_transfer import conflicts

            require(
                receiving == binding
                and binding["generation_id"]
                == (current.get("lab") or {}).get("generation_id"),
                "受取先の資料または世代が変更されました。",
                CONFLICT,
            )
            conflicts(db, project_id, lab_id, doc)
            from .lab_composition_allocations import conflict, ledger, claims

            assignments = doc["spec"].get("assignments", {})
            held = claims(project, db, current["current"], lab_id)
            if current["current"]:
                held = {
                    **project._plan(db, current["current"]).get("lab_assignments", {}),
                    **held,
                }
            conflict(assignments, ledger(project, project_id))
            for owner, value in assignments.items():
                conflict({owner: value}, [v for k, v in held.items() if owner != k])
                require(
                    owner not in held or held[owner] == value,
                    f"{owner} の割当は受取先で異なります。",
                    CONFLICT,
                )
        if draft_id is not None:
            old = _record(db, project_id, lab_id, draft_id)
            from .lab_composition_templates import validate

            validate(doc["spec"], old["document"]["spec"])
            require(
                type(expected_revision) is int
                and old["revision"] == expected_revision == doc["metadata"]["revision"],
                "下書きが更新されました。再読込してください。",
                CONFLICT,
            )
            require(
                old["binding"] == binding,
                "資料を変更する場合は新しい下書きを作成してください。",
                CONFLICT,
            )
            doc["metadata"]["revision"] += 1
        else:
            require(
                expected_revision is None and doc["metadata"]["revision"] == 1,
                "新しい下書きは初版で保存してください。",
            )
            draft_id = secrets.token_hex(16)
        result = dict(
            schema_version=1,
            project_id=project_id,
            lab_id=lab_id,
            draft_id=draft_id,
            revision=doc["metadata"]["revision"],
            document=doc,
            binding=binding,
            base_plan=state["current"],
            policy_revision=policy,
        )
        value = encoded(result)
        project.capacity(len(value.encode()) * 3 + 65536)
        check()
        db.execute(
            "INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
            ("lab.composition." + draft_id, value),
        )
        db.execute(
            "INSERT INTO audit VALUES(?,?,?,?)",
            (time.time(), actor, "lab.composition.save." + draft_id, digest(value)),
        )
        db.commit()
    return result


def check_draft(db, project_id, lab_id, draft):
    record = _record(db, project_id, lab_id, draft["draft_id"])
    require(
        record["revision"] == draft["revision"]
        and record["binding"] == draft["binding"],
        "下書きが変更されました。再読込してください。",
        CONFLICT,
    )
