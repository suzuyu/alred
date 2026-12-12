"""Load only hash-pinned RIB/BGP/FIB evidence from a HealthSnapshot generation."""

from pathlib import Path

from ..schema import DocumentValidationError
from .parsers import ParserError, parse_nxos_command
from .route_leak_bgp import VERSION, command_scope, supported
from .forwarding import COMMANDS as FIB_COMMANDS, VERSION as FIB_VERSION, offset_lines
from . import route_leak_evpn as evpn_parser
from . import route_leak_adjacency as adjacency_parser
from .commands import normalize_command
from .snapshot import read_manifest_command_output, SnapshotBuildError
from .route_diff import load_health_routes
from ..route_diff.domain import RouteInputError
from ..route_diff.sections import prepare_sections


def _read_source(source, snapshot_path, host, scope_for, *, collection_id=None, pinned_command_dir=None):
    scope = scope_for(source.get("command", ""))
    if (
        not scope
        or source.get("status") != "success"
        or source.get("confidence") != "high"
    ):
        raise SnapshotBuildError("incomplete source provenance")
    path = Path(source["file"])
    if not path.is_absolute():
        if ".." in path.parts:
            raise SnapshotBuildError("unsafe source path")
        path = Path(snapshot_path).parent / path
    if (
        any(p.is_symlink() for p in (path, *path.parents))
        or not path.is_file()
        or path.stat().st_size > 64 * 1024**2
    ):
        raise SnapshotBuildError("unsafe or oversized source")
    record = dict(
        source, file=str(path), sha256=source["sha256"].removeprefix("sha256:")
    )
    output = read_manifest_command_output(record)
    sections = prepare_sections(path.read_bytes())
    matching = [s for s in sections.sections if s.start == source.get("start_line")]
    if len(matching) != 1:
        raise SnapshotBuildError("ambiguous command envelope")
    section = matching[0]
    generation = section.metadata.get("COLLECTION_ID")
    # Standard single-command files can also be pinned by the published phase attempt.
    if generation is None and pinned_command_dir is not None and path.parent == pinned_command_dir:
        generation = collection_id
    if (
        section.host != host
        or (collection_id is not None and (generation != collection_id
            or source.get("output_end_line") != section.end or section.metadata.get("COMMAND") != section.command))
        or scope_for(section.command) != scope
        or section.prompt + 1 != source.get("output_start_line")
        or section.end != source.get("end_line")
        or source.get("source") != "alred_collect"
        or section.metadata.get("STATUS") != "OK"
        or section.metadata.get("COLLECTED_AT") != source.get("collected_at")
    ):
        raise SnapshotBuildError("command envelope does not match pinned source")
    return output, path


def load_config(snapshot, snapshot_path, host):
    """Read the exact successful Config section, not the surrounding show log.

    Unlike a catalog preview, an Operation baseline must have a collector
    envelope and a matching canonical Config for this same host/generation.
    """
    from .overlay import parse_overlay_running_config
    from ..config_body import extract_nxos_config

    data = snapshot["hosts"][host]
    source = data["sources"]["running_config"]
    if source.get("parse_status") != "parsed":
        raise SnapshotBuildError("Config was not parsed")
    output, path = _read_source(
        source, snapshot_path, host,
        lambda command: (
            {"identifier": "running_config"}
            if normalize_command(command) == "show running-config" else None
        ),
    )
    body = extract_nxos_config(output.encode(), hostname=host).body.decode()
    if parse_overlay_running_config(body) != data.get("profiles", {}).get(
        "nxos-overlay", {}
    ).get("config"):
        raise SnapshotBuildError("Config does not match canonical Snapshot")
    return body, dict(source, file=str(path))


