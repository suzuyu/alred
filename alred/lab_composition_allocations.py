"""Project-scoped proposals. Only a sealed generation and its plan own assignments."""

import ipaddress
import json
import sqlite3
import re
from .lab_composition import require, CONFLICT
from .lab_composition_templates import typed, dereference
from .project import encoded


def networks(state):
    """Keep out of actively managed address spaces, holds and reservations."""
    ranges = set()

    def visit(value):
        if isinstance(value, dict):
            for x in value.values():
                visit(x)
        elif isinstance(value, list):
            for x in value:
                visit(x)
        elif isinstance(value, str) and "/" in value:
            try:
                ranges.add(str(ipaddress.IPv4Network(value, strict=False)))
            except ValueError:
                pass

    visit(state.get("settings", {}))
    visit(state.get("address_spaces", {}))
    visit(state.get("removal_holds", {}))
    visit([r for r in state.get("reservations", []) if r.get("state") != "released"])
    return sorted(ranges)


def ledger(project, project_id):
    from .resource_allocation import ResourceAllocation, AllocationError

    path = project.path(".alred/resource-allocation.sqlite3")
    if not path.exists():
        return []
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            row = db.execute(
                "SELECT payload FROM allocation_state WHERE id=1"
            ).fetchone()
            require(row, "割当台帳が不完全です。")
            return networks(ResourceAllocation._decode_state(row[0], project_id))
        finally:
            db.close()
    except (sqlite3.Error, AllocationError):
        require(False, "既存の割当台帳の照合に失敗しました。", CONFLICT)


def conflict(assignments, excluded):
    reserved = [ipaddress.IPv4Network(s) for s in excluded]
    for name, v in assignments.items():
        require(
            not any(ipaddress.IPv4Network(v).overlaps(n) for n in reserved),
            f"{name} が予約と重複します。割当を再確認してください。",
            CONFLICT,
        )


def claims(project, db, base, lab_id):
    entry = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("lab.claims." + lab_id,)
    ).fetchone()
    if not entry:
        return {}
    row = json.loads(entry[0])
    if row["base"] != base:
        return {}
    plan = project._plan(db, row["id"])
    require(plan["base"] == base, "予約の基準版を確認してください。", CONFLICT)
    return plan.get("lab_assignments", {})


def commit(project, db, plan, assignments):
    lab_id = plan["lab"]["lab_id"]
    prior = claims(project, db, plan["base"], lab_id)
    conflict(assignments, ledger(project, plan["project_id"]))
    for key, value in assignments.items():
        conflict({key: value}, [v for k, v in prior.items() if k != key])
    plan["lab_assignments"] = assignments
    db.execute(
        "INSERT OR REPLACE INTO metadata VALUES(?,?)",
        ("lab.claims." + lab_id, encoded(dict(id=plan["id"], base=plan["base"]))),
    )


def verify(project, db, plan):
    if "lab_assignments" not in plan:
        return
    key = "lab.claims." + plan["lab"]["lab_id"]
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    require(
        row and json.loads(row[0])["id"] == plan["id"],
        "割当候補が更新されました。再確認してください。",
        CONFLICT,
    )
    conflict(plan["lab_assignments"], ledger(project, plan["project_id"]))


def allocate(spec, records, configs, subnet, context):
    used = [subnet]
    prior = context.get("previous_assignments", {})
    requested = spec.get("assignments", {})
    fixed = {}
    pending = []
    for net in [*spec.get("reserved", []), *context.get("excluded", [])]:
        used.append(ipaddress.IPv4Network(net))
    for text in configs.values():
        for ip in re.findall(
            r"(?im)^\s*(?:ip address|router-id)\s+([0-9.]+(?:/[0-9]+)?)\b", text
        ):
            try:
                used.append(ipaddress.IPv4Network(ip, strict=False))
            except ValueError:
                require(False, "既存 Config の IP 範囲を確認できません。")
    for name, record in sorted(records.items()):
        for field, kind in sorted(record["types"].items()):
            key = name + "/" + field
            raw = record["values"][field]
            value = dereference(raw, spec.get("parameters", {}), key)
            if field not in ("router_id", "loopback", "subnet"):
                record["values"][field] = typed(value, kind, key)
                continue
            if (
                key in prior
                and field not in record["explicit"]
                and not isinstance(value, dict)
            ):
                value = prior[key]
            pool = None
            if isinstance(value, dict):
                pool = spec.get("pools", {}).get(value["pool"])
                require(pool, f"{key} のプールが空または未登録です。")
                pool = sorted(
                    {typed(v, kind, key) for v in pool},
                    key=lambda v: int(ipaddress.IPv4Network(v).network_address),
                )
                value = prior.get(key, requested.get(key))
                require(
                    value is None or value in pool,
                    f"{key} の固定値がプールにありません。",
                    CONFLICT,
                )
            if value is None:
                pending.append((key, record, field, pool))
            else:
                fixed[key] = typed(value, kind, key)
                record["values"][field] = value

    def free(v):
        net = ipaddress.IPv4Network(v)
        return not any(net.overlaps(n) for n in used)

    for key, v in fixed.items():
        require(free(v), f"{key} の割当が予約・既存設定と重複します。", CONFLICT)
        used.append(ipaddress.IPv4Network(v))
    for key, record, field, pool in pending:
        value = next((v for v in pool if free(v)), None)
        require(value, f"{key} のプールが枯渇しました。", CONFLICT)
        used.append(ipaddress.IPv4Network(value))
        fixed[key] = value
        record["values"][field] = value
    return fixed


def changes(before, after):
    return {
        k: dict(before=before.get(k), after=after.get(k))
        for k in sorted(before.keys() | after.keys())
        if before.get(k) != after.get(k)
    }


def protected_assignments(project, db):
    """Read the same published, pending and base-matched Lab claims for IPAM and allocation."""
    current, pending = db.execute(
        "SELECT current,pending FROM state WHERE id=1"
    ).fetchone()
    plans = {current, pending} - {None}
    for row in db.execute("SELECT value FROM metadata WHERE key LIKE 'lab.claims.%'"):
        claim = json.loads(row[0])
        if claim["base"] == current:
            plans.add(claim["id"])
    for ident in plans:
        yield project._plan(db, ident).get("lab_assignments", {})


def protect(project, db, settings):
    """Called inside an existing Project writer lock before expanding a managed pool."""
    if project.meta(db).get("backend") != "containerlab":
        return
    from .resource_allocation import fail
    from .project import ProjectError

    ranges = networks({"settings": settings})
    try:
        for assignments in protected_assignments(project, db):
            conflict(assignments, ranges)
    except ProjectError:
        fail(
            "Lab の固定割当または生成候補と重複しています。", "ALLOCATION_CONFLICT"
        )
