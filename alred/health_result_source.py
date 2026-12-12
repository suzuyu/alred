"""Inspect portable CLI Health evidence without importing Web or opening devices."""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import stat

from .collection_catalog import CatalogError, encoded, sha
from .project import StrictLoader
from .operation import open_operation_workspace
from .schema import validate_document
from .health.profile import BUILTIN_PROFILES, _load_profile, resolve_profiles
import yaml


def fail(message):
    raise CatalogError("COLLECTION_RESULT_INPUT", message)


@contextmanager
def opened(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail("CLI 保存先に symlink は使用できません。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
        ):
            fail("CLI 保存ファイルの形式・所有者を確認してください。")
        yield stream
        if info != os.fstat(stream.fileno()):
            # atime may change when read; only content-relevant fields matter.
            end = os.fstat(stream.fileno())
            if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                end.st_size,
                end.st_mtime_ns,
                end.st_ctime_ns,
            ):
                fail("確認中に CLI 保存ファイルが変更されました。")


def read(path, maximum=64 * 1024**2):
    with opened(path) as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        fail("CLI 結果の構造化データが上限を超えています。")
    return data


def document(path, kind=None):
    value = yaml.load(read(path), Loader=StrictLoader)
    if not isinstance(value, dict):
        fail("CLI 結果の構造化データを確認してください。")
    if kind:
        validate_document(value, kind=kind)
    return value


def fingerprint(path, check=lambda: None, output=None):
    digest, size = hashlib.sha256(), 0
    with opened(path) as stream:
        while chunk := stream.read(1024**2):
            check()
            digest.update(chunk)
            size += len(chunk)
            if output:
                output.write(chunk)
    return dict(sha256=digest.hexdigest(), size=size)


