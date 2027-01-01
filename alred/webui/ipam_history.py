"""Health generations bounded by the current registry, role policy and artifact ACL."""

import json
from datetime import datetime, timezone
from pathlib import PurePosixPath

from ..ipam_health import attachment_index, observations, vtep_index
from ..schema import validate_document
from .artifact_sources import path_for
from .artifact_views import resolve, verified
from .config import WebUIError

MAX_FILE = 16 * 1024**2
MAX_TOTAL = 64 * 1024**2


def generation(snapshot, ident, rows, bindings, *, metadata_only=False, address=None):
    validate_document(snapshot, kind="HealthSnapshot")
    stamp = datetime.fromisoformat(snapshot["created_at"].replace("Z", "+00:00"))
    if not stamp.tzinfo:
        raise ValueError("snapshot timestamp")
    if metadata_only:
        return dict(
            at=stamp.astimezone(timezone.utc).isoformat(),
            facts=[],
            quality=[],
            success=[],
            identities=[],
        )
    facts, quality, identities = [], [], set()
    vteps = vtep_index(snapshot["hosts"], rows)
    attachments = attachment_index(snapshot["hosts"], rows)
    for name, fabric in rows.items():
        host = snapshot["hosts"].get(name, dict(profiles={}, sources={}))
        observations_for_host, sources = observations(
            fabric,
            name,
            bindings[name],
            host,
            vteps=vteps,
            attachments=attachments,
            address=address,
        )
        facts.extend(observations_for_host)
        quality.extend(sources)
        if any(
            s["source"] == "running_config" and s["status"] == "成功" for s in sources
        ):
            cfg = host["profiles"]["nxos-overlay"]["config"]
            for vrf, info in cfg.get("vrfs", {}).items():
                identities.add((fabric, vrf, info.get("l3vni")))
            for f in observations_for_host:
                if f["kind"] == "config":
                    identities.add((fabric, f["vrf"], f.get("l3vni")))
    return dict(
        id=ident,
        at=stamp.astimezone(timezone.utc).isoformat(),
        facts=facts,
        identities=list(identities),
        quality=quality,
        success=[[r["device"], r["source"]] for r in quality if r["status"] == "成功"],
    )


def _snapshot_entry(manifest, fabric, phase):
    """Follow the result pointer, never copied inputs or an arbitrary attempt."""
    if fabric is None:
        result = manifest["result_path"]
        root = "operations/"
    else:
        (child,) = [item for item in manifest["fabric_results"] if item["id"] == fabric]
        if child["state"] != "succeeded":
            return None
        result = child["result_path"]
        root = f"fabrics/{fabric}/operations/"
    report = "report" if phase == "after" else "before"
    if not result.startswith(root) or not result.endswith(
        f"/health/{report}/health-result.json"
    ):
        raise ValueError("result path")
    path = PurePosixPath(result).parents[1] / phase / "snapshot.json"
    (entry,) = [e for e in manifest["files"] if e["path"] == str(path)]
    return entry


