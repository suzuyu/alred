"""Read the same saved Checklist as the results page. No AI transport."""

from functools import lru_cache
import time

import ijson

from ..report_export import safe_cell
from .checklist_triage import Triage
from .config import WebUIError
from .saved_insights import MAX_ROWS, STATES, invalid, limit, metadata, verified_health


def endpoint(value):
    if not isinstance(value, dict):
        return None
    node = value.get("node")
    port = value.get("interface")
    if not isinstance(node, str) or not node or len(node) > 256:
        return None
    return {
        "node": safe_cell(node),
        "interface": safe_cell(port)
        if isinstance(port, str) and len(port) <= 256
        else "",
    }


def diagnostics(check):
    # Only the evaluator's own mismatch records. Do not correlate by hostname
    # against a different run, or expose arbitrary fields from the snapshot.
    after = check.get("after")
    if (
        check.get("check_id")
        not in {"lldp_description_consistency", "eos_lldp_description_consistency"}
        or check.get("result") not in ("FAIL", "WARN")
        or not isinstance(after, dict)
        or not isinstance(after.get("diagnostics"), list)
    ):
        return []
    links = []
    for item in after["diagnostics"]:
        if not isinstance(item, dict) or item.get("code") not in (
            "LLDP_DESC_DEVICE_CONFLICT",
            "LLDP_DESC_INTERFACE_CONFLICT",
        ):
            continue
        if len(links) >= 256:
            limit()
        links.append(
            dict(
                code=item["code"],
                local=endpoint(item.get("local_endpoint")),
                observed=endpoint(item.get("observed_endpoint")),
                configured=endpoint(item.get("configured_endpoint")),
            )
        )
    return links


def read(stream, position, triage=None):
    deadline = time.monotonic() + 10
    meta = metadata(stream, deadline)
    stream.seek(0)
    rows = []
    links = None
    clean = lru_cache(maxsize=4096)(safe_cell)
    size = 0
    for index, check in enumerate(ijson.items(stream, "checks.item")):
        if index >= MAX_ROWS or time.monotonic() > deadline:
            limit()
        if not isinstance(check, dict):
            invalid()
        fields = (
            check.get("host") or check.get("device"),
            check.get("profile"),
            check.get("check_id"),
        )
        status = check.get("result")
        if status not in STATES or not all(
            isinstance(v, str) and v and len(v) <= 256 for v in fields
        ):
            invalid()
        if position is not None:
            if position == index:
                links = diagnostics(check)
            continue
        row = [clean(v) for v in fields] + [status]
        size += sum(len(v.encode()) for v in row)
        if size > 8 * 1024**2:
            limit()
        rows.append(row)
        if triage is not None:
            triage.add(index, check, meta["profile_sha256"])
    if position is not None:
        if links is None:
            invalid()
        return dict(links=links)
    result = dict(rows=rows, skipped=meta.get("skipped", 0))
    if triage is not None:
        result.update(
            observations=triage.observations,
            identities=triage.identities,
            completed=meta.get("completed_at"),
        )
    return result


def findings(reader, token, ident, artifact, generation, position=None, triage=False):
    if position is not None and triage:
        invalid()
    if position is not None or triage:
        reader.require_raw(token, ident)
    with verified_health(reader, token, ident, artifact) as (
        payload,
        result,
        manifest,
        entry,
        stream,
    ):
        if entry["sha256"] != generation:
            raise WebUIError(
                "WEBUI_FINDINGS_STALE", "保存結果を選び直してください。", 409
            )
        try:
            if not triage:
                return read(stream, position)
            ids = reader.listing_metadata(payload, result)["fabric_ids"]
            fabric = ids[0] if len(ids) == 1 else None
            if payload.get("fabric_groups"):
                fabric = next(
                    f["id"]
                    for f in manifest["fabric_results"]
                    if f.get("result_path") == entry["path"]
                )
            return read(stream, None, Triage(payload, fabric))
        except (ijson.JSONError, ValueError, TypeError, ArithmeticError):
            invalid()