def inspect(service, fabric_id, change_id, phase):
    if phase not in {"before", "after"}:
        fail("phase は before または after を指定してください。")
    fabric = service.project.path("fabrics/" + fabric_id)
    root = fabric / "operations"
    # Bound index and metadata reads before calling the existing workspace resolver.
    index = root / ".index" / (change_id + ".yaml")
    from .operation import validate_change_id

    try:
        validate_change_id(change_id)
    except ValueError as exc:
        raise CatalogError(
            "COLLECTION_RESULT_INPUT",
            "change ID の形式を確認してください。path は指定できません。",
        ) from exc
    location = document(index, "OperationLocation")
    relative = Path(location["spec"]["relative_path"])
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or location["spec"]["state"] != "live"
    ):
        fail(
            "公開された live Operation を指定してください。archive は先に CLI で復元してください。"
        )
    metadata = document(root / relative / "metadata.yaml", "OperationMetadata")
    workspace = open_operation_workspace(root, change_id)
    operation = workspace.operation_root
    if workspace.lock_path.exists():
        fail("CLI の Operation は実行中です。終了してから確認してください。")
    spec = metadata["spec"]
    for entry in spec["phases"].values():
        if entry.get("status") in {"running", "pending"}:
            fail("CLI に未完了の phase があります。")
    if spec["phases"].get(phase, {}).get("status") not in {
        "completed",
        "completed_with_warnings",
    }:
        fail("CLI phase が正常に公開されていません。失敗・途中結果は取込できません。")
    health = operation / "health"
    snapshot = document(health / phase / "snapshot.json", "HealthSnapshot")
    manifest = document(
        health / phase / "collection-manifest.yaml", "CollectionManifest"
    )
    context = document(health / "execution-context.yaml", "HealthCheckExecutionContext")
    result_phase = "report" if phase == "after" else "before"
    result = document(health / result_phase / "health-result.json", "HealthResult")
    resolved = document(
        health / "resolved-profiles.yaml", "ResolvedHealthCheckProfiles"
    )
    current = None
    if phase == "before":
        current = document(health / phase / "current.json", "HealthPhaseCurrent")
        attempt = health / phase / "attempts" / current["attempt_id"]
        if (
            not attempt.is_relative_to(health / phase / "attempts")
            or ".." in attempt.parts
        ):
            fail("CLI attempt の参照が不正です。")
        attempt_result = document(attempt / "result.json", "HealthPhaseAttempt")
        if (
            current["attempt_id"] != spec["phases"][phase]["current_attempt"]
            or attempt_result["status"] != "COMPLETED"
            or current["snapshot_sha256"].removeprefix("sha256:")
            != sha(read(health / phase / "snapshot.json"))
            or read(attempt / "snapshot.json") != read(health / phase / "snapshot.json")
        ):
            fail("CLI の current・attempt・Snapshot が一致しません。")
    elif spec["phases"].get("compare", {}).get("status") not in {
        "completed",
        "completed_with_warnings",
    }:
        fail("CLI after の比較結果が完了していません。")
    if (
        snapshot["change_id"] != change_id
        or snapshot["phase"] != phase
        or result["change_id"] != change_id
        or manifest["metadata"]["change_id"] != change_id
    ):
        fail("CLI 結果の change ID・phase が一致しません。")
    if (
        context["spec"]["input_mode"] != "collect"
        or context["spec"]["collection"]["transport"] != "ssh"
    ):
        fail("現在は SSH で機器収集した CLI Health 結果に対応しています。")
    inventory = context["spec"]["inventory"]
    if inventory["sha256"].removeprefix("sha256:") != sha(read(fabric / "hosts.yaml")):
        fail("CLI 収集時の hosts と公開 Fabric 台帳が一致しません。")
    names = sorted(snapshot["hosts"])
    if (
        not names
        or set(names) != set(manifest["spec"]["hosts"])
        or set(names) != set(context["spec"]["collection"]["target_hosts"])
    ):
        fail("CLI の収集対象・Snapshot・Manifest が一致しません。")
    rows = []
    for name in names:
        row = service.rows.get(name)
        observed = snapshot["hosts"][name]
        collected = manifest["spec"]["hosts"][name]
        if (
            not row
            or fabric_id not in row["fabric_ids"]
            or row["ip"] != observed["address"]
            or row["ip"] != collected["address"]
            or row["device_type"] != "nxos"
        ):
            fail("CLI の対象機器が公開 Fabric 台帳と一致しません。")
        rows.append(row)
    profiles, hashes = [], {}
    for profile in resolved["spec"]["requested"]:
        name = profile["ref"]
        if (
            profile["type"] != "builtin"
            or name not in BUILTIN_PROFILES
            or _load_profile(name)[3] != profile["source_sha256"]
        ):
            fail("CLI の profile が現行の組み込み定義と一致しません。")
        profiles.append(name)
        hashes[name] = profile["source_sha256"]
    if (
        snapshot["profile_sha256"] != resolved["spec"]["resolved"]["effective_sha256"]
        or result["profile_sha256"] != snapshot["profile_sha256"]
    ):
        fail("CLI 結果の profile hash が一致しません。")
    expected_profiles = resolve_profiles(
        profiles,
        change_id=change_id,
        resolved_at=datetime.fromisoformat(snapshot["created_at"]),
        timezone=snapshot["timezone"],
    )
    if (
        expected_profiles["spec"]["resolved"]["effective_sha256"]
        != snapshot["profile_sha256"]
    ):
        fail("CLI の確定 profile 本文が現行の定義と一致しません。")
    files = []
    for base, dirs, filenames in os.walk(operation, followlinks=False):
        if any((Path(base) / d).is_symlink() for d in dirs):
            fail("CLI 保存先に symlink は使用できません。")
        for filename in sorted(filenames):
            path = Path(base) / filename
            rel = path.relative_to(operation).as_posix()
            if rel not in {"metadata.yaml", "execution.json"} and not rel.startswith(
                "health/"
            ):
                continue
            files.append(dict(path=rel, **fingerprint(path)))
            if len(files) > 100000:
                fail("CLI 成果物が多すぎます。Operation を分割してください。")
    by_path = {f["path"]: f for f in files}
    for host in manifest["spec"]["hosts"].values():
        for command in host["commands"].values():
            path = Path(command["file"])
            path = path if path.is_absolute() else fabric / path
            if ".." in path.parts or not path.is_relative_to(operation):
                fail("CLI raw の参照が Operation の外側です。")
            entry = by_path.get(path.relative_to(operation).as_posix())
            if not entry or entry["sha256"] != command["sha256"].removeprefix(
                "sha256:"
            ):
                fail("CLI raw の hash が Manifest と一致しません。")
    definitions = {}
    refs = {
        key: context["spec"].get(key)
        for key in ("inventory", "policy", "sites", "mappings", "description_rules")
    }
    if (health / "resolved-roles.yaml").exists():
        roles = document(health / "resolved-roles.yaml", "ResolvedRoles")
        refs["roles"] = roles["spec"]["source"]
    for key, ref in refs.items():
        if ref:
            path = Path(ref["path"])
            if not path.is_relative_to(service.project.root) or ".." in path.parts:
                fail("CLI 定義は Project 配下に配置してください。")
            raw = read(path, 16 * 1024**2)
            if sha(raw) != ref["sha256"].removeprefix("sha256:"):
                fail("CLI 実行後に定義ファイルが変更されています。")
            definitions[key] = raw.decode("utf-8")
    # Metadata can be replaced atomically while hashing large raw files.
    for path, value in [
        (operation / "metadata.yaml", metadata),
        (health / phase / "snapshot.json", snapshot),
        (health / phase / "collection-manifest.yaml", manifest),
        (health / "execution-context.yaml", context),
        (health / "resolved-profiles.yaml", resolved),
        (health / result_phase / "health-result.json", result),
        (index, location),
    ]:
        if document(path) != value:
            fail("確認中に CLI 結果が更新されました。完了後に再確認してください。")
    if current is not None and document(health / phase / "current.json") != current:
        fail("確認中に CLI current が更新されました。")
    complete = all(h["status"] == "success" for h in manifest["spec"]["hosts"].values())
    reusable = (
        phase == "before"
        and spec["purpose"] == "change"
        and complete
        and "after" not in spec["phases"]
    )
    value = dict(
        schema_version=1,
        project_root=str(service.project.root),
        current=service.state["current"],
        fabric_id=fabric_id,
        change_id=change_id,
        phase=phase,
        operation=str(operation),
        relative_operation=relative.as_posix(),
        location=location,
        rows=rows,
        profiles=profiles,
        profile_hashes=hashes,
        purpose="after"
        if phase == "after"
        else "before"
        if spec["purpose"] == "change"
        else "inspection",
        files=sorted(files, key=lambda f: f["path"]),
        definitions=definitions,
        context=context,
        result_relative="health/" + result_phase + "/health-result.json",
        assessment=result["result"],
        counts=result["counts"],
        started_at=result["started_at"],
        completed_at=result["completed_at"],
        reusable_before=reusable,
    )
    return dict(value, fingerprint=sha(encoded(value)))
