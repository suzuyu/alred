"""Fixed saved Operation copies for the existing redacted Support Bundle service."""

from datetime import datetime
import json
from pathlib import Path
import shlex
from types import SimpleNamespace
import yaml

from .collection_exports import CollectionExports, read_confirmation, failure
from .saved_results import SavedResults
from .artifact_views import resolve, verified
from .artifact_sources import path_for
from .config import atomic_private, private_directory, WebUIError
from .offline_analysis import checked_bytes, publish
from .large_files import FileSource
from .audit_usage import require_capacity
from ..collection_catalog import encoded
from ..support_bundle import create_support_bundle, SupportBundleError
from ..project_collections import parse_manifest
from ..operation import validate_change_id


class SupportPackages(CollectionExports):
    kind = "support-create"
    permission = "secret_read"
    audit_prefix = "support.create"

    def plan(self, service, rows, body):
        return dict(snapshot=dict(entries=[]), rows=rows, excluded=[])

    def prepare(self, token, project, body):
        reader = SavedResults(self.jobs, project, body.scope_id, sensitive=True)
        source, result, manifest, _, _ = resolve(reader, token, body.source_job)
        prefix = "operations/"
        if source.get("fabric_groups"):
            if body.fabric_id not in {g["id"] for g in source["fabric_groups"]}:
                failure("Support Bundle の対象 Fabric を選択してください。")
            prefix = "fabrics/" + body.fabric_id + "/operations/"
        elif body.fabric_id:
            failure("単一 Fabric の結果です。")
        metadata_entries = [
            e
            for e in manifest["files"]
            if e["path"].startswith(prefix) and e["path"].endswith("/metadata.yaml")
        ]
        if len(metadata_entries) != 1:
            failure("Operation metadata を一意に確認できません。")
        entry = metadata_entries[0]
        if entry["size"] > 2 * 1024**2:
            failure("Operation metadata が大きすぎます。")
        folder = self.jobs.folder(body.source_job, source)
        with verified(
            reader, token, body.source_job, path_for(folder, entry), entry
        ) as stream:
            metadata = yaml.safe_load(stream.read(2 * 1024**2 + 1))
        change_id = validate_change_id(metadata["metadata"]["change_id"])
        op_prefix = entry["path"].removesuffix("metadata.yaml")
        rows = source["rows"]
        if body.fabric_id:
            rows = [r for r in rows if body.fabric_id in r["fabric_ids"]]
        reply = super().prepare(
            token,
            project,
            SimpleNamespace(
                scope_id=body.scope_id, hostnames=[r["hostname"] for r in rows]
            ),
        )
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        if source["state"]["current"] != payload["state"]["current"]:
            failure("元結果と現在の台帳版が異なります。")
        payload["required_scopes"] += source["required_scopes"]
        payload["source_bytes"] = sum(e["size"] for e in manifest["files"])
        payload["support_source"] = dict(
            job_id=body.source_job,
            folder=str(folder),
            manifest_sha256=result["artifacts_sha256"],
            prefix=op_prefix,
            change_id=change_id,
            timezone=metadata["metadata"]["timezone"],
        )
        payload["support_options"] = dict(
            phase=body.phase,
            split=body.split,
            max_size_mib=body.max_size_mib,
            include_generated_config=body.include_generated_config,
            include_rollback_config=body.include_rollback_config,
            include_raw_logging=body.include_raw_logging,
        )
        require_capacity(
            self.store, additional_bytes=payload["source_bytes"] * 3 + 8 * 1024**2
        )
        atomic_private(path, encoded(fixed))
        reply.pop("cli", None)
        reply.update(
            change_id=change_id, source_bytes=payload["source_bytes"], phase=body.phase
        )
        return reply


def execute(folder, payload, check):
    source = payload["support_source"]
    source_root = Path(source["folder"])
    manifest = json.loads(
        checked_bytes(
            source_root / "artifacts.json", source["manifest_sha256"], 64 * 1024**2
        )
    )
    replay = Path(folder) / "operations-cli"
    root = replay / source["change_id"]
    private_directory(replay)
    private_directory(root)
    raw_root = replay / "raw-inputs"
    private_directory(raw_root)
    by_hash = {e["sha256"]: e for e in manifest["files"]}
    manifests = []
    for entry in manifest["files"]:
        if not entry["path"].startswith(source["prefix"]):
            continue
        relative = Path(entry["path"].removeprefix(source["prefix"]))
        if relative.is_absolute() or ".." in relative.parts:
            failure("Operation の相対パスが不正です。")
        target = root / relative
        directory = root
        for part in relative.parent.parts:
            directory = directory / part
            private_directory(directory)
        FileSource(path_for(source_root, entry), entry["sha256"], entry["size"]).copy(
            target, check
        )
        if target.name == "collection-manifest.yaml":
            manifests.append(target)
    metadata_path = root / "metadata.yaml"
    metadata = yaml.safe_load(metadata_path.read_bytes())
    metadata["spec"]["output_root"] = str(root)
    atomic_private(metadata_path, yaml.safe_dump(metadata, allow_unicode=True).encode())
    for path in manifests:
        document = parse_manifest(path.read_bytes())
        for host in document["spec"]["hosts"].values():
            for record in host["commands"].values():
                if record["status"] != "success":
                    continue
                entry = by_hash.get(record["sha256"])
                if entry is None:
                    failure("元結果の allowlist に raw の hash がありません。")
                target = raw_root / (record["sha256"] + ".txt")
                if not target.exists():
                    FileSource(
                        path_for(source_root, entry), entry["sha256"], entry["size"]
                    ).copy(target, check)
                record["file"] = str(target)
        atomic_private(path, yaml.safe_dump(document, allow_unicode=True).encode())
    check()
    options = payload["support_options"]
    try:
        outputs = create_support_bundle(
            root,
            change_id=source["change_id"],
            output_dir=Path(folder) / "packages",
            created_at=datetime.now().astimezone(),
            timezone=source["timezone"],
            **options,
        )
    except SupportBundleError as exc:
        raise WebUIError(
            "BUNDLE_CREATE_FAILED",
            "Support Bundle の検証・秘密値除去・サイズ上限を確認してください。",
            409,
        ) from exc
    check()
    words = [
        "alred",
        "support-bundle",
        "create",
        "--operations-root",
        str(replay),
        "--change-id",
        source["change_id"],
        "--phase",
        options["phase"],
        "--split",
        options["split"],
        "--max-bundle-size-mib",
        str(options["max_size_mib"]),
        "--output",
        str(Path(folder) / "support-cli"),
    ]
    for key in (
        "include_generated_config",
        "include_rollback_config",
        "include_raw_logging",
    ):
        words.append("--" + ("" if options[key] else "no-") + key.replace("_", "-"))
    atomic_private(
        Path(folder) / "support-result.json",
        encoded(
            dict(
                change_id=source["change_id"],
                phase=options["phase"],
                files={k: str(v) for k, v in outputs.items()},
            )
        ),
    )
    return publish(
        folder,
        payload,
        check,
        "support-result.json",
        "cd " + shlex.quote(str(folder)) + "\n" + shlex.join(words),
        dict(change_id=source["change_id"]),
    )
