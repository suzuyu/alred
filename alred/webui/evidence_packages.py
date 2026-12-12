"""Evidence download jobs from fixed authorized Project catalog inputs."""

import shlex
from pathlib import Path
from datetime import datetime

from .collection_exports import CollectionExports, read_confirmation, failure
from .config import atomic_private, WebUIError
from .offline_analysis import publish
from ..collection_catalog import encoded
from ..evidence_catalog import prepare, prepare_sources, create, with_dci_boundaries
from ..portable_evidence import EvidencePackageError
from ..project_collections import ProjectCollections


class EvidencePackages(CollectionExports):
    kind = "evidence-create"
    audit_prefix = "evidence.create"

    def plan(self, service, rows, body):
        selections = []
        if getattr(self, "selected_sources", None):
            value, selections = prepare_sources(
                service,
                self.selected_sources,
                rows=rows,
                supplement=body.supplement_missing,
            )
        else:
            value = prepare(service, rows=rows, at_or_before=body.at_or_before)
        if body.include_dci_boundaries:
            value = with_dci_boundaries(service, value)
        return dict(
            snapshot=value["snapshot"],
            rows=rows,
            excluded=[],
            evidence=value,
            source_selection=selections,
            display_names={service.device(r["hostname"]): r["hostname"] for r in rows},
        )

    def prepare(self, token, project, body):
        if body.source_job:
            if body.at_or_before is not None:
                failure(
                    "収集結果を指定する場合は、その完了時刻を補完の上限に使用します。任意時刻との併用はできません。",
                    422,
                )
            self.selected_sources = selected_sources(
                self.jobs, token, project, body.scope_id, body.source_job
            )
        elif body.supplement_missing:
            failure(
                "不足分の補完は、指定した収集結果から作成する場合に選択してください。",
                422,
            )
        if body.config_content == "verbatim":
            if not body.acknowledge_sensitive_config:
                failure("原文 Config の機密情報を含む取得を確認してください。")
            self.permission = "secret_export"
        reply = super().prepare(token, project, body)
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        from .audit_usage import require_capacity

        reply["working_bytes_estimate"] = payload["source_bytes"] * 3 + 64 * 1024**2
        try:
            require_capacity(self.store, additional_bytes=reply["working_bytes_estimate"])
        except WebUIError:
            path.with_suffix(".plan").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            raise
        payload["evidence_options"] = dict(
            profile=body.profile,
            config_content=body.config_content,
            disclosure_preset="protected-preserve"
            if body.profile == "digital-twin" or body.config_content == "verbatim"
            else "pseudonymized",
            acknowledge_sensitive_config=body.acknowledge_sensitive_config,
        )
        plan_path = path.with_suffix(".plan")
        atomic_private(plan_path, encoded(payload["plan"]["evidence"]))
        reply["cli"] = cli(
            payload, plan_path, Path(payload["project_root"]) / "evidence-packages"
        )
        times = [e["collected_at"] for e in reply["entries"] if e["collected_at"]]
        reference = payload["plan"]["snapshot"].get("at_or_before") or max(
            times, default=None
        )
        selections = {
            (v["device_id"], v["kind"]): v["origin"]
            for v in payload["plan"]["source_selection"]
        }
        reply["source_job"] = body.source_job
        reply["entries"] = [
            dict(
                e,
                hostname=payload["plan"]["display_names"][e["device_id"]],
                origin=selections.get((e["device_id"], e["kind"]), "latest"),
                older=bool(
                    reference
                    and e["collected_at"]
                    and e["collected_at"] < reference
                    and (
                        not body.source_job
                        or selections.get((e["device_id"], e["kind"])) == "supplement"
                    )
                ),
            )
            for e in reply["entries"]
        ]
        reply["reference_time"] = reference
        reply["missing"] = [e for e in reply["entries"] if not e["record_id"]]
        reply["profile"] = body.profile
        reply["config_content"] = body.config_content
        if body.include_dci_boundaries:
            reply["dci_boundary_domains"] = len(payload["plan"]["evidence"]["dci_boundaries"]["domains"])
        payload["evidence_selection"] = {
            key: reply[key] for key in ("source_job", "reference_time", "entries")
        }
        raw = encoded(fixed)
        if len(raw) > 4 * 1024**2:
            plan_path.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            failure("固定入力の上限 4 MiB を超えています。対象機器を絞ってください。", 413)
        atomic_private(path, raw)
        return reply


