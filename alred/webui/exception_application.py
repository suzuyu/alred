"""Independent, immutable per-result decisions. Never change a HealthResult."""

from collections import Counter, OrderedDict
from threading import Lock
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
import time

from ..health.evaluator import RESULT_ORDER
from ..health.check_exceptions import VERSION, identify
from ..project import ProjectError
from ..report_export import safe_cell
from .artifact_sources import manifest_paths
from .check_exceptions import guarded, preview
from .config import WebUIError
from .exception_conditions import Condition, Preview, limit, stale
from .exception_evidence import (
    Proof,
    devices_for,
    read_result,
    select_fabric,
    verify_rows,
)
from .exception_rules import (
    UnknownPolicy,
    unknown_policy,
    allowed,
    digest,
    event_key,
    matches,
    state,
)
from .exception_store import latest
from .large_files import fail, opened, strict_json
from .project_inventory import ProjectInventory
from .reference_access import authorized, controls


def permitted(jobs, db, r):
    user = db.execute("SELECT * FROM users WHERE id=?", (r["actor"],)).fetchone()
    return bool(
        user
        and jobs.store._available(user)
        and allowed(jobs.iam, db, r["actor"], r["project"])
    )


def frozen(jobs, db, project, now):
    rules = [r for r in latest(db, project) if state(r, now) == "active"]
    owners = {}
    for r in rules:
        key = r["actor"]
        if key not in owners:
            owners[key] = (permitted(jobs, db, r), digest(controls(db, key)))
        r["authorized"] = owners[key][0]
    return dict(start=now, rules=rules, owners=owners)


def observed(row, event):
    values = (
        [event.observed]
        if event.observed
        else [v.get("collected_at") for v in row["evidence"]]
    )
    if not values:
        return None
    try:
        instants = [datetime.fromisoformat(v) for v in values]
    except (ValueError, TypeError):
        return None
    if any(t.tzinfo is None for t in instants):
        return None
    return min(t.timestamp() for t in instants), max(t.timestamp() for t in instants)


def decide(
    fixed,
    fabric,
    generation,
    profile,
    document,
    findings,
    deadline,
    *,
    simulation=False,
):
    by_check = {}
    for r in fixed["rules"]:
        policy = r["policy"]
        target = next((t for t in policy["targets"] if t["fabric"] == fabric), None)
        if target:
            c = Condition.model_validate(policy["condition"])
            by_check.setdefault((c.profile, c.check_id), []).append(
                (r, target, c, c.matcher())
            )
    decisions = {}
    uses = {}
    for f in findings:
        for index, event in enumerate(f.events):
            if f.held:
                continue
            key = f"{f.position}/{index}"
            decision = dict(
                applied=[],
                held=[],
                changed=[],
                first=[],
                observed=None,
                identity=event_key(f, event),
            )
            for rule, t, c, match in by_check.get((f.profile, f.check), ()):
                if time.monotonic() > deadline:
                    limit()
                if f.device not in t["devices"] or not matches(c, match, event):
                    continue
                p = rule["policy"]
                version = f"{rule['id']}:{rule['version']}"
                old = t["known"].get(decision["identity"], "")
                changed = old and old != digest([event.severity, event.detail])
                if changed:
                    decision["changed"].append(version)
                if old == "":
                    decision["first"].append(version)
                times = observed(document["checks"][f.position], event)
                decision["observed"] = times
                if (
                    not rule["authorized"]
                    or p["format"] != VERSION
                    or p["generation"] != generation
                    or not t["profile_hash"]
                    or t["profile_hash"] != profile.get(c.profile)
                    or old is None
                    or f.ambiguous
                    or (changed and p["on_change"] == "hold")
                    or (
                        not simulation
                        and (
                            not times
                            or times[0] < int(fixed["start"])
                            or times[1] > time.time()
                            or times[0] < p["start"]
                            or (p["until"] is not None and times[1] >= p["until"])
                        )
                    )
                ):
                    decision["held"].append(version)
                else:
                    decision["applied"].append(version)
                    uses[version] = uses.get(version, 0) + 1
            if decision["applied"] or decision["held"]:
                decisions[key] = decision
    return dict(decisions=decisions, uses=uses, started=fixed["start"], version=VERSION)