def _read_job(
    jobs, token, ident, payload, rows, bindings, remaining, *, metadata_only, address
):
    combined = dict(
        id=ident, at=None, facts=[], quality=[], success=[], identities=[], _inputs=[]
    )
    issues = set()
    phase = "after" if payload.get("purpose") == "after" else "before"
    groups = payload.get("fabric_groups")
    fabrics = sorted(set(rows.values())) if groups else [None]
    manifest = None
    for fabric in fabrics:
        scope = f"Fabric {fabric} の" if fabric is not None else ""
        reason = "保存結果を照合できません"
        try:
            if manifest is None:
                _, _, manifest, _, _ = resolve(jobs, token, ident)
            selected = rows
            if fabric is not None:
                (group,) = [g for g in groups if g["id"] == fabric]
                selected = {name: fid for name, fid in rows.items() if fid == fabric}
                if not selected.keys() <= {r["hostname"] for r in group["rows"]}:
                    raise ValueError("fabric membership")
            reason = "収集結果から対象のスナップショットを特定できません"
            entry = _snapshot_entry(manifest, fabric, phase)
            if entry is None:
                issues.add(scope + "収集が完了していません")
                continue
            if entry["size"] > MAX_FILE:
                issues.add(
                    scope + "スナップショットが 1 件の読込上限（16 MiB）を超えました"
                )
                continue
            if entry["size"] > remaining:
                issues.add(
                    scope
                    + "スナップショットを含めると履歴の読込上限（合計 64 MiB）を超えます"
                )
                continue
            if entry["size"] < 0:
                raise ValueError("size")
            remaining -= entry["size"]
            reason = "保存ファイルの存在または整合性を確認できません"
            path = path_for(jobs.folder(ident, payload), entry)
            with verified(jobs, token, ident, path, entry) as stream:
                raw = stream.read(entry["size"] + 1)
            reason = "スナップショットの形式または収集段階が一致しません"
            snapshot = json.loads(raw)
            if not isinstance(snapshot, dict) or snapshot.get("phase") != phase:
                raise ValueError("phase")
            part = generation(
                snapshot,
                ident,
                selected,
                bindings,
                metadata_only=metadata_only,
                address=address,
            )
            combined["_inputs"].append(
                (fabric, entry["sha256"], sorted(selected.items()))
            )
        except (
            WebUIError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
        ) as exc:
            if isinstance(exc, WebUIError) and exc.status in (401, 403, 404):
                raise
            issues.add(scope + reason if manifest is not None else reason)
            if manifest is None:
                break
            continue
        combined["at"] = max(combined["at"] or "", part["at"])
        for key in ("facts", "quality", "success", "identities"):
            combined[key].extend(part[key])
    if issues:
        combined["incomplete"] = True
    return combined, issues, remaining


def history(jobs, token, project, state, fabrics, *, compact=False, address=None):
    if not fabrics:
        return [], []
    current = {r["hostname"]: r for r in state["rows"]}
    bindings = state["plan"]["device_registry"]["bindings"]
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        ids = [
            r[0]
            for r in db.execute(
                "SELECT id FROM (SELECT rowid AS seq,id,payload FROM jobs "
                "WHERE project=? AND state='succeeded' AND (actor=? OR ?) ORDER BY rowid DESC LIMIT 200) "
                "WHERE json_extract(payload,'$.kind') IN ('health-snapshot','managed-health') ORDER BY seq DESC",
                (project, actor["user_id"], bool(actor["system_admin"])),
            )
        ]
    result = []
    notices = set()
    remaining = MAX_TOTAL
    for ident in ids:
        if len(result) >= 20 or remaining <= 0:
            notices.add("履歴は直近の参照可能な範囲に限定しています。")
            break
        try:
            with jobs.store.transaction() as db:
                _, job = jobs.access(db, token, ident)
                payload = json.loads(job["payload"])
        except WebUIError as exc:
            if exc.status not in (403, 404):
                raise
            continue
        if (
            payload.get("kind")
            not in {
                "health-snapshot",
                "managed-health",
            }
            or payload.get("temporary")
            or payload.get("purpose") == "rollback"
        ):
            continue
        rows = {}
        for r in payload.get("rows", []):
            name = r["hostname"]
            if name not in current:
                continue
            assigned = set(current[name]["fabric_ids"])
            if not assigned & fabrics:
                continue
            if len(assigned) != 1:
                notices.add(
                    "機器と Fabric の対応が一意でないため履歴から除外しました。"
                )
                continue
            if any(current[name].get(k) != r.get(k) for k in ("ip", "device_type")):
                notices.add(
                    "接続先または機種が現在の機器台帳と異なる記録を除外しました。"
                )
                continue
            rows[name] = next(iter(assigned))
        if not rows:
            continue
        if payload.get("state", {}).get("current") != state["current"]:
            notices.add("機器台帳の世代が異なる収集結果を履歴から除外しました。")
            continue
        item, issues, remaining = _read_job(
            jobs,
            token,
            ident,
            payload,
            rows,
            bindings,
            remaining,
            metadata_only=compact and bool(result),
            address=address,
        )
        if result:
            label = "過去の収集分の一部を履歴から除外しました"
        elif item["at"]:
            label = "最新の収集分の一部で動的観測を確認できません"
        else:
            label = "最新の収集分で動的観測を確認できません"
        notices.update(f"{label}。{reason}。" for reason in issues)
        result.append(item)
    return list(reversed(result)), sorted(notices)
