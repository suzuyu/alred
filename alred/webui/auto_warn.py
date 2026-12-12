"""Intersect the approved WARN ceiling with current policy and pinned evidence."""

import json
from ..collection_catalog import encoded, sha
from .. import work_policy as core
from ..after_health_review import review, read
from ..health.profile import load_resolved_profiles
from .work_policy import effective
from .overlay_operations import OverlayOperations


def before_allowed(inventory, jobs, token, preparation, collected):
    """Compare fresh Before with the approved saved observation, never Config-only."""
    from . import overlay_advance
    from .offline_analysis import checked_bytes
    from .artifact_sources import path_for
    from pathlib import Path
    from ..project import load_text

    ops = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        _, payload, _, _ = overlay_advance.context(ops, db, actor, preparation)
        overlay_advance.validated(ops, db, actor, preparation)
        receipt = db.execute(
            "SELECT value FROM metadata WHERE key=?",
            ("overlay-advance:" + preparation,),
        ).fetchone()
        approved = (
            json.loads(receipt[0]).get("work_policy", {}).get("rules", [])
            if receipt
            else []
        )
        scopes, _ = jobs.iam._graph(db, actor["user_id"])
        current = effective(db, scopes, payload["scope_id"])["rules"]
        row = db.execute("SELECT * FROM jobs WHERE id=?", (collected["id"],)).fetchone()
        if not row or row["state"] != "succeeded":
            return False
        source = json.loads(row["payload"])
        if source.get("overlay_work") != preparation or not jobs.readable(
            db, actor["user_id"], source
        ):
            return False
        folder = jobs.folder(row["id"], source)
        result = json.loads(row["result"])
        manifest = json.loads(
            checked_bytes(
                folder / "artifacts.json", result["artifacts_sha256"], 3 * 1024**2
            )
        )
        files = {e["path"]: e for e in manifest["files"]}
        result_path = manifest.get("result_path")
        if not result_path or result_path not in files:
            return False

        def read(name):
            entry = files.get(name)
            if not entry:
                return None
            return load_text(
                checked_bytes(
                    path_for(folder, entry), entry["sha256"], 64 * 1024**2
                ).decode()
            )

        health = read(result_path)
        root = Path(result_path).parents[1]
        after = read((root / "before/snapshot.json").as_posix())
        resolved = read((root / "resolved-profiles.yaml").as_posix())
        before = payload.get("preparation_input", {}).get("snapshot", {})
        if not health or not after or not resolved:
            return False
        if any(c["result"] in {"FAIL", "UNKNOWN"} for c in health["checks"]):
            return False
        profiles = {
            r["name"]: r["source_sha256"] for r in resolved["spec"]["requested"]
        }
        warnings = [c for c in health["checks"] if c["result"] == "WARN"]
        return bool(warnings) and all(
            core.warn_allowed(
                c,
                phase="before",
                role=after["hosts"].get(c.get("host", ""), {}).get("role"),
                approved=approved,
                current=current,
                before_host=before.get("hosts", {}).get(c.get("host", ""), {}),
                after_host=after["hosts"].get(c.get("host", ""), {}),
                profiles=profiles,
            )
            for c in warnings
        )


def allowed(inventory, jobs, token, ident, *, phase):
    # A first Before has no same-operation earlier Snapshot for unchanged proof.
    # Never infer that proof from current Config or a changed profile.
    if phase != "after":
        return False
    ops = OverlayOperations(inventory, jobs)
    with jobs.store.transaction() as db:
        actor = jobs.access(db, token)
        row, payload, result, ws = ops.resolve(db, actor, ident)
        receipt = db.execute(
            "SELECT value FROM metadata WHERE key=?", ("overlay-approval:" + ident,)
        ).fetchone()
        ops.validated_approval(
            db,
            ident,
            row,
            payload,
            result,
            ws,
            json.loads(receipt[0]) if receipt else None,
        )
        ops.pinned(ident, payload, result, ws)
        from .after_health_review import authorize_read

        authorize_read(ops, db, actor, payload)
        scopes, _ = jobs.iam._graph(db, actor["user_id"])
        current = effective(db, scopes, payload["scope_id"])
        key = (
            ("overlay-advance:" + payload["preparation_job"])
            if payload.get("preparation_job")
            else ("overlay-approval:" + ident)
        )
        saved = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        approved = (
            json.loads(saved[0]).get("work_policy", {}).get("rules", [])
            if saved
            else []
        )
        checked = review(ws)
        if checked["blocking"] or checked["health"]["result"] != "WARN":
            return False
        root = ws.operation_root
        before = read(root, "health/before/snapshot.json")
        after = read(root, "health/after/snapshot.json")
        resolved = load_resolved_profiles(root / "health/resolved-profiles.yaml")
        profiles = {
            r["name"]: r["source_sha256"] for r in resolved["spec"]["requested"]
        }
        warnings = [c for c in checked["health"]["checks"] if c["result"] == "WARN"]
        return bool(warnings) and all(
            core.warn_allowed(
                c,
                phase=phase,
                role=after["hosts"].get(c.get("host", ""), {}).get("role"),
                approved=approved,
                current=current["rules"],
                before_host=before["hosts"].get(c.get("host", ""), {}),
                after_host=after["hosts"].get(c.get("host", ""), {}),
                profiles=profiles,
            )
            for c in warnings
        )