def read_verified(path, expected):
    with opened(path) as stream:
        data = stream.read(64 * 1024**2 + 1)
    if len(data) > 64 * 1024**2 or sha256(data).hexdigest() != expected:
        fail()
    return data


def evaluate(jobs, row, payload, folder, result):
    fixed = row.get("check_rules")
    if not fixed:
        return None
    try:
        deadline = time.monotonic() + 15
        project = row["project"]
        inv = ProjectInventory(jobs.iam, jobs)
        with jobs.store.transaction() as db:
            _, service = inv.registered(db, project)
        current = service.inspect()
        if current["pending"] or current["current"] != payload["state"]["current"]:
            return {}
        manifest = strict_json(
            read_verified(folder / "artifacts.json", result["artifacts_sha256"])
        )
        paths = (
            [
                f["result_path"]
                for f in manifest.get("fabric_results", [])
                if f["state"] == "succeeded"
            ]
            if payload.get("fabric_groups")
            else [manifest["result_path"]]
        )
        assessments = {}
        with manifest_paths(folder, manifest["files"]) as resolve:
            for path in paths:
                selected = select_fabric(payload, manifest, path)
                entry = next(f for f in manifest["files"] if f["path"] == path)
                raw = read_verified(resolve(entry), entry["sha256"])
                doc = read_result(BytesIO(raw), deadline)
                devices = devices_for(current, selected, verify_rows(doc, selected))
                proof = Proof(manifest, entry, doc, selected, resolve, deadline)
                findings = list(
                    guarded(identify(doc["checks"], devices, proof.evidence), deadline)
                )
                assessments[entry["id"]] = dict(
                    generation=entry["sha256"],
                    **decide(
                        fixed,
                        selected["shared_fabric_id"],
                        current["current"],
                        selected["profile_hashes"],
                        doc,
                        findings,
                        deadline,
                    ),
                )
                group = assessments[entry["id"]]
                summary = assessment_summary(assessment_rows(findings, group)[0], doc)[
                    "operational"
                ]
                group["verdict"] = compact(summary, selected["shared_fabric_id"])
        return assessments
    except (
        WebUIError,
        ProjectError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        StopIteration,
        OSError,
        RecursionError,
    ):
        return {}


def publish(jobs, db, row, payload, result, assessments):
    if not assessments:
        return
    fixed = row["check_rules"]
    project = row["project"]
    now = time.time()
    try:
        current = {r["id"]: r for r in latest(db, project)}
        if any(
            not (new := current.get(r["id"]))
            or new["version"] != r["version"]
            or state(new, now) != "active"
            or not permitted(jobs, db, r)
            or fixed["owners"][r["actor"]][1] != digest(controls(db, r["actor"]))
            for r in fixed["rules"]
        ):
            return
        inv = ProjectInventory(jobs.iam, jobs)
        _, service = inv.registered(db, project)
        with service.locked(readonly=True) as local:
            inv.require_identity(db, project, {"project": service.meta(local)})
            revision, pending = local.execute(
                "SELECT current,pending FROM state WHERE id=1"
            ).fetchone()
            if pending or revision != payload["state"]["current"]:
                return
            document = json.dumps(assessments, separators=(",", ":"))
            if len(document) > 8 * 1024**2:
                return
            db.execute(
                """INSERT INTO check_rule_results VALUES(?,?,?,?,?)
                        ON CONFLICT(project,job) DO NOTHING""",
                (project, row["id"], result["artifacts_sha256"], now, document),
            )
    except (
        WebUIError,
        ProjectError,
        ValueError,
        KeyError,
        OSError,
    ):
        # A missing record is reported as unconfirmed. Never publish partial deductions.
        return
    except sqlite3.OperationalError:
        # SQLite may have rolled back the enclosing transaction (e.g. disk full).
        if not db.in_transaction:
            raise
        return


