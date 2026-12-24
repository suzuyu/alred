"""Read only verified saved checklists through the existing Web ACL."""

from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from threading import Lock
from ..collection_catalog import CatalogError
import hmac
import json
import time
import re
import ijson

from ..report_tables import checks
from .ai_store import denied, key
from .ai_health_fields import describe
from .ai_subject import recheck
from .artifact_sources import path_for
from .artifact_views import resolve, verified
from .saved_results import SavedResults
from .jobs import has_published_result

STATES = {"PASS", "FAIL", "WARN", "UNKNOWN", "NOT_APPLICABLE"}


class SavedAccess(SavedResults):
    @contextmanager
    def mcp_audit(self, deadline):
        """Queue only the final audit, without holding a reader or a file."""
        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                denied("AI_BUSY", 429)
            return seconds

        lock = self.store.mcp_audit_lock
        if not lock.acquire(timeout=remaining()):
            denied("AI_BUSY", 429)
        try:
            with self.store.transaction(timeout=remaining()) as db:
                yield db
                # SQLite applies its timeout separately at BEGIN and COMMIT.
                db.execute(f"PRAGMA busy_timeout={int(remaining() * 1000)}")
        finally:
            lock.release()

    def artifact_access(self):
        # access() rechecks the bound subject without updating session activity.
        return self.store.read_snapshot()

    def access(self, db, token, ident=None):
        recheck(self.jobs, db, token)
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        actor = {"user_id": token.user}
        if not visible(self, db, actor, row, token):
            denied("AI_RESULT_UNAVAILABLE", 404)
        return actor, row


def synthetic_source(row):
    return (
        "synthetic:"
        + row["id"]
        + ":"
        + str(json.loads(row["result"]).get("artifacts_sha256", ""))
    )


def visible(service, db, actor, row, s):
    if (
        not row
        or row["state"] != "succeeded"
        or not has_published_result(row)
        or not service.allowed(db, actor, row)
    ):
        return False
    if s.channel == "mcp" and synthetic_source(row) not in s.permits:
        return False
    return not json.loads(row["result"]).get("purge")


def handle(secret, s, *parts):
    return hmac.digest(
        secret, json.dumps([s.evidence_binding or s.binding, *parts]).encode(), "sha256"
    ).hex()


def result_handle(secret, s, row, epoch, fabric=None):
    generation = json.loads(row["result"]).get("artifacts_sha256")
    return (
        epoch
        + handle(
            secret,
            s,
            "result",
            row["id"],
            generation,
            epoch,
            *([fabric] if fabric else []),
        )[12:]
    )


def target_binding(secret, s, payload):
    return handle(
        secret,
        s,
        "health-targets",
        payload.get("shared_fabric_id"),
        payload.get("inspection_targets"),
        payload.get("fabric_groups"),
        [r.get("fabric_ids") for r in payload.get("rows") or []],
    )


def confirm_sources(jobs, db, s, sources):
    access = SavedAccess(jobs, s.project, s.scope)
    secret = key(jobs.store)
    if any(r.get("diagnostics") for r in sources):
        access.sensitive = True
    checked = [*sources, *(r["baseline"] for r in sources if r.get("baseline"))]
    checked.extend(r["related"] for r in sources if r.get("related"))
    for ident, ref, fabric, binding in {
        (row["job"], row["ref"], row.get("fabric"), row.get("target_binding"))
        for row in checked
    }:
        _, row = access.access(db, s, ident)
        if binding and binding != target_binding(secret, s, json.loads(row["payload"])):
            denied("AI_STALE", 409)
        if not hmac.compare_digest(
            ref, result_handle(secret, s, row, ref[:12], fabric)
        ):
            denied("AI_STALE", 409)


