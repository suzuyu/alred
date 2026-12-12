"""Authorized saved references for preparation-only Overlay plans."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import secrets
import shlex

from .reference_access import reference_request
from .config import WebUIError, atomic_private, private_directory
from .collection_exports import CollectionExports, failure, read_confirmation
from .saved_results import SavedResults
from .temporary_analysis import require_data
from .large_files import FileSource, MAX_MANIFEST
from .offline_analysis import checked_bytes, publish
from .artifact_sources import path_for
from ..collection_catalog import encoded
from ..project import load_text, yml
from ..project_collections import ProjectCollections
from ..schema import validate_document
from ..overlay_render import resolve_changeset


def saved(service, token, project, scope, ident, current):
    from .reference_access import job_reference
    with job_reference(service, token, lambda db: SavedResults(service.jobs, project, scope, sensitive=True).access(db, token, ident)) as row:
        fixed = json.loads(row["payload"])
        purpose = fixed.get("purpose")
        if purpose not in {"inspection", "after", "rollback"}:
            failure("inspection／after／rollback を選択してください。")
        if (
            row["state"] != "succeeded"
            or fixed.get("state", {}).get("current") != current
            or fixed.get("fabric_groups")
        ):
            failure("同じ台帳版の単一 Fabric の完了結果を選択してください。")
        folder = service.jobs.folder(ident, fixed)
        digest = json.loads(row["result"])["artifacts_sha256"]
        manifest = json.loads(
            checked_bytes(folder / "artifacts.json", digest, MAX_MANIFEST)
        )
        files = {}
        for item in manifest["files"]:
            path = Path(item["path"])
            if (
                path.is_absolute()
                or ".." in path.parts
                or any(
                    (folder / parent).is_symlink() for parent in [path, *path.parents]
                )
            ):
                failure("参照成果物の path が不正です。")
            files[path.as_posix()] = item
        if fixed.get("kind") == "managed-health":
            from ..operation import load_operation_metadata

            from .restored_paths import resolve as restored_path
            operation = restored_path(fixed, fixed["managed_operation"])
            state = load_operation_metadata(operation)["spec"].get("workflow_state")
            expected = (
                "rollback"
                if state == "rolled_back_and_verified"
                else "after"
                if state == "completed"
                else None
            )
            if expected is None or fixed.get("purpose") != expected:
                failure("完了した最新の after／rollback を選択してください。")
        phase = "before" if purpose == "inspection" else purpose
        matches = [p for p in files if p.endswith(f"/health/{phase}/snapshot.json")]
        if len(matches) != 1:
            failure("参照する収集結果の Snapshot が一意に確認できません。")
        snapshot_path = matches[0]
        item = files[snapshot_path]
        snapshot = json.loads(
            checked_bytes(path_for(folder, item), item["sha256"], MAX_MANIFEST)
        )
        validate_document(snapshot, kind="HealthSnapshot")
        health_path = str(Path(snapshot_path).with_name("health-result.json"))
        if health_path not in files:
            failure("参照結果の正常性判定がありません。")
        h = files[health_path]
        health = json.loads(
            checked_bytes(path_for(folder, h), h["sha256"], MAX_MANIFEST)
        )
        validate_document(health, kind="HealthResult")
        if (
            snapshot["phase"] != phase
            or health["phase"] != phase
            or health["change_id"] != snapshot["change_id"]
        ):
            failure("参照結果の phase と識別子が一致しません。")
        if purpose != "inspection" and health["result"] not in {"PASS", "WARN"}:
            failure("準備用の after／rollback は PASS／WARN の結果を選択してください。")
        hosts = sorted(snapshot["hosts"])
        descriptor = dict(
            id=ident,
            change_id=snapshot["change_id"],
            phase=purpose,
            assessment=health["result"],
            completed_at=snapshot["created_at"],
            hosts=hosts,
            profiles=fixed.get("profiles", []),
            input_source=fixed.get("input_source", "device"),
        )
        provenance = {
            host: dict(
                source=ident,
                phase=purpose,
                collected_at=snapshot["hosts"][host]
                .get("sources", {})
                .get("running_config", {})
                .get("collected_at", snapshot["created_at"]),
                snapshot_sha256=item["sha256"],
                artifacts_sha256=digest,
            )
            for host in hosts
        }
        return descriptor, snapshot, provenance, fixed["required_scopes"]


@reference_request
def candidates(service, token, project, scope):
    visible = service.inventory.read(token, project, scope)
    if not visible.get("current"):
        return {"items": []}
    with service.store.transaction() as db:
        service.jobs.access(db, token)
        rows = db.execute(
            "SELECT id FROM jobs WHERE project=? AND state='succeeded' AND json_extract(payload,'$.kind') IN ('health-snapshot','managed-health') ORDER BY updated DESC LIMIT 100",
            (project,),
        ).fetchall()
    result = []
    for row in rows:
        try:
            item, _, _, _ = saved(
                service, token, project, scope, row["id"], visible["current"]
            )
            result.append(item)
        except WebUIError as exc:
            if exc.status not in {403, 404, 409, 410, 413}:
                raise
    return {"items": result}


class ReferencePlans(CollectionExports):
    kind = "overlay-plan"
    permission = "plan"
    audit_prefix = "overlay.preparation"

    def plan(self, service, rows, body):
        # Both plan and raw Config read permissions are required.
        return dict(snapshot=dict(entries=[]), rows=rows, excluded=[])

    def prepare(self, token, project, body):
        from .role_policy import permits
        from .iam import roles_for

        if getattr(body, "preparation_job", None):
            failure("準備計画の引継ぎ先には新しい before を指定してください。", 422)
        if body.acknowledge_before_fail or body.before_fail_reason:
            failure("FAIL の受入は before の通常計画で指定してください。", 422)
        from .device_group_selection import selected
        group_selection = selected(self.inventory, self.jobs, token, project, body.scope_id, body.device_groups)
        visible = self.inventory.read(token, project, body.scope_id)
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
            if not permits(
                db, project, roles_for(scopes, grants, body.scope_id), "secret_read"
            ):
                failure("参照 Config の機密情報閲覧権限が必要です。", 403)
            bindings = self.inventory.bindings(db, project)
            if not any(
                kind == "fabric" and value == body.scope_id
                for (kind, _), value in bindings.items()
            ):
                failure("単一 Fabric を選択してください。")
        desired = load_text(body.change_set)
        validate_document(desired, kind="OverlayChangeSet")
        if (
            desired["metadata"]["source"] != "declared"
            or "device_groups_ref" in desired["spec"]
        ):
            failure("inline の declared ChangeSet を指定してください。")
        targets = sorted(resolve_changeset(desired, require_bgp_address_families=False))
        if not targets:
            failure("設定対象を選択してください。")
        reply = super().prepare(
            token, project, SimpleNamespace(scope_id=body.scope_id, hostnames=targets)
        )
        fixed_path = self.root / (reply["confirmation"] + ".json")
        try:
            return self.finish(
                token, project, body, visible, desired, targets, reply, fixed_path, group_selection
            )
        except Exception:
            import shutil

            fixed_path.unlink(missing_ok=True)
            fixed_path.with_suffix(".plan").unlink(missing_ok=True)
            folder = self.workspace_root / (reply["confirmation"] + ".workspace")
            if folder.exists() and not folder.is_symlink():
                shutil.rmtree(folder)
            raise

    def finish(
        self, token, project, body, visible, desired, targets, reply, fixed_path, group_selection
    ):
        fixed = read_confirmation(fixed_path)
        payload = fixed["payload"]
        folder = self.workspace_root / (reply["confirmation"] + ".workspace")
        private_directory(folder)
        if body.reference_mode == "saved":
            descriptor, snapshot, provenance, observation = saved(
                self, token, project, body.scope_id, body.before_job, visible["current"]
            )
            if any(not set(g["hosts"]) <= set(snapshot["hosts"]) for g in group_selection):
                failure("選択グループの全機器を含む参照データを選択してください。")
            payload["observation_scopes"] = observation
            if not set(targets) <= set(snapshot["hosts"]):
                failure("参照結果に設定対象の Config がありません。")
        else:
            snapshot, provenance = latest(
                ProjectCollections(payload["project_root"]), payload["rows"], folder
            )
            descriptor = dict(phase="latest-config", assessment="NOT_EVALUATED")
        provenance = {host: provenance[host] for host in targets}
        snapshot["hosts"] = {host: snapshot["hosts"][host] for host in targets}
        value = dict(
            schema_version=1,
            kind="OverlayPreparationInput",
            snapshot=snapshot,
            provenance=provenance,
        )
        from ..overlay_preparation_input import validate

        try:
            validate(value, targets)
        except ValueError as exc:
            failure(str(exc), 422)
        # New operation identity; never repurpose the previous operation.
        desired["metadata"]["change_id"] = "PREP-" + secrets.token_hex(12)
        payload.setdefault("observation_scopes", payload["required_scopes"])
        if len(encoded(value)) > 3 * 1024**2:
            failure(
                "固定参照データが 3 MiB を超えています。対象を分割してください。", 413
            )
        with self.store.transaction() as db:
            bindings = self.inventory.bindings(db, project)
        payload["managed_fabric_id"] = next(key for (kind,key),value in bindings.items() if kind == "fabric" and value == body.scope_id)
        payload.update(
            group_selection=group_selection,
            preparation_input=value,
            desired=yml(desired),
            scope_id=body.scope_id,
            source_bytes=len(encoded(value)),
            reference=descriptor,
        )
        from ..allocation_overlay import bind_preview
        bind_preview(self.inventory, self.jobs, token, project, body, payload)
        payload["reference_files"] = {}
        for path in (folder / "raw").rglob("*") if (folder / "raw").exists() else []:
            if path.is_file() and not path.is_symlink():
                from .large_files import opened, digest_file

                with opened(path) as stream:
                    digest = digest_file(stream, lambda: None)
                payload["reference_files"][path.relative_to(folder).as_posix()] = dict(
                    path=str(path), sha256=digest, size=path.stat().st_size
                )
        payload["source_bytes"] += sum(
            v["size"] for v in payload["reference_files"].values()
        )
        from .audit_usage import require_capacity

        require_capacity(
            self.store, additional_bytes=payload["source_bytes"] * 2 + 64 * 1024**2
        )
        atomic_private(folder / "reference-input.json", encoded(value))
        atomic_private(folder / "desired.yaml", payload["desired"].encode())
        atomic_private(fixed_path, encoded(fixed))
        reply.update(
            cli=cli(folder),
            change_id=desired["metadata"]["change_id"],
            targets=targets,
            observers=targets,
            preparation_only=True,
            group_selection=group_selection,
            provenance=provenance,
        )
        return reply


def latest(service, rows, folder):
    from ..saved_overlay_snapshot import latest as build_saved

    return build_saved(service, rows, folder, failure=failure)


def cli(folder):
    return shlex.join(
        [
            "alred",
            "overlay-change",
            "prepare-plan",
            "--change-set",
            str(folder / "desired.yaml"),
            "--reference-input",
            str(folder / "reference-input.json"),
            "--operations-root",
            str(folder / "operations"),
        ]
    )


def execute(folder, payload, check):
    from .overlay_plans import managed_directory, publish_snapshot
    published_folder = folder
    folder = managed_directory(folder, payload)
    from ..overlay_preparation_input import build
    from ..allocation_overlay import validate_payload, mark_preparation
    if payload.get("allocation"):
        validate_payload(payload)
    if payload.get("group_selection"):
        from .device_group_selection import evidence
        atomic_private(folder / "device-group-selection.json", evidence(payload["group_selection"]))

    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("台帳が変わりました。参照データを再確認してください。")
    check()
    from copy import deepcopy

    reference = deepcopy(payload["preparation_input"])
    mapping = {}
    for name, entry in payload.get("reference_files", {}).items():
        relative = Path(name)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not relative.parts
            or relative.parts[0] != "raw"
        ):
            failure("参照原本の保存先が不正です。")
        target = folder / relative
        for parent in reversed(target.parents):
            if parent == folder or folder in parent.parents:
                private_directory(parent)
        FileSource(Path(entry["path"]), entry["sha256"], entry["size"]).copy(
            target, check=check
        )
        mapping[entry["path"]] = str(target)
    for host in reference["snapshot"]["hosts"].values():
        for source in host.get("sources", {}).values():
            if source.get("file") in mapping:
                source["file"] = mapping[source["file"]]
    atomic_private(folder / "reference-input.json", encoded(reference))
    atomic_private(folder / "desired.yaml", payload["desired"].encode())
    args = SimpleNamespace(
        change_set=str(folder / "desired.yaml"),
        reference_input=str(folder / "reference-input.json"),
        operations_root=folder / "operations",
    )
    result = build(args)
    check()
    if payload.get("allocation"):
        validate_payload(payload)
        mark_preparation(payload, result["workspace"])
    publish_snapshot(published_folder, folder, result["workspace"], check)
    return publish(
        published_folder,
        payload,
        check,
        result["execution_path"].relative_to(folder).as_posix(),
        cli(folder),
        dict(
            overlay_plan=dict(
                change_id=result["workspace"].change_id,
                preparation_only=True,
                operation=dict(root=str(folder / "operations"),change_id=result["workspace"].change_id,fabric_id=payload["managed_fabric_id"]),
                capability="PLAN_ONLY",
                allocation_id=(payload.get("allocation") or {}).get("id"),
                allocation_notice=("候補計画のみです。予約は未投入で保持しています。最新 before で再計画する際に予約を固定してください。" if payload.get("allocation") else None),
            )
        ),
    )