def load(snapshot, snapshot_path, host):
    documents, failures, evidence = [], [], []
    forwarding, forwarding_sources = [], []
    evpn, evpn_sources = [], []
    adjacency, adjacency_sources = [], []
    rib = None
    not_applicable = []
    try:
        bundle = load_health_routes(snapshot, snapshot_path)
        if bundle:
            rib = bundle["snapshot"]
            if rib["side"] != ("before" if snapshot["phase"] == "before" else "after"):
                raise RouteInputError("/route_diff", "Snapshot phase mismatch")
    except (RouteInputError, DocumentValidationError, OSError, ValueError):
        failures.append(
            dict(plane="RIB", reason="固定 RIB の原本・hash・phase を検証できません。")
        )
        rib = None
    data = snapshot["hosts"].get(host, {})
    expected = data.get("profiles", {}).get("route-leak", {})
    for identifier, source in sorted(data.get("sources", {}).items()):
        is_fib = identifier in FIB_COMMANDS
        is_evpn = evpn_parser.supported(identifier)
        is_adjacency = identifier in adjacency_parser.COMMANDS
        if not supported(identifier) and not is_fib and not is_evpn and not is_adjacency:
            continue
        category, plane = (
            ("adjacency", "ADJACENCY")
            if is_adjacency
            else ("forwarding", "FIB")
            if is_fib
            else ("evpn", "EVPN")
            if is_evpn
            else ("bgp", "BGP")
        )
        version = adjacency_parser.VERSION if is_adjacency else FIB_VERSION if is_fib else evpn_parser.VERSION if is_evpn else VERSION

        if is_adjacency and source.get("parser_version") in adjacency_parser.VERSIONS:
            version = source["parser_version"]

        def scope_for(command):
            if is_adjacency:
                return (
                    {"identifier": identifier}
                    if normalize_command(command) == adjacency_parser.COMMANDS[identifier]
                    else None
                )
            if is_fib:
                return (
                    {"identifier": identifier}
                    if normalize_command(command) == FIB_COMMANDS[identifier]
                    else None
                )
            return (
                evpn_parser.command_scope(command)
                if is_evpn
                else command_scope(command)
            )

        from .bgp_applicability import optional_unicast_absence

        exempt = optional_unicast_absence(data, identifier)
        try:
            scope = scope_for(source.get("command", ""))
            if (
                not scope
                or scope["identifier"] != identifier
                or source.get("status") != "success"
                or (source.get("parse_status") != "parsed" and not exempt)
                or source.get("confidence") != "high"
                or source.get("parser_version") != version
            ):
                raise SnapshotBuildError("incomplete command provenance")
            output, path = _read_source(source, snapshot_path, host, scope_for)
            if exempt:
                from .bgp_applicability import parse_unicast_config

                config_source = data["sources"]["running_config"]
                config, config_path = _read_source(
                    config_source,
                    snapshot_path,
                    host,
                    lambda command: (
                        {"identifier": "running_config"}
                        if normalize_command(command) == "show running-config"
                        else None
                    ),
                )
                unicast = parse_unicast_config(config)
                if (
                    output.strip()
                    or unicast is None
                    or unicast != data.get("common", {}).get("bgp_unicast_config")
                    or unicast[scope["af"]] is not False
                ):
                    raise SnapshotBuildError(
                        "unicast absence is not proved by raw Config"
                    )
                not_applicable.append(
                    dict(
                        command_id=identifier,
                        af=scope["af"],
                        reason=exempt,
                        source=dict(source, file=str(path)),
                        config_source=dict(config_source, file=str(config_path)),
                    )
                )
                continue
            if is_adjacency:
                af = "ipv4" if identifier == "arp_all_vrfs" else "ipv6"
                document = adjacency_parser.parse(output, af, version=version)
            else:
                _, parsed = parse_nxos_command(identifier, output, device_type="nxos")
                document = parsed["route-leak"][category][identifier]
            if is_evpn:
                evpn_parser.validate_scope(document, scope)
            offset = int(source.get("output_start_line", 1)) - 1
            if is_adjacency:
                adjacency_parser.offset_lines(document, offset)
            elif is_fib:
                offset_lines(document, offset)
            else:
                for entry in document["entries"]:
                    entry["line"] += offset
                    for item in entry["paths"]:
                        item["line_start"] += offset
                        item["line_end"] += offset
            if document != expected.get(category, {}).get(identifier):
                raise SnapshotBuildError("normalized evidence does not match source")
        except (SnapshotBuildError, ParserError, OSError, KeyError, ValueError):
            failures.append(
                dict(
                    plane=plane,
                    command_id=identifier,
                    reason=f"固定 {plane} の収集状態・原本・scope・解析結果を検証できません。",
                )
            )
            continue
        (adjacency if is_adjacency else forwarding if is_fib else evpn if is_evpn else documents).append(document)
        (
            adjacency_sources if is_adjacency else forwarding_sources if is_fib else evpn_sources if is_evpn else evidence
        ).append(
            dict(
                command_id=identifier,
                command=source["command"],
                sha256=source["sha256"],
                file=str(path),
                collected_at=source.get("collected_at"),
                start_line=source.get("output_start_line"),
                end_line=source.get("output_end_line"),
            )
        )
    return dict(
        rib=rib,
        bgp=documents,
        failures=failures,
        sources=evidence,
        forwarding=forwarding,
        forwarding_sources=forwarding_sources,
        evpn=evpn,
        evpn_sources=evpn_sources,
        adjacency=adjacency,
        adjacency_sources=adjacency_sources,
        not_applicable=not_applicable,
    )