def lookup(jobs, s, ref=None, *, synthetic=False, pinned=False, mark_synthetic=False,
           refresh=False):
    access = SavedAccess(jobs, s.project, s.scope)
    secret = key(jobs.store)
    items = []
    now = int(jobs.store.clock())
    listing_epoch = f"{now // 600 * 600 if s.channel == 'mcp' else now // 60 * 60:012x}"
    epoch = ref[:12] if ref else listing_epoch
    if not re.fullmatch("[a-f0-9]{12}", epoch):
        denied("AI_STALE", 409)
    old = refreshed = None
    if not pinned and not 0 <= now - int(epoch, 16) < 600:
        if not refresh or s.channel != "chat" or int(epoch, 16) > now:
            denied("AI_STALE", 409)
        # Rebuild the authorized options list. The old handle identifies the
        # exact selection only and cannot authorize access to the artifact.
        old, ref, epoch = ref, None, listing_epoch
    # An interrupted scan can outlive Connection.close() via a traceback.
    # Finalize its statement before releasing the snapshot to other writers.
    with jobs.store.read_snapshot() as db, closing(db.cursor()) as rows:
        recheck(jobs, db, s)
        rows.execute(
            "SELECT * FROM jobs WHERE project=? AND state='succeeded' AND json_extract(payload,'$.kind') IN ('health-snapshot','managed-health') ORDER BY updated DESC,id LIMIT 2001",
            (s.project,),
        )
        deadline = time.monotonic() + 5
        for n, row in enumerate(rows):
            if n >= 2000 or time.monotonic() > deadline:
                denied("AI_NARROW_SCOPE", 422)
            if not visible(access, db, {"user_id": s.user}, row, s):
                continue
            generation = json.loads(row["result"]).get("artifacts_sha256")
            if not generation or synthetic and synthetic_source(row) not in s.permits:
                continue
            groups = json.loads(row["payload"]).get("fabric_groups") or []
            if groups and s.channel != "chat":
                continue
            for group in groups or [None]:
                fabric = group["id"] if group else None
                rid = result_handle(secret, s, row, epoch, fabric)
                if ref == rid:
                    return row["id"], fabric, generation
                if ref is not None:
                    continue
                if len(items) == 200:
                    if old:
                        denied("AI_STALE", 409)
                    return items, True
                if old and hmac.compare_digest(
                    old, result_handle(secret, s, row, old[:12], fabric)
                ):
                    refreshed = rid
                    break
                item = dict(
                    ref=rid, observed_at=None, job=row["id"], saved_at=row["updated"]
                )
                if group:
                    item.update(fabric=fabric, fabric_name=group["name"])
                if mark_synthetic:
                    item["synthetic"] = synthetic_source(row) in s.permits
                items.append(item)
            if refreshed:
                break
    if old:
        if not refreshed:
            denied("AI_STALE", 409)
        return lookup(jobs, s, refreshed, synthetic=synthetic)
    if ref is not None:
        denied("AI_RESULT_UNAVAILABLE", 404)
    return items, False


# A bounded cache of aliases only. It cannot substitute for verified() or the ACL.
_recent = OrderedDict()
_lock = Lock()
_cold_parse = Lock()
LARGE_INPUT = 256 * 1024


def cached_rows(tag):
    with _lock:
        now = time.monotonic()
        for k in list(_recent):
            if _recent[k][0] <= now:
                del _recent[k]
        if tag in _recent:
            _recent.move_to_end(tag)
            return _recent[tag][1]
    return None


FOCUS = {
    "ospf": {"ospf_neighbor_health", "eos_ospf_neighbors"},
    "errors": {"interface_error_health"},
    "utilization": {"interface_utilization"},
    "bgp": {
        "border_evpn_bgp_health",
        "evpn_bgp_health",
        "bgp_health",
        "bgp_ipv4_health",
        "bgp_dynamic_neighbor_health",
        "eos_bgp_ipv4_summary",
    },
    "ntp": {"ntp_health", "eos_ntp_status"},
    "lldp": {"lldp_description_consistency", "lldp_evidence_completeness",
             "eos_lldp_description_consistency", "eos_lldp_evidence_completeness"},
    "evpn": {"evpn_bgp_health", "border_evpn_bgp_health", "nve_peer_regression",
             "nve_interface_health", "nve_vni_health", "evpn_route_health"},
    "vpc": {"vpc_health", "port_channel_health"},
    "environment": {"environment_health", "eos_environment"},
}


