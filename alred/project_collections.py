"""Published Project identity adapter for portable collection catalog sources."""

from pathlib import Path

from .collection_catalog import CatalogError, CollectionCatalog, encoded, name, sha
from .project import Project
from .schema import validate_document, DocumentValidationError, UnsupportedSchemaError


def parse_manifest(raw):
    import yaml
    from .project import StrictLoader, ProjectError

    if len(raw) > 16 * 1024**2:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID", "Manifest が 16 MiB を超えています。"
        )
    try:
        value = yaml.load(raw, Loader=StrictLoader)
        validate_document(value, kind="CollectionManifest")
        return value
    except (
        yaml.YAMLError,
        RecursionError,
        UnicodeError,
        ProjectError,
        DocumentValidationError,
        UnsupportedSchemaError,
    ) as exc:
        raise CatalogError(
            "COLLECTION_INDEX_INVALID",
            "Collection Manifest の構文・schema を確認してください。",
        ) from exc


class ProjectCollections:
    def __init__(self, project_dir):
        self.project = Project(project_dir)
        self.state = self.project.inspect()
        plan = self.state["plan"]
        if self.state["pending"] or not plan or "device_registry" not in plan:
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "機器 ID 対応表を含む台帳を plan／publish してから実行してください。",
            )
        self.registry = plan["device_registry"]
        self.rows = {row["hostname"]: row for row in plan["rows"]}
        self.catalog = CollectionCatalog(
            self.project.path("collections"), self.state["project"]["collections_id"]
        )
        self.catalog.capacity = self.project.capacity

    def device(self, hostname):
        ident = self.registry["bindings"].get(hostname)
        if ident is None or not self.registry["devices"][ident]["active"]:
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "機器 ID が未確定または公開対象外です。台帳の対応を確認してください。",
            )
        return ident

    def latest(self, hostname, kind="config", *, at_or_before=None):
        return self.catalog.latest(
            self.device(hostname), kind, at_or_before=at_or_before
        )

    def import_manifest(
        self, manifest, *, raw_root, source_store_id, target_hosts, job_id=None
    ):
        """Ingest Config success independently from the host's other commands.

        Caller must authorize target_hosts and provenance before calling. No
        hostname inference outside the immutable published Project inventory.
        """
        name(source_store_id)
        try:
            validate_document(manifest, kind="CollectionManifest")
        except (DocumentValidationError, UnsupportedSchemaError) as exc:
            raise CatalogError(
                "COLLECTION_INDEX_INVALID",
                "Collection Manifest の schema を確認してください。",
            ) from exc
        if not isinstance(target_hosts, (list, tuple, set)):
            raise CatalogError(
                "COLLECTION_INDEX_INVALID", "対象 hostname は一覧で指定してください。"
            )
        root = Path(raw_root).absolute()
        if not root.is_dir() or any(p.is_symlink() for p in [root, *root.parents]):
            raise CatalogError(
                "COLLECTION_INDEX_PATH", "原本 root の形式を確認してください。"
            )
        hosts = manifest["spec"]["hosts"]
        selected = sorted(set(target_hosts))
        # Validate all identity relationships before writing any records.
        prepared = []
        for hostname in selected:
            ident = self.device(hostname)
            if hostname not in hosts:
                raise CatalogError(
                    "COLLECTION_INDEX_IDENTITY",
                    "対象機器が Collection Manifest にありません。",
                )
            host = hosts[hostname]
            row = self.rows[hostname]
            if host.get("address") != row["ip"] or host.get("platform") not in {
                row["device_type"],
                "nxos"
                if row["device_type"] in {"cisco_nxos", "nxos"}
                else row["device_type"],
            }:
                raise CatalogError(
                    "COLLECTION_INDEX_IDENTITY",
                    "収集時の接続先・platform が公開台帳と一致しません。",
                )
            command = host["commands"].get("running_config")
            if command is None:
                continue
            path = Path(command["file"])
            path = path if path.is_absolute() else root / path
            if (
                ".." in path.parts
                or not path.is_relative_to(root)
                or any(p.is_symlink() for p in [path, *path.parents])
            ):
                raise CatalogError(
                    "COLLECTION_INDEX_PATH",
                    "Config source が指定した原本 root の外側です。",
                )
            prepared.append((hostname, ident, command, path))
        metadata = manifest["metadata"]
        source_id = sha(
            encoded(
                [
                    source_store_id,
                    metadata["collection_id"],
                    metadata["phase"],
                    sha(encoded(manifest)),
                ]
            )
        )
        records = []
        for hostname, ident, command, path in prepared:
            fields = dict(
                device_id=ident,
                hostname=hostname,
                source_id=source_id,
                kind="config",
                collected_at=command["collected_at"],
            )
            fields["provenance"] = dict(
                source_store_id=source_store_id,
                collection_id=metadata["collection_id"],
                phase=metadata["phase"],
                manifest_sha256=sha(encoded(manifest)),
                source_file=str(path),
                source_sha256=command["sha256"],
            )
            if job_id is not None:
                fields["provenance"]["job_id"] = name(job_id)
            if command["status"] == "success":
                if any(key in command for key in ("start_line", "output_start_line")):
                    from .collection_config_body import isolated_config

                    body = isolated_config(path, command, hostname, hosts[hostname]["platform"])
                    record = self.catalog.register(data=body, **fields)
                else:
                    record = self.catalog.register_file(
                        path, expected_sha256=command["sha256"], **fields
                    )
            else:
                record = self.catalog.register(**fields, status="failed")
            records.append(record)
        from .collection_logs import render_host_log
        import tempfile
        import os
        import hashlib

        config_hosts = {r["hostname"] for r in records if r["kind"] == "config"}
        log_errors = []
        for hostname in selected:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=self.catalog.path("staging"), prefix="host-log-", delete=False
                ) as output:
                    temporary = Path(output.name)
                    command_index = []
                    render_host_log(
                        hostname,
                        manifest,
                        root,
                        output,
                        check=lambda: self.catalog.capacity(2 * 1024**2),
                        command_index=command_index,
                    )
                    output.flush()
                    os.fsync(output.fileno())
                with temporary.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                status = (
                    "success" if hosts[hostname]["status"] == "success" else "failed"
                )
                record = self.catalog.register_file(
                    temporary,
                    expected_sha256=digest,
                    device_id=self.device(hostname),
                    hostname=hostname,
                    source_id=source_id,
                    kind="log",
                    status=status,
                    collected_at=metadata["completed_at"],
                    provenance=dict(
                        source_store_id=source_store_id,
                        collection_id=metadata["collection_id"],
                        phase=metadata["phase"],
                        manifest_sha256=sha(encoded(manifest)),
                    ),
                )
                from .log_command_index import publish

                publish(self.catalog, record, command_index)
                records.append(record)
            except (CatalogError, OSError) as exc:
                log_errors.append(
                    dict(
                        hostname=hostname,
                        code=getattr(exc, "code", "COLLECTION_INDEX_STORAGE"),
                    )
                )
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return dict(
            log_errors=log_errors,
            source_id=source_id,
            records=records,
            missing_config=sorted(set(selected) - config_hosts),
        )