def cli(payload, plan, output):
    options = payload["evidence_options"]
    words = [
        "alred",
        "evidence-package",
        "create",
        "--project-dir",
        payload["project_root"],
        "--source-snapshot",
        str(plan),
        "--profile",
        options["profile"],
        "--config-content",
        options["config_content"],
        "--disclosure-preset",
        options["disclosure_preset"],
        "--output-dir",
        str(output),
        "--keep-latest-packages",
        "0",
    ]
    if options["acknowledge_sensitive_config"]:
        words.append("--acknowledge-sensitive-config")
    if "dci_boundaries" in payload["plan"]["evidence"]:
        words.append("--include-dci-boundaries")
    return "cd " + shlex.quote(payload["project_root"]) + " &&\n" + shlex.join(words)


def execute(folder, payload, check):
    service = ProjectCollections(payload["project_root"])
    fixed = Path(folder) / "evidence-source.json"
    atomic_private(fixed, encoded(payload["plan"]["evidence"]))
    try:
        result = create(
            service,
            payload["plan"]["evidence"],
            output_dir=Path(folder) / "packages",
            created_at=datetime.now().astimezone(),
            check=check,
            **payload["evidence_options"],
        )
    except EvidencePackageError as exc:
        raise WebUIError(
            "EVIDENCE_CATALOG_INPUT",
            "Evidence Package を作成できません。Config の欠損、入力 hash、秘密値除去の結果を確認してください。",
            409,
        ) from exc
    value = {k: str(v) if isinstance(v, Path) else v for k, v in result.items()}
    value["selection"] = payload.get("evidence_selection")
    # Only package outputs and nonsecret source metadata are published, never staging raw files.
    atomic_private(Path(folder) / "evidence-result.json", encoded(value))
    return publish(
        folder,
        payload,
        check,
        "evidence-result.json",
        cli(payload, fixed, Path(payload["project_root"]) / "evidence-packages"),
        dict(profile=payload["evidence_options"]["profile"], missing=result["missing"]),
    )


def selected_sources(jobs, token, project, scope, ident):
    from .saved_results import SavedResults
    from .artifact_views import resolve, verified
    from .artifact_sources import path_for
    from ..project_collections import parse_manifest
    from .project_inventory import ProjectInventory

    reader = SavedResults(jobs, project, scope)
    source, _, manifest, _, _ = resolve(reader, token, ident)
    if source.get("input_source") != "device":
        failure("共通 catalog に登録した機器収集の結果を選択してください。")
    phase = (
        source.get("purpose")
        if source.get("purpose") in {"after", "rollback"}
        else "before"
    )
    entries = [
        e
        for e in manifest["files"]
        if (
            e["path"].startswith("operations/")
            or (
                len(Path(e["path"]).parts) > 3
                and Path(e["path"]).parts[0] == "fabrics"
                and Path(e["path"]).parts[2] == "operations"
            )
        )
        and e["path"].endswith("/health/" + phase + "/collection-manifest.yaml")
    ]
    if not entries or len(entries) > 1000:
        failure(
            "収集 Manifest を確認できません。共通 catalog の登録状態を確認してください。"
        )
    inventory = ProjectInventory(jobs.iam, jobs)
    with jobs.store.transaction() as db:
        _, registered = inventory.registered(db, project)
    service = ProjectCollections(registered.root)
    from .reference_access import CURRENT
    authorization = CURRENT.get()
    if authorization is not None and authorization.store is jobs.store:
        authorization.project_state(registered, service.state)
    if source["state"]["current"] != service.state["current"]:
        failure(
            "指定した収集結果と現在の公開台帳版が異なります。対象機器を確認してください。"
        )
    folder = jobs.folder(ident, source)
    sources = []
    for entry in entries:
        if entry["size"] > 16 * 1024**2:
            failure("収集 Manifest の上限 16 MiB を超えています。", 413)
        with verified(reader, token, ident, path_for(folder, entry), entry) as stream:
            document = parse_manifest(stream.read(16 * 1024**2 + 1))
        sources.append(
            dict(manifest=document, source_store_id="web-" + service.catalog.scope_id)
        )
    return sources
