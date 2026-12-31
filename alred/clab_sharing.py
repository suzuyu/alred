"""Read local management records without contacting Docker or disclosing credentials."""

from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import re
from types import SimpleNamespace

from .clab_servers import ServerError
from .lab_lifecycle import Lifecycle
from .runtime_locks import LockError
from .webui.config import WebUIError, read_private


def _read(path):
    return json.loads(read_private(path, maximum=16 * 1024**2, single_link=True))


def records(store):
    """Index current management receipts, never audit requests or archived attempts."""
    root = Path(store).absolute().parent / "lab-lifecycle"
    result = {}
    try:
        if root.is_symlink() or (root / "smoke").is_symlink():
            raise ValueError
        if not root.exists():
            return result
        for path in root.iterdir():
            if not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
                continue
            record = _read(path)
            phase = record["phase"]
            ctx = record["context"]
            if (
                not all(
                    isinstance(ctx[k], str) and ctx[k]
                    for k in (
                        "server_id",
                        "project_id",
                        "lab_id",
                        "instance_id",
                        "transfer_id",
                    )
                )
                or type(ctx["server_revision"]) is not int
            ):
                raise ValueError
            if phase == "removed":
                continue
            if phase not in ("starting", "running"):
                raise ValueError
            result.setdefault(ctx["server_id"], []).append(
                dict(
                    project_id=ctx["project_id"],
                    lab=ctx["lab_id"],
                    instance=ctx["instance_id"],
                    transfer=ctx["transfer_id"],
                    phase=phase,
                    revision=ctx["server_revision"],
                )
            )
        smoke = root / "smoke"
        for path in smoke.iterdir() if smoke.exists() else ():
            if path.is_symlink() or not path.is_dir():
                raise ValueError
            if (path / "state.json").is_symlink():
                raise ValueError
            if not (path / "state.json").exists():
                continue
            record = _read(path / "state.json")
            if (
                not all(
                    isinstance(record[k], str) and record[k]
                    for k in ("server_id", "test_id", "project", "phase")
                )
                or type(record["revision"]) is not int
            ):
                raise ValueError
            if record["phase"] not in ("prepared", "removed"):
                from .clab_trials import PATTERNS

                pattern = record.get("pattern", "linux")
                if not isinstance(pattern, str):
                    raise ValueError
                result.setdefault(record["server_id"], []).append(
                    dict(
                        scope=record["project"],
                        lab=PATTERNS[pattern][0] if pattern in PATTERNS else "動作試験",
                        instance=record["test_id"],
                        phase=record["phase"],
                        revision=record["revision"],
                    )
                )
    except (OSError, ValueError, KeyError, TypeError, WebUIError) as exc:
        raise ServerError(
            "ラボ管理記録を照合できません。管理者が記録を確認してください。",
            "CLAB_SERVER_CONFLICT",
        ) from exc
    return result


def check_idle(store, servers):
    active = set(servers).intersection(records(store))
    if active:
        raise ServerError(
            "未撤去の管理ラボがあります（"
            + "、".join(sorted(active)[:5])
            + "）。「利用状況」を確認し、元の Project で撤去後に再確認してください。",
            "CLAB_SERVER_CONFLICT",
        )


@contextmanager
def changing(store, server_id, related=()):
    # Both the registration and the shared SSH definition can pin a transfer.
    servers = {server_id, *related}
    try:
        with ExitStack() as locks:
            for ident in sorted(servers):
                locks.enter_context(
                    Lifecycle(
                        SimpleNamespace(store=store), None, dict(id=ident), ""
                    ).exclusive()
                )
            check_idle(store, servers)
            yield
    except LockError as exc:
        raise ServerError(
            "ラボを操作中です。終了後に再確認してください。", "CLAB_SERVER_CONFLICT"
        ) from exc


def overview(db, store, servers, projects):
    try:
        entries = records(store)
    except ServerError as exc:
        for item in servers:
            item["usage_error"] = str(exc)
        return
    if not entries:
        for item in servers:
            item["labs"] = []
        return
    scopes = {p["ssh_identity"]: p["id"] for p in projects}
    observations = {}
    for row in db.execute("""SELECT json_extract(payload,'$.server.id'),project,
              json_extract(payload,'$.transfer_id'),updated,json_extract(result,'$.lab_transfer.observation')
              FROM jobs WHERE state='succeeded' AND json_extract(payload,'$.kind')='lab-transfer'
              AND json_extract(result,'$.lab_transfer.observation') IS NOT NULL
              ORDER BY updated DESC,rowid DESC LIMIT 5000"""):
        observations.setdefault(tuple(row[:3]), dict(at=row[3], **json.loads(row[4])))
    for item in servers:
        key = item["server"]["id"]
        item["labs"] = entries.get(key, [])
        for lab in item["labs"]:
            if "transfer" in lab:
                lab["scope"] = scopes.get(lab["project_id"])
                lab["observation"] = observations.get(
                    (key, lab["scope"], lab.pop("transfer"))
                )


def observed(report):
    if not report.get("managed") or not report.get("nodes"):
        return None
    nodes = report["nodes"]
    return dict(
        running=sum(n["state"] == "running" for n in nodes),
        total=len(nodes),
        usage=[
            dict(cpu=u["cpu"], memory=u["memory"]) for u in report.get("usage", [])[:64]
        ],
    )


def capacity(report):
    values = {
        key: report["system"].get(key)
        for key in ("cpu", "available_cpu", "memory_mib", "available_mib")
    }
    directory = report.get("directory") or {}
    if directory.get("status") == "適合" and directory.get("path") == report.get("capacity_path"):
        values["workspace_free_bytes"] = (report.get("capacity") or {}).get("free_bytes")
    values["docker_free_bytes"] = (report.get("docker_capacity") or {}).get("free_bytes")
    return values