def assessment_rows(findings, group):
    decisions = group["decisions"] if group else {}
    rows = []
    remaining = set()
    for f in findings:
        for index, e in enumerate(f.events or [None]):
            record = decisions.get(f"{f.position}/{index}", {})
            if record and (not e or record["identity"] != event_key(f, e)):
                stale()
            status = (
                "held"
                if f.held or record.get("held") and not record.get("applied")
                else "excluded"
                if record.get("applied")
                else "remaining"
            )
            if status != "excluded":
                remaining.add(f.position)
            rows.append(
                dict(
                    position=f.position,
                    host=f.host,
                    profile=safe_cell(f.profile),
                    check=safe_cell(f.check),
                    result=f.original,
                    severity=e.severity if e else f.original,
                    detail=e.detail if e else None,
                    state=status,
                    versions=record.get("applied", []),
                    held_versions=record.get("held", []),
                    changed=bool(record.get("changed")),
                    first=bool(record.get("first")),
                )
            )
    return rows, remaining


def project_result(known, unknown_profiles, policy):
    included = any(policy.applies(name) for name in unknown_profiles)
    return dict(
        result=max(
            known,
            "UNKNOWN" if included else "NOT_APPLICABLE",
            key=RESULT_ORDER.__getitem__,
        ),
        ignored_unknown=any(not policy.applies(name) for name in unknown_profiles),
    )


def operational(document, remaining, excluded, partial, held, policy):

    original, counts, removed = Counter(), Counter(), Counter()
    profiles = {}
    unknown = {
        r["profile"]
        for r in document.get("unexecuted_hosts", [])
        if r["profile_result"] == "UNKNOWN"
    }
    for name in document["profiles"]:
        profiles[name] = dict(
            profile=name,
            original=Counter(),
            counts=Counter(),
            removed=Counter(),
            partial=0,
            held=0,
        )
    for i, check in enumerate(document["checks"]):
        p = profiles[check["profile"]]
        raw = check["result"]
        p["original"][raw] += 1
        original[raw] += 1
        if i in excluded:
            p["removed"][raw] += 1
            removed[raw] += 1
            continue
        status = remaining.get(i, raw)
        p["counts"][status] += 1
        counts[status] += 1
        p["partial"] += i in partial
        p["held"] += i in held

    def known(values):
        return max(
            (s for s in values if s != "UNKNOWN"),
            default="NOT_APPLICABLE",
            key=RESULT_ORDER.__getitem__,
        )

    for name, p in profiles.items():
        if p["counts"]["UNKNOWN"]:
            unknown.add(name)
        p["include_unknown"] = policy.applies(name)
        p.update(project_result(known(p["counts"]), unknown & {name}, policy))
        p["total"] = sum(p["counts"].values())
    base = known(counts)
    return dict(
        **project_result(base, unknown, policy),
        known=base,
        unknown_profiles=sorted(unknown),
        policy_revision=policy.revision,
        raw=document["result"],
        original=original,
        counts=counts,
        total=sum(counts.values()),
        removed=removed,
        partial=len(partial),
        held=len(held),
        profiles=list(profiles.values()),
    )


def assessment_summary(rows, document=None, policy=None):
    """Count each original check once, using its worst remaining event."""
    remaining = {}
    excluded = set()
    held = set()
    excluded_count = held_count = 0
    for row in rows:
        pos = row["position"]
        if row["state"] == "excluded":
            excluded.add(pos)
            excluded_count += 1
            continue
        if row["state"] == "held":
            held.add(pos)
            held_count += 1
        if remaining.get(pos) != "FAIL":
            remaining[pos] = row["severity"]
    full = excluded - remaining.keys()
    partial = excluded & remaining.keys()
    return dict(
        available=True,
        operational=operational(
            document,
            remaining,
            full,
            partial,
            held,
            policy or UnknownPolicy(revision=0, include=False, overrides={}),
        )
        if document is not None
        else None,
        remaining=remaining,
        remaining_fail=sum(v == "FAIL" for v in remaining.values()),
        remaining_warn=sum(v == "WARN" for v in remaining.values()),
        excluded=excluded_count,
        held=held_count,
        excluded_positions=sorted(full),
        partial_positions=sorted(partial),
        held_positions=sorted(held),
    )


