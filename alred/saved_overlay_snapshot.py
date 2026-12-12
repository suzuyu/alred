"""Pinned saved Config and show-version inputs, shared by CLI and Web.

Only the existing snapshot builder parses the evidence. No device connection.
"""

from datetime import datetime, timezone
from .collection_catalog import fail


def latest(service, rows, folder, *, expected_configs=None, failure=fail):
    from .evidence_catalog import _materialize_record
    from .health.snapshot import build_health_snapshot

    hosts, provenance = {}, {}
    for row in rows:
        host = row["hostname"]
        record = service.latest(host)
        if record is None:
            failure(f"{host}: 保存済みの成功 Config がありません。収集してください。")
        if expected_configs is not None and expected_configs.get(host) != record["id"]:
            failure(f"{host}: Config の参照世代が変わりました。再確認してください。")
        service.catalog.capacity(record["object"]["size"] * 2 + 64 * 1024**2)
        commands = _materialize_record(
            service.catalog,
            record,
            [
                dict(
                    id="running_config",
                    start=0,
                    end=record["object"]["size"],
                    sha256=record["object"]["sha256"],
                )
            ],
            folder,
            host,
            check=lambda: None,
        )
        from .log_command_index import load as load_index

        log = service.latest(host, "log")
        index = load_index(service.catalog, log) if log else None
        version = [
            entry
            for entry in (index or {}).get("commands", [])
            if entry["id"] == "show_version" and entry["status"] == "success"
        ]
        if not version:
            failure(
                f"{host}: 機種・OS を確認する show version の保存データがありません。nxos-overlay を含めて収集してください。"
            )
        commands.update(
            _materialize_record(
                service.catalog, log, version, folder, host, check=lambda: None
            )
        )
        for command in commands.values():
            command["file"] = str(folder / command["file"])
        hosts[host] = dict(
            status="success",
            commands=commands,
            address=row["ip"],
            platform=row["device_type"],
        )
        provenance[host] = dict(
            source=record["id"],
            phase="latest-config",
            collected_at=record["collected_at"],
            config_sha256=record["object"]["sha256"],
            version_source=log["id"],
            version_collected_at=log["collected_at"],
        )
    now = datetime.now(timezone.utc)
    manifest = dict(
        api_version="alred/v1",
        kind="CollectionManifest",
        metadata=dict(
            collection_id="preparation",
            change_id="preparation",
            phase="before",
            started_at=now.isoformat(),
            completed_at=now.isoformat(),
            timezone="UTC",
        ),
        spec=dict(profiles=["nxos-overlay"], hosts=hosts),
    )
    return build_health_snapshot(
        manifest, profile_refs=["nxos-overlay"], created_at=now, timezone="UTC"
    ), provenance
