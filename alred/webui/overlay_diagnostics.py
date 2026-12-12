"""Authorize fixed saved Snapshot pairs and run isolated Overlay diagnostics."""

import argparse
import hashlib
import json
from pathlib import Path
import shlex
from types import SimpleNamespace

from .collection_exports import CollectionExports, read_confirmation, failure
from .saved_results import SavedResults
from .artifact_views import resolve, verified
from .artifact_sources import path_for
from .offline_analysis import checked_bytes, publish
from .config import atomic_private, private_directory, WebUIError
from .audit_usage import require_capacity
from ..collection_catalog import encoded
from ..overlay_diagnostics import standalone
from ..schema import validate_document
from ..health.overlay_evaluator import OverlayEvaluationError
from ..health.overlay import OverlayDiscoveryError
from ..project import load_text
from ..overlay_render import resolve_changeset


MAX_SNAPSHOT = 64 * 1024**2


def snapshot_entries(manifest, prefix, fabric_id=None):
    """Bind to the selected published result, never a retry's historical copy."""
    result_path = manifest.get("result_path")
    if fabric_id:
        results = [r for r in manifest.get("fabric_results", []) if r.get("id") == fabric_id and r.get("state") == "succeeded"]
        if len(results) != 1:
            failure("選択 Fabric の公開済み結果参照を一意に確認できません。", 409)
        result_path = results[0].get("result_path")
    suffix = "/health/report/health-result.json"
    if not isinstance(result_path, str) or not result_path.startswith(prefix) or not result_path.endswith(suffix):
        failure("選択結果の Operation 参照を確認できません。成果物の結果参照を確認してください。", 409)
    relative = Path(result_path)
    if relative.is_absolute() or ".." in relative.parts or "\\" in result_path:
        failure("選択結果の Operation 参照が不正です。", 409)
    operation = result_path[:-len(suffix)]
    entries = {}
    for phase in ("before", "after"):
        matches = [f for f in manifest["files"] if f["path"] == operation + "/health/" + phase + "/snapshot.json"]
        if not matches:
            failure(f"選択結果に {phase} の Snapshot がありません。対応する収集結果と成果物を確認してください。", 409)
        if len(matches) != 1:
            failure(f"選択結果の {phase} Snapshot 参照が重複しています。成果物 Manifest を確認してください。", 409)
        if matches[0]["size"] > MAX_SNAPSHOT:
            failure(f"{phase} Snapshot が表示・診断上限を超えています（{matches[0]['size']} bytes／上限 64 MiB）。対象を分割してください。", 413)
        entries[phase] = matches[0]
    return entries


def validate_expected(text, snapshot):
    document = load_text(text)
    validate_document(document, kind="OverlayChangeSet")
    if (
        document["metadata"]["source"] != "declared"
        or document["metadata"]["change_id"] != snapshot["change_id"]
    ):
        failure(
            "期待値には同じ変更 ID と metadata.source: declared を指定してください。"
        )
    targets = resolve_changeset(document, require_bgp_address_families=False)
    if not targets or not set(targets).issubset(snapshot["hosts"]):
        failure("期待値の対象機器を含む before／after を選択してください。")
    return hashlib.sha256(text.encode()).hexdigest()


