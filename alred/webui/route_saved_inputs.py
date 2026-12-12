"""Resolve route command bodies from a fixed, authorized Health collection."""

from pathlib import Path

from .artifact_views import resolve, verified
from .config import WebUIError
from .large_files import FileSource
from .saved_results import SavedResults
from ..project_collections import parse_manifest
from ..collection_catalog import CatalogError
from ..route_diff.commands import resolve_route_command

ROUTE_COMMANDS = {
    "route_ipv4_all_vrfs",
    "route_ipv4_default_vrf",
    "route_ipv4_vrf",
    "route_ipv6_all_vrfs",
    "route_ipv6_default_vrf",
    "route_ipv6_vrf",
}
MAX_SAVED_BYTES = 64 * 1024**2


def line_range(command, start_key, end_key):
    start, end = command.get(start_key), command.get(end_key)
    if type(start) is not int or type(end) is not int or start < 1 or end < start:
        raise WebUIError(
            "WEBUI_ROUTE_SOURCE",
            "保存済み経路の行範囲が欠落・不正です。収集結果を再生成してください。",
            409,
        )
    return dict(start_line=start, end_line=end)


def load(service, token, project, scope, ident, side, known, current):
    reader = SavedResults(service.jobs, project, scope, sensitive=True)
    payload, result, manifest, _, _ = resolve(reader, token, ident)
    if payload["state"]["current"] != current:
        raise WebUIError(
            "WEBUI_ROUTE_SOURCE",
            "保存済み入力と現在の台帳版が異なります。対象の同一性を確認してください。",
            409,
        )
    with service.store.transaction() as db:
        _, row = reader.access(db, token, ident)
        from .store import iso

        completed_at = iso(row["updated"])
    folder = service.jobs.folder(ident, payload)
    phase = "after" if payload.get("purpose") == "after" else "before"
    manifests = [
        f
        for f in manifest["files"]
        if f["path"].endswith("/health/" + phase + "/collection-manifest.yaml")
        and not f["path"].startswith("inputs/")
    ]
    if not manifests:
        raise WebUIError(
            "WEBUI_ROUTE_SOURCE",
            "保存済み結果に Collection Manifest がありません。",
            409,
        )
    entries = {f["path"]: f for f in manifest["files"]}
    files, contents, hosts, total = [], {}, set(), 0
    for item in manifests:
        _, _, _, entry, path = resolve(reader, token, ident, item["id"])
        with verified(reader, token, ident, path, entry) as stream:
            try:
                collection = parse_manifest(stream.read(16 * 1024**2 + 1))
            except CatalogError as exc:
                raise WebUIError("WEBUI_ROUTE_SOURCE", str(exc), 409) from exc
        for host, value in collection["spec"]["hosts"].items():
            if host not in known:
                raise WebUIError(
                    "WEBUI_ROUTE_SOURCE",
                    "保存済み入力の全機器を選択範囲の台帳で参照できる必要があります。",
                    403,
                )
            for command_id, command in value["commands"].items():
                if command_id not in ROUTE_COMMANDS or command["status"] != "success":
                    continue
                acquired = resolve_route_command(command.get("command", ""))
                if not acquired or acquired["command_id"] != command_id:
                    raise WebUIError(
                        "WEBUI_ROUTE_SOURCE",
                        "経路コマンドの識別子と実行コマンドが一致しません。",
                        409,
                    )
                source = Path(command["file"])
                if source.is_absolute() and payload.get('restoration'):
                    from .restored_paths import resolve as restored_path
                    source = restored_path(payload, source)
                if not source.is_absolute():
                    source = folder / source
                if ".." in source.parts:
                    raise WebUIError("WEBUI_ROUTE_SOURCE", "route raw path が不正です。", 409)
                if source.is_relative_to(folder):
                    relative = source.relative_to(folder).as_posix()
                    raw_entry = entries.get(relative)
                else:
                    def original_path(candidate):
                        ref = candidate.get('operation_source')
                        parts = Path(candidate['path']).parts
                        if not ref or 'operations' not in parts:
                            return None
                        return Path(ref['root']).joinpath(*parts[parts.index('operations') + 1:])
                    raw_entry = next((candidate for candidate in entries.values()
                                      if original_path(candidate) == source), None)
                    relative = raw_entry['path'] if raw_entry else ''
                if not raw_entry or raw_entry["sha256"] != command["sha256"]:
                    raise WebUIError(
                        "WEBUI_ROUTE_SOURCE",
                        "route raw と成果物の対応を確認できません。",
                        409,
                    )
                total += raw_entry["size"]
                if total > MAX_SAVED_BYTES or len(files) >= 200:
                    raise WebUIError(
                        "WEBUI_ROUTE_SOURCE",
                        "保存済み経路の解析入力は片側 64 MiB・200 コマンドまでです。対象を分割してください。",
                        413,
                    )
                key = f"saved-{side}-{len(files) + 1:04d}.log"
                from .artifact_sources import path_for
                raw = FileSource(
                    path_for(folder, raw_entry), raw_entry["sha256"], raw_entry["size"]
                ).verify()
                descriptor = dict(
                    input_format="nxos-route-text",
                    command_id=command_id,
                    completeness="asserted",
                )
                if command_id.endswith("_vrf") and not command_id.endswith(
                    "_default_vrf"
                ):
                    descriptor["vrf"] = acquired["vrf"]
                if command.get("source") == "external_transcript":
                    descriptor = dict(
                        input_format="nxos-transcript",
                        **line_range(command, "start_line", "end_line"),
                    )
                elif "output_start_line" in command or "output_end_line" in command:
                    descriptor.update(
                        line_range(command, "output_start_line", "output_end_line")
                    )
                files.append(
                    dict(
                        id=key,
                        name=key,
                        side=side,
                        sha256=raw.sha256,
                        size=raw.size,
                        hosts=[host],
                        mode="none",
                        removed_lines=0,
                        source=descriptor,
                        saved_command_id=command_id,
                    )
                )
                contents[key] = raw
                hosts.add(host)
    if not files:
        raise WebUIError(
            "WEBUI_ROUTE_SOURCE",
            "成功した経路コマンドがありません。route-diff-nxos profile で収集した結果を選択してください。",
            409,
        )
    return (
        files,
        contents,
        hosts,
        dict(
            id=ident,
            artifacts_sha256=result["artifacts_sha256"],
            purpose=payload.get("purpose"),
            completed_at=completed_at,
            side=side,
            required_scopes=payload["required_scopes"],
        ),
    )
