"""Bounded NX-OS module inventory, independent of the observed FIB tables."""

import re

from ..schema import validate_document

VERSION = "1.0"
HEADINGS = (
    r"Mod\s+Ports\s+Module-Type\s+Model\s+Status",
    r"Mod\s+Sw\s+Hw\s+Slot",
    r"Mod\s+MAC-Address\(es\)\s+Serial-Num",
    r"Mod\s+Online Diag Status",
)


def parse(text):
    tables = [dict() for _ in HEADINGS]
    section = -1
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or re.fullmatch(r"[- ]+", line):
            continue
        heading = next((i for i, pattern in enumerate(HEADINGS) if re.fullmatch(pattern, line)), None)
        if heading is not None:
            if heading != section + 1:
                raise ValueError("module headings are missing, reordered or repeated")
            section = heading
            continue
        if line == "* this terminal session" and section == 3:
            continue
        if section < 0:
            raise ValueError("module heading is required")
        identifier, separator, remainder = line.partition(" ")
        if not separator or not identifier.isdigit() or not 1 <= int(identifier) <= 255:
            raise ValueError("unknown module row")
        ident = int(identifier)
        if ident in tables[section]:
            raise ValueError("duplicate module row")
        fields = remainder.split()
        if section == 0:
            match = re.fullmatch(r"(\d+)\s+(.+?)\s{2,}(\S+)\s{2,}(.+)", remainder.strip())
            if not match:
                raise ValueError("unknown module columns")
            ports, kind, model, state = match.groups()
            value = dict(module=ident, ports=int(ports), type=kind, model=model,
                         status=state.removesuffix(" *"), line=number)
        elif section == 1:
            if len(fields) != 3:
                raise ValueError("unknown module software columns")
            value = dict(version=fields[0], hardware=fields[1], slot=fields[2])
        elif section == 2:
            if len(fields) != 4 or fields[1] != "to" or not all(
                re.fullmatch(r"[0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5}", fields[i]) for i in (0, 2)
            ):
                raise ValueError("unknown module inventory columns")
            value = {}  # Validate the join without retaining serial/MAC values.
        else:
            if not remainder.strip():
                raise ValueError("module diagnostic status is missing")
            value = dict(diagnostic=remainder.strip())
        tables[section][ident] = value
    if section != 3 or not tables[0] or any(set(t) != set(tables[0]) for t in tables):
        raise ValueError("incomplete module inventory")
    rows = [dict(tables[0][ident], **tables[1][ident], **tables[3][ident]) for ident in sorted(tables[0])]
    result = dict(schema_version=1, modules=rows)
    validate_document(result, kind="RouteModuleEvidence")
    return result


def required(document):
    """Resolve only the qualified virtual chassis layout; unknown is not empty."""
    validate_document(document, kind="RouteModuleEvidence")
    rows = document["modules"]
    if len(rows) != 2 or len({r["module"] for r in rows}) != 2:
        raise ValueError("unsupported module layout")
    linecards = [r for r in rows if r["model"] == "N9K-X9364v"]
    supervisors = [r for r in rows if r["model"] == "N9K-vSUP"]
    if len(linecards) != 1 or len(supervisors) != 1:
        raise ValueError("unqualified forwarding module model")
    lc, sup = linecards[0], supervisors[0]
    if (any(r["version"] != "10.6(4)" or r["diagnostic"] != "Pass" for r in rows)
            or (lc["module"], lc["ports"], lc["slot"], lc["status"]) != (1, 64, "LC1", "ok")
            or (sup["ports"], sup["slot"], sup["status"]) != (0, "SUP1", "active")):
        raise ValueError("module software, slot or operational state is not qualified")
    return [lc["module"]]


def load(snapshot, snapshot_path, host):
    from .route_leak_sources import _read_source
    from .commands import normalize_command
    from .snapshot import SnapshotBuildError

    data = snapshot["hosts"][host]
    source = data["sources"]["modules"]
    if source.get("parse_status") != "parsed" or source.get("parser_version") != VERSION:
        raise SnapshotBuildError("module provenance is incomplete")
    text, path = _read_source(source, snapshot_path, host,
        lambda cmd: {"identifier": "modules"} if normalize_command(cmd) == "show module" else None)
    document = parse(text)
    if document != data.get("profiles", {}).get("route-leak", {}).get("modules"):
        raise SnapshotBuildError("module inventory does not match its source")
    return required(document), dict(source, file=str(path))
