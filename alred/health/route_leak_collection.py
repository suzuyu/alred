"""Bounded second-stage commands from this host's successful BGP tables.

This is a collection plan, not a health verdict. It never opens a connection.
"""

import hashlib
import re

from .route_leak_bgp import BgpEvidenceError, VERSION, command_scope, parse
from ..schema import validate_document

MAX_DETAILS = 10000
BASE_IDS = {f"bgp_{af}_all_vrfs" for af in ("ipv4", "ipv6")}


def table_commands(evidence, af):
    validate_document(evidence, kind="RouteLeakBgpEvidence")
    commands = set()
    for entry in evidence["entries"]:
        vrf = entry["vrf"]
        if (
            entry["detail"]
            or entry["af"] != af
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", vrf)
            or vrf.casefold() == "all"
        ):
            raise BgpEvidenceError("invalid table scope")
        command = f"show bgp vrf {vrf} {af} unicast {entry['prefix']}"
        scope = command_scope(command)
        if scope is None or scope["prefix"] != entry["prefix"]:
            raise BgpEvidenceError("invalid canonical prefix")
        commands.add(command)
    return sorted(commands)


def detail_plan(results):
    sources, commands, unresolved, seen = [], set(), [], set()
    for result in results:
        scope = command_scope(result.command)
        if not scope or scope["identifier"] not in BASE_IDS:
            continue
        identifier = scope["identifier"]
        source = dict(
            command=result.command,
            command_id=identifier,
            sha256="sha256:" + hashlib.sha256(result.output.encode()).hexdigest(),
        )
        sources.append(source)
        reason = None
        if identifier in seen:
            reason = "duplicate_base_command"
        elif not result.ok:
            reason = "collection_failed"
        elif result.output_format not in {None, "text"}:
            reason = "text_required"
        else:
            try:
                evidence = parse(result.output)
                commands.update(table_commands(evidence, scope["af"]))
            except BgpEvidenceError:
                reason = "table_parse_incomplete"
        if reason:
            unresolved.append(dict(command_id=identifier, reason=reason))
        seen.add(identifier)
    for identifier in sorted(BASE_IDS - seen):
        unresolved.append(dict(command_id=identifier, reason="base_command_missing"))
    if any(u["reason"] == "duplicate_base_command" for u in unresolved):
        commands.clear()
    if len(commands) > MAX_DETAILS:
        unresolved.append(dict(command_id="bgp_detail", reason="detail_limit_exceeded"))
        commands.clear()
    return dict(
        schema_version=1,
        kind="RouteLeakDetailCollectionPlan",
        parser_version=VERSION,
        status="INCOMPLETE" if unresolved else "RESOLVED",
        sources=sources,
        commands=sorted(commands),
        unresolved=unresolved,
    )