def assessment(inv, token, project, body):
    capture = {}
    with authorized(inv.jobs, token):
        result = preview(
            inv,
            token,
            project,
            body.ident,
            body.artifact,
            Preview(scope_id=body.scope_id, generation=body.generation),
            capture=capture,
        )
        with inv.store.transaction() as db:
            policy = unknown_policy(db, project)
            fixed = frozen(inv.jobs, db, project, time.time()) if body.current else None
            stored = db.execute(
                "SELECT * FROM check_rule_results WHERE project=? AND job=?",
                (project, body.ident),
            ).fetchone()
        if fixed:
            group = decide(
                fixed,
                result.fabric,
                result.inventory,
                capture["profile"],
                capture["document"],
                capture["findings"],
                time.monotonic() + 15,
                simulation=True,
            )
        elif stored:
            if stored["manifest"] != capture["manifest"]:
                stale()
            group = json.loads(stored["result"]).get(body.artifact)
            if group and (
                group["generation"] != body.generation or group["version"] != VERSION
            ):
                stale()
        else:
            group = None
        if body.summary_only and group is None:
            return {"available": False}
        rows, remaining = assessment_rows(capture["findings"], group)
        if body.summary_only:
            return dict(
                assessment_summary(rows, capture["document"], policy),
                fabric=result.fabric,
            )
        references = {}
        if group:
            with inv.store.transaction() as db:
                actor = inv.jobs.access(db, token)
                if allowed(inv.iam, db, actor["user_id"], project):
                    for ref in {
                        k for r in rows for k in r["versions"] + r["held_versions"]
                    }:
                        ident, version = ref.split(":")
                        record = db.execute(
                            "SELECT reason, policy FROM check_rule_versions WHERE project=? AND id=? AND version=?",
                            (project, ident, int(version)),
                        ).fetchone()
                        if record:
                            policy = json.loads(record["policy"])
                            references[ref] = dict(
                                reason=safe_cell(record["reason"]),
                                start=policy["start"],
                                until=policy["until"],
                            )
        return dict(
            references=references,
            current=body.current,
            available=group is not None,
            rows=rows,
            remaining_checks=len(remaining),
            excluded=sum(r["state"] == "excluded" for r in rows),
            held=sum(r["state"] == "held" for r in rows),
        )


def compact(summary, fabric):
    return dict(
        fabric=fabric,
        raw=summary["raw"],
        known=summary["known"],
        unknown_profiles=summary["unknown_profiles"],
        excluded=sum(summary["removed"].values()),
    )


def filter_positions(reader, token, ident, entry, status):
    from .exception_rules import Assessment

    jobs = getattr(reader, "jobs", reader)
    with jobs.store.transaction() as db:
        _, row = reader.access(db, token, ident)
        project = row["project"]
    summary = assessment(
        ProjectInventory(jobs.iam, jobs),
        token,
        project,
        Assessment(
            ident=ident,
            artifact=entry["id"],
            generation=entry["sha256"],
            scope_id=getattr(reader, "scope", project),
            summary_only=True,
        ),
    )
    if not summary["available"]:
        stale()
    if status in ("excluded", "partial", "held"):
        return set(summary[status + "_positions"])
    return {pos for pos, v in summary["remaining"].items() if v == status}


# Only non-sensitive, immutable projections. Authorize the job on every access.
_legacy = OrderedDict()
_legacy_lock = Lock()