class OverlayDiagnostics(CollectionExports):
    kind = "overlay-diagnostics"
    permission = "secret_read"
    audit_prefix = "overlay.diagnostics"

    def plan(self, service, rows, body):
        return dict(snapshot=dict(entries=[]), rows=rows, excluded=[])

    def prepare(self, token, project, body):
        reader = SavedResults(self.jobs, project, body.scope_id, sensitive=True)
        source, result, manifest, _, _ = resolve(reader, token, body.after_job)
        if source.get("purpose") != "after":
            failure(
                "before と after を含む、正常性確認 after の結果を選択してください。"
            )
        source_folder = self.jobs.folder(body.after_job, source)
        prefix = "operations/"
        if source.get("fabric_groups"):
            if body.fabric_id not in {g["id"] for g in source["fabric_groups"]}:
                failure("診断する Fabric を選択してください。")
            prefix = "fabrics/" + body.fabric_id + "/operations/"
        elif body.fabric_id:
            failure("単一 Fabric の結果では Fabric ID を追加指定しないでください。")
        entries = snapshot_entries(manifest, prefix, body.fabric_id)
        snapshots = {}
        for phase in ("before", "after"):
            entry = entries[phase]
            path = path_for(source_folder, entry)
            with verified(reader, token, body.after_job, path, entry) as stream:
                raw = stream.read(64 * 1024**2 + 1)
            snapshot = json.loads(raw)
            validate_document(
                snapshot, kind="HealthSnapshot", allow_unknown_fields=True
            )
            snapshots[phase] = snapshot
        before, after = snapshots["before"], snapshots["after"]
        if (
            before["phase"] != "before"
            or after["phase"] != "after"
            or before["change_id"] != after["change_id"]
            or before["profile_sha256"] != after["profile_sha256"]
            or set(before["hosts"]) != set(after["hosts"])
        ):
            failure("Snapshot の目的・変更 ID・profile・対象機器が一致しません。")
        if not after["hosts"] or any(
            "nxos-overlay" not in h["profiles"] for h in after["hosts"].values()
        ):
            failure("nxos-overlay を含む before／after の収集結果が必要です。")
        expected = getattr(body, "change_set", None)
        expected_hash = (
            validate_expected(expected, after) if expected is not None else None
        )
        reply = super().prepare(
            token,
            project,
            SimpleNamespace(scope_id=body.scope_id, hostnames=list(after["hosts"])),
        )
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        if payload["state"]["current"] != source["state"]["current"]:
            failure(
                "元の収集結果と公開台帳版が異なります。現在の台帳で収集し直してください。"
            )
        payload["required_scopes"] += source["required_scopes"]
        payload["source_bytes"] = sum(e["size"] for e in entries.values())
        payload["overlay_source"] = dict(
            job_id=body.after_job,
            folder=str(source_folder),
            entries=entries,
            manifest_sha256=result["artifacts_sha256"],
            change_id=after["change_id"],
        )
        payload["overlay_expected"] = dict(text=expected, sha256=expected_hash)
        require_capacity(
            self.store, additional_bytes=payload["source_bytes"] * 3 + 1024**2
        )
        fixed_bytes = encoded(fixed)
        if len(fixed_bytes) > 4 * 1024**2:
            path.unlink(missing_ok=True)
            path.with_suffix(".plan").unlink(missing_ok=True)
            failure(
                "期待値を含む確認データが 4 MiB を超えています。対象を分割してください。",
                413,
            )
        atomic_private(path, fixed_bytes)
        reply.pop("cli", None)
        reply.update(
            source_bytes=payload["source_bytes"],
            source_job=body.after_job,
            change_id=after["change_id"],
            hosts=sorted(after["hosts"]),
            expected_sha256=expected_hash,
            snapshots={
                phase: dict(path=e["path"], sha256=e["sha256"], collected_at=snapshots[phase].get("created_at"))
                for phase, e in entries.items()
            },
        )
        return reply


def execute(folder, payload, check):
    from ..project_collections import ProjectCollections

    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("公開台帳が変更されています。診断入力を再確認してください。")
    source = payload["overlay_source"]
    root = Path(source["folder"])
    manifest = json.loads(
        checked_bytes(root / "artifacts.json", source["manifest_sha256"], 64 * 1024**2)
    )
    inputs = Path(folder) / "inputs"
    private_directory(inputs)
    for phase, entry in source["entries"].items():
        check()
        if entry not in manifest["files"]:
            failure("固定した Snapshot と元の成果物 Manifest が一致しません。")
        raw = checked_bytes(path_for(root, entry), entry["sha256"], 64 * 1024**2)
        atomic_private(inputs / (phase + ".json"), raw)
    args = argparse.Namespace(
        standalone=True,
        before=str(inputs / "before.json"),
        after=str(inputs / "after.json"),
        change_id=None,
        recheck=False,
        change_set=None,
        operations_root=str(Path(folder) / "operations"),
    )
    expected = payload.get("overlay_expected", {})
    if expected.get("text") is not None:
        snapshot = json.loads((inputs / "after.json").read_bytes())
        if validate_expected(expected["text"], snapshot) != expected.get("sha256"):
            failure("固定した期待値の SHA-256 が一致しません。")
        atomic_private(inputs / "expected.yaml", expected["text"].encode())
        args.change_set = str(inputs / "expected.yaml")
    try:
        workspace, _ = standalone(args, check=check)
    except (OverlayEvaluationError, OverlayDiscoveryError, SystemExit) as exc:
        raise WebUIError(
            "WEBUI_OVERLAY_INPUT",
            "Overlay 診断の入力を評価できません。Snapshot と profile の取得内容を確認してください。",
            409,
        ) from exc
    result_path = workspace.operation_root / "overlay/health-result.json"
    result = json.loads(result_path.read_text())
    words = [
        "alred",
        "overlay-check",
        "evaluate",
        "--standalone",
        "--before",
        "inputs/before.json",
        "--after",
        "inputs/after.json",
        "--operations-root",
        "operations-cli",
    ]
    if args.change_set:
        words += ["--change-set", "inputs/expected.yaml"]
    cli = "cd " + shlex.quote(str(folder)) + " &&\n" + shlex.join(words)
    return publish(
        folder,
        payload,
        check,
        result_path.relative_to(folder).as_posix(),
        cli,
        dict(assessment=result["result"], counts=result.get("sections", {})),
    )
