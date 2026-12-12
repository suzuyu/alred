"""Auxiliary ownership transitions inside the existing desired-work writer.

Call only after fixed-artifact and full Config verification in the Operation
adapter. No device access and no independent transaction or approval bypass.
"""

from copy import deepcopy

from .desired_auxiliary import registry, TABLE
from .desired_state import fail
from .desired_store import encoded
from .schema import canonical_sha256


def pin(store, db, report):
    current = registry(store, db)
    if report.get("registry") != current:
        fail("補助経路登録が変更されています。再計画してください。", "DESIRED_STALE")
    rows = report.get("routes")
    if not isinstance(rows, list) or len({r["id"] for r in rows}) != len(rows):
        fail("補助経路の判断対象を一意に確認できません。", "DESIRED_INCOMPLETE")
    for row in rows:
        if row.get("decision") == "DELETE" and (
            row["id"] not in current["routes"]
            or not row.get("managed")
            or not row.get("eligible")
            or row.get("unknown_reasons")
            or row.get("after_consumers")
        ):
            fail("未登録・利用中の補助経路は削除できません。", "DESIRED_CONFLICT")
    return dict(
        report=deepcopy(report), expected_hash=canonical_sha256(current), phase=None
    )


def require_current(store, db, work):
    state = work.get("auxiliary")
    if state and canonical_sha256(registry(store, db)) != state["expected_hash"]:
        fail(
            "固定した補助経路の登録世代が変わりました。状態を確認してください。",
            "DESIRED_STALE",
        )


def verified(store, db, work, phase, *, actor, reason):
    state = work.get("auxiliary")
    if not state:
        return
    if phase not in {"after", "rollback"}:
        fail("補助経路の照合 phase が不正です。", "DESIRED_INCOMPLETE")
    require_current(store, db, work)
    if state["phase"] == phase:
        return
    current = registry(store, db)
    value = deepcopy(current)
    before = state["report"]["registry"]["routes"]
    for row in state["report"]["routes"]:
        rid = row["id"]
        if rid not in before:
            continue  # Unregistered routes never gain ownership implicitly.
        if phase == "rollback":
            value["routes"][rid] = deepcopy(before[rid])
        elif row["decision"] == "DELETE":
            value["routes"].pop(rid, None)
        elif (
            row["decision"] == "KEEP"
            and not row.get("unknown_reasons")
            and row.get("before_consumers")
        ):
            value["routes"][rid]["consumers"] = deepcopy(row["after_consumers"])
    if value["routes"] != current["routes"]:
        value["revision"] += 1
        db.execute(
            f"INSERT INTO {TABLE} VALUES(?,?,?,?)",
            (store.fabric, value["revision"], encoded(value), canonical_sha256(value)),
        )
        store._event(
            db,
            actor,
            "auxiliary." + phase,
            work["operation"],
            reason,
            dict(
                revision=value["revision"],
                candidate=work["candidate"],
                route_ids=sorted(
                    r["id"] for r in state["report"]["routes"] if r["id"] in before
                ),
            ),
        )
    state.update(expected_hash=canonical_sha256(value), phase=phase)