def checklist(
    jobs,
    s,
    ref,
    *,
    synthetic=False,
    pinned=False,
    detailed=False,
    expected_sha=None,
    focus=None,
    refresh=False,
    audit_deadline=None,
):
    started = time.monotonic()
    ident, fabric, generation = lookup(jobs, s, ref, synthetic=synthetic, pinned=pinned,
                                       refresh=refresh)
    access = SavedAccess(jobs, s.project, s.scope)
    payload, result, manifest, entry, path = resolve(access, s, ident)
    if result["artifacts_sha256"] != generation:
        denied("AI_STALE", 409)
    if fabric:
        children = [r for r in manifest.get("fabric_results", []) if r["id"] == fabric]
        if len(children) != 1 or children[0]["state"] != "succeeded":
            denied("AI_RESULT_UNAVAILABLE", 404)
        target = children[0].get("result_path")
        matches = [f for f in manifest["files"] if f["path"] == target]
        if (
            len(matches) != 1
            or not target.startswith(f"fabrics/{fabric}/")
            or any(t in {"", ".", ".."} for t in target.split("/"))
            or sum(f["id"] == matches[0]["id"] for f in manifest["files"]) != 1
        ):
            denied("AI_INVALID_RESULT", 422)
        entry = matches[0]
        path = path_for(access.folder(ident, payload), entry)
    if expected_sha is not None and entry["sha256"] != expected_sha:
        denied("AI_STALE", 409)
    if path.name != "health-result.json":
        denied("AI_UNSUPPORTED_RESULT", 422)
    if entry["size"] > 64 * 1024**2:
        denied("AI_NARROW_SCOPE", 422)
    secret = key(jobs.store)
    tag = handle(
        secret,
        s,
        "verified",
        focus,
        detailed,
        s.binding,
        s.user,
        s.scope,
        ident,
        entry["id"],
        entry["sha256"],
        ref,
        payload["required_scopes"],
    )
    with verified(access, s, ident, path, entry, audit_deadline=audit_deadline) as stream:
        prior = cached_rows(tag)
        if prior is not None:
            return [dict(r) for r in prior]
        # Avoid contention on thousands of per-row HMACs during simultaneous cold reads.
        large = entry["size"] >= LARGE_INPUT
        if large and not _cold_parse.acquire(
            timeout=max(0, started + 3 - time.monotonic())
        ):
            denied("AI_BUSY", 429)
        try:
            deadline = started + 4 if s.channel == "mcp" else time.monotonic() + 5
            rows = read_rows(
                stream,
                s,
                secret,
                payload,
                ref,
                ident,
                entry,
                deadline=deadline,
                detailed=detailed,
                focus=focus,
            )
            if fabric:
                for row in rows:
                    row["fabric"] = fabric
        except (CatalogError, ijson.JSONError):
            denied("AI_INVALID_RESULT", 422)
        finally:
            if large:
                _cold_parse.release()
    # Detailed rows contain real identifiers. Keep only pseudonymous projections
    # between requests, even for a single authorized session.
    if not detailed and len(rows) >= 500:
        with _lock:
            _recent[tag] = (time.monotonic() + 60, tuple(dict(r) for r in rows))
            _recent.move_to_end(tag)
            if len(_recent) > 8:
                _recent.popitem(last=False)
    return rows


def observation(evidence, source, ref):
    """Use one unambiguous device observation, never an upload or Job time."""
    unknown = {"observed_at": None, "freshness": "unknown"}
    if source != "device" or not isinstance(evidence, list) or not evidence:
        return unknown
    instant = collection = None
    for entry in evidence:
        if not isinstance(entry, dict) or entry.get("parse_status") != "parsed":
            return unknown
        cid = entry.get("collection_id")
        stamp = entry.get("collected_at")
        if (
            not isinstance(cid, str) or not cid.strip()
            or (collection is not None and cid != collection)
            or not isinstance(stamp, str)
            or not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
                stamp, re.ASCII,
            )
        ):
            return unknown
        try:
            at = datetime.fromisoformat(stamp).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            return unknown
        if instant is not None and at != instant:
            return unknown
        collection, instant = cid, at
    # The signed result handle fixes the reference minute even on history reads.
    age = int(ref[:12], 16) - instant.timestamp()
    if age < 0:
        return unknown
    return {"observed_at": instant.isoformat(), "freshness": "old" if age >= 86400 else "recent"}


