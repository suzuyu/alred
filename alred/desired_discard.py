"""Append-only candidate retirement; never releases claims or changes devices."""

from contextlib import nullcontext

from .desired_state import fail
from .desired_store import label


def receipt(db, fabric, ident):
    if db is None:
        return None
    row = db.execute(
        "SELECT created_at,actor,reason FROM desired_events "
        "WHERE fabric=? AND subject=? AND action='candidate.discard' ORDER BY id LIMIT 1",
        (fabric, ident),
    ).fetchone()
    return dict(created_at=row[0], actor=row[1], reason=row[2]) if row else None


def impact(store, db, allocation, candidate):
    from .desired_allocation import reservation_id

    ident = candidate["id"]
    discarded = receipt(db, store.fabric, ident)
    blockers = []
    adopted = db.execute(
        "SELECT revision FROM desired_revisions WHERE fabric=? AND candidate=?",
        (store.fabric, ident),
    ).fetchall()
    if adopted:
        blockers.append("採用済みです。候補破棄では管理状態を取り消せません。")
    works = []
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_work'"
    ).fetchone():
        for body, digest in db.execute(
            "SELECT body,hash FROM desired_work WHERE fabric=?", (store.fabric,)
        ):
            work = store._decode(body, digest)
            if work["candidate"] == ident:
                works.append(dict(operation=work["operation"], state=work["state"]))
    if works:
        blockers.append(
            "実行計画に引渡し済みです。作業画面で取り下げ・終了状態を確認してください。"
        )
    direct = reservation_id(allocation, candidate)
    early = (
        allocation.get("allocation_submissions", {})
        .get("desired-" + ident, {})
        .get("reservation_id")
    )
    reservations = []
    for row in allocation.get("reservations", []):
        if row["id"] in {direct, early} or row.get("extension_candidate") == ident:
            reservations.append(dict(id=row["id"], state=row["state"]))
    # Legacy extension claims predate explicit candidate bindings.
    if any(c["before"] and c["after"] for c in candidate["changes"]):
        from .desired_extension import intent
        from .desired_state import DesiredError

        try:
            extension = intent(candidate)
        except DesiredError:
            extension = None
        if extension:
            for row in allocation.get("reservations", []):
                if (
                    row.get("desired_extension") == extension
                    and row["fabric_id"] == store.fabric
                ):
                    item = dict(id=row["id"], state=row["state"])
                    if item not in reservations:
                        reservations.append(item)
    if any(r["state"] != "released" for r in reservations):
        blockers.append(
            "有効な割当予約があります。IP・VNI・VLAN 管理の予約一覧で先に解放してください。"
        )
    if any(r and not any(v["id"] == r for v in reservations) for r in (direct, early)):
        blockers.append(
            "関連する割当予約を確認できません。管理者に状態確認を依頼してください。"
        )
    return dict(
        candidate_id=ident,
        candidate_hash=candidate["candidate_hash"],
        discarded=discarded,
        can_discard=not discarded and not blockers,
        blockers=blockers,
        reservations=reservations,
        operations=works,
    )


def preview(store, ident):
    with store.project.locked(readonly=True) as pdb:
        store._context(pdb)
        with store.allocation.read_snapshot() as (db, state):
            candidate = store._candidate(
                db if store._version(db) else None, ident, include_discarded=True
            )
            return impact(store, db, state, candidate)


def discard(store, ident, *, candidate_hash, actor, reason, guard=None):
    actor, reason = label(actor, "実施者", 200), label(reason, "破棄理由")
    with store.project.locked(readonly=True) as pdb:
        store._context(pdb)
        with store.allocation._db(write=True) as (db, state):
            store._migrate(db)
            candidate = store._candidate(db, ident, include_discarded=True)
            if candidate_hash != candidate["candidate_hash"]:
                fail("確認した候補 hash が一致しません。", "DESIRED_STALE")
            result = impact(store, db, state, candidate)
            with guard() if guard else nullcontext():
                if result["discarded"]:
                    return result
                if not result["can_discard"]:
                    fail(" / ".join(result["blockers"]), "DESIRED_CONFLICT")
                store._event(
                    db,
                    actor,
                    "candidate.discard",
                    ident,
                    reason,
                    dict(candidate_hash=candidate_hash),
                )
                return impact(store, db, state, candidate)