def verdicts(inv, token, project, body):
    """Read compact summaries for one visible page. Never return decisions or targets."""
    from .check_exceptions import InspectionResults
    from .jobs import restored_data_available
    from .exception_rules import Assessment

    reader = InspectionResults(inv.jobs, project, body.scope_id, sensitive=True)
    items = {}
    with authorized(inv.jobs, token) as auth:
        with inv.store.read_snapshot() as db:
            actor, failure = inv.store._session(db, token, readonly=True)
            if failure:
                raise failure
            rows = db.execute(
                """SELECT j.* FROM jobs j JOIN check_rule_results r ON r.project=j.project AND r.job=j.id
                   WHERE j.project=? AND j.state='succeeded' AND j.id IN (SELECT value FROM json_each(?))""",
                (project, json.dumps(body.jobs)),
            )
            policy = unknown_policy(db, project)
            visible = []
            for row in rows:
                if not reader.allowed(db, actor, row):
                    continue
                result = json.loads(row["result"])
                if result.get("purge") or not restored_data_available(
                    json.loads(row["payload"])
                ):
                    continue
                manifest = result.get("artifacts_sha256")
                groups = db.execute(
                    """
                    SELECT g.key AS artifact,json_extract(g.value,'$.version') AS version,
                           json_extract(g.value,'$.generation') AS generation,
                           json_extract(g.value,'$.verdict') AS verdict
                    FROM check_rule_results r,json_each(r.result) g
                    WHERE r.project=? AND r.job=? AND r.manifest=?""",
                    (project, row["id"], manifest),
                ).fetchall()
                if groups:
                    visible.append((auth.remember(row), manifest, groups))
        for row, manifest, groups in visible:
            selected = reader.visible.get(row["id"])
            expected = json.loads(row["result"]).get("fabric_succeeded", 1)
            # Old results lack the Fabric on their compact verdict. Restrict
            # reconstruction to the verified, visible child artifacts first.
            if selected is not None and any(
                not g["verdict"] or "unknown_profiles" not in json.loads(g["verdict"])
                for g in groups
            ):
                from .artifact_views import resolve

                projected = resolve(reader, token, row["id"])[2]
                paths = {
                    child["result_path"] for child in projected["fabric_results"]
                    if child["state"] == "succeeded"
                }
                ids = {f["id"] for f in projected["files"] if f["path"] in paths}
                groups = [g for g in groups if g["artifact"] in ids]
                expected = len(paths)
            values = []
            for group in groups:
                artifact = group["artifact"]
                if group["version"] != VERSION:
                    continue
                value = json.loads(group["verdict"]) if group["verdict"] else None
                if value is None or "unknown_profiles" not in value:
                    # Pre-8.2 artifacts have no projection. Only inspect the requested legacy results.
                    cache_key = (
                        str(inv.jobs.root),
                        project,
                        row["id"],
                        manifest,
                        artifact,
                        group["generation"],
                        VERSION,
                    )
                    with _legacy_lock:
                        cached = _legacy.get(cache_key)
                    if cached:
                        values.append(cached)
                        continue
                    old = Assessment(
                        ident=row["id"],
                        artifact=artifact,
                        scope_id=body.scope_id,
                        generation=group["generation"],
                        summary_only=True,
                    )
                    try:
                        summary = assessment(inv, token, project, old)
                    except WebUIError as exc:
                        if exc.status not in (409, 410, 422):
                            raise
                        continue
                    if not summary["available"]:
                        continue
                    value = compact(summary["operational"], summary["fabric"])
                    with _legacy_lock:
                        _legacy[cache_key] = value
                        if len(_legacy) > 512:
                            _legacy.popitem(last=False)
                values.append(value)
            if values and len(values) == expected:
                items[row["id"]] = [
                    dict(
                        fabric=v["fabric"],
                        raw=v["raw"],
                        excluded=v["excluded"],
                        **project_result(v["known"], v["unknown_profiles"], policy),
                    )
                    for v in values
                    if selected is None or v["fabric"] in selected
                ]
    return {"items": items}