def read_rows(
    stream,
    s,
    secret,
    payload,
    ref,
    ident,
    entry,
    *,
    deadline=None,
    detailed=False,
    focus=None,
):
    if deadline is None:
        deadline = time.monotonic() + 5
    count = 0
    resources = {}
    rows = []
    metadata = {}
    try:
        for name, event, value in ijson.parse(stream):
            if time.monotonic() > deadline:
                denied("AI_NARROW_SCOPE", 422)
            if name == "checks.item" and event == "start_map":
                count += 1
                if count > 10000:
                    denied("AI_NARROW_SCOPE", 422)
            if name == "checks.item.resource":
                if (
                    count in resources
                    or event not in {"string", "null"}
                    or len(value or "") > 4096
                ):
                    denied("AI_INVALID_RESULT", 422)
                resources[count] = value
            if name in {
                "schema_version",
                "profile_sha256",
                "phase",
                "completed_at",
            }:
                if name in metadata:
                    denied("AI_INVALID_RESULT", 422)
                metadata[name] = value
    except ijson.JSONError:
        denied("AI_INVALID_RESULT", 422)
    if (
        type(metadata.get("schema_version")) != int
        or metadata["schema_version"] != 1
        or not re.fullmatch(
            "sha256:[0-9a-f]{64}", str(metadata.get("profile_sha256", ""))
        )
    ):
        denied("AI_INVALID_RESULT", 422)
    stream.seek(0)
    if detailed:
        from .saved_insights import metadata as validate_metadata

        try:
            validate_metadata(stream, deadline)
        except (ValueError, TypeError, OverflowError):
            denied("AI_INVALID_RESULT", 422)
        stream.seek(0)
    aliases = {}
    version = handle(secret, s, metadata["profile_sha256"])
    for n, (host, profile, check, status, _) in enumerate(checks(stream)):
        if time.monotonic() > deadline or n >= 10000:
            denied("AI_NARROW_SCOPE", 422)
        if (
            not all(
                isinstance(v, str) and v and len(v) <= 256
                for v in (host, profile, check, status)
            )
            or status not in STATES
        ):
            denied("AI_INVALID_RESULT", 422)
        if host not in aliases:
            aliases[host] = handle(secret, s, "host", payload["required_scopes"], host)[
                :12
            ]
        device = aliases[host]
        item = handle(secret, s, "check", profile, check)[:12]
        resource = resources.get(n + 1)
        rows.append(
            dict(
                **(
                    {"resource_key": handle(secret, s, "resource", resource)}
                    if resource
                    else {}
                ),
                **({"_matches": check in FOCUS[focus]} if focus else {}),
                row_ref=handle(secret, s, ref, n),
                device=device,
                check=item,
                status=status,
                position=n,
                profile_version=version,
                observed_at=None,
                freshness="unknown",
                artifact=entry["id"],
                job=ident,
                ref=ref,
            )
        )
    if not rows:
        denied("AI_NO_ROWS", 404)
    if detailed:
        stream.seek(0)
        seen = 0
        for n, item in enumerate(ijson.items(stream, "checks.item")):
            if time.monotonic() > deadline:
                denied("AI_NARROW_SCOPE", 422)
            if (
                n >= len(rows)
                or not isinstance(item, dict)
                or not isinstance(item.get("check_id"), str)
                or item.get("result") != rows[n]["status"]
            ):
                denied("AI_INVALID_RESULT", 422)
            host = item.get("host") or item.get("device") or "—"
            profile = item.get("profile") or "unknown"
            if (
                not isinstance(host, str)
                or aliases.get(host) != rows[n]["device"]
                or not isinstance(profile, str)
                or handle(secret, s, "check", profile, item["check_id"])[:12]
                != rows[n]["check"]
            ):
                denied("AI_INVALID_RESULT", 422)
            rows[n]["_detail"] = describe(item)
            rows[n]["_detail"]["observation"] = observation(
                item.get("evidence"), payload.get("input_source"), ref
            )
            seen += 1
        if seen != len(rows):
            denied("AI_INVALID_RESULT", 422)
    return rows


def projection(row):
    return {k: row[k] for k in ("device", "check", "status", "row_ref")}
