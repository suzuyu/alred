"""Internal durable bridge for the Operation adapter, never an approval API.

The caller holds the Operation lock and validates its fixed artifacts and
authorization. No transport or user-supplied approval flags are accepted here.
"""

from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import re

from .desired_state import fail, uuid7, validate
from .desired_allocation import reservation_id
from .desired_store import encoded, label
from .schema import canonical_sha256


def artifact_hashes(value):
    required = {
        "execution_plan",
        "rollback_plan",
        "before_snapshot",
        "inventory",
        "capability",
    }
    if (
        not isinstance(value, dict)
        or not required <= value.keys()
        or any(
            not isinstance(k, str)
            or not isinstance(v, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", v)
            for k, v in value.items()
        )
    ):
        fail("固定計画・Before・台帳・Capability の hash が必要です。")
    return deepcopy(value)


class DesiredWork:
    def __init__(self, store):
        self.store = store

    def _read(self, db, operation):
        if (
            db is None
            or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_work'"
            ).fetchone()
        ):
            return None
        row = db.execute(
            "SELECT body,hash FROM desired_work WHERE fabric=? AND operation=?",
            (self.store.fabric, operation),
        ).fetchone()
        if row is None:
            return None
        work = self.store._decode(*row)
        if (
            work.get("operation") != operation
            or work.get("fabric") != self.store.fabric
        ):
            fail("作業 journal の範囲が一致しません。", "DESIRED_STORAGE")
        return work

    def get(self, operation):
        with self.store.project.locked(readonly=True) as project_db:
            self.store._context(project_db)
            with self.store._read() as db:
                return self._read(db, operation)

    def require_publishable(self, db, *, operation=None):
        """The shared writer fences adoption as well as competing Operations."""
        for body, digest in db.execute(
            "SELECT body,hash FROM desired_work WHERE fabric=?", (self.store.fabric,)
        ):
            work = self.store._decode(body, digest)
            if work["operation"] != operation and work["state"] in {
                "published",
                "sending",
                "applied",
                "unknown",
                "rollback_running",
                "rollback_unknown",
                "verification_failed",
                "rollback_verification_failed",
            }:
                fail(
                    "同じ Fabric に構成照合が未完了の作業があります。状態を確認してください。",
                    "DESIRED_CONFLICT",
                )

    def _write(self, db, work, actor, reason):
        work["token"] = uuid7()
        work["updated_at"] = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO desired_work VALUES(?,?,?,?) ON CONFLICT(fabric,operation) "
            "DO UPDATE SET body=excluded.body,hash=excluded.hash",
            (
                self.store.fabric,
                work["operation"],
                encoded(work),
                canonical_sha256(work),
            ),
        )
        self.store._event(
            db, actor, "work." + work["state"], work["operation"], reason, work
        )
        return work

    def prepare(self, candidate_id, operation, hashes, *, actor, reason, guard=None, auxiliary=None):
        operation = label(operation, "Operation 参照", 512)
        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        hashes = artifact_hashes(hashes)
        store = self.store
        with store.project.locked(readonly=True) as project_db:
            context = store._context(project_db)
            with store.allocation._db(write=True) as (db, _):
                store._migrate(db)
                candidate = store._candidate(db, candidate_id)
                previous = self._read(db, operation)
                if previous:
                    if (
                        previous["candidate"] != candidate_id
                        or previous["artifacts"] != hashes
                    ):
                        fail(
                            "作業は別の候補・成果物に固定済みです。", "DESIRED_CONFLICT"
                        )
                    return previous
                is_leak = any(c["kind"] == "route_leaks" for c in candidate["changes"])
                if not candidate["changed"] or (is_leak and (auxiliary is None or "desired_review" not in hashes)):
                    fail("変更候補と固定した Config・補助経路の生成確認が必要です。", "DESIRED_UNSUPPORTED")
                self._fresh(db, context, candidate)
                work = dict(
                    operation=operation,
                    fabric=store.fabric,
                    candidate=candidate_id,
                    candidate_hash=candidate["candidate_hash"],
                    artifacts=hashes,
                    state="prepared",
                    revision=None,
                    actor=actor,
                )
                if is_leak:
                    from .desired_auxiliary_work import pin
                    work["auxiliary"] = pin(store, db, auxiliary)
                with guard() if guard else nullcontext():
                    return self._write(db, work, actor, reason)

    def _fresh(self, db, context, candidate):
        self.store._candidate(db, candidate["id"])
        if (
            context["inventory"] != candidate["inventory"]
            or context["devices"] != candidate["devices"]
            or self.store._current(db, context)["metadata"]["revision"]
            != candidate["document"]["metadata"]["revision"]
        ):
            fail(
                "台帳・希望 revision が変更されました。再計画してください。",
                "DESIRED_STALE",
            )

    def _expect(self, db, operation, token, states):
        work = self._read(db, operation)
        if work is None or work["token"] != token or work["state"] not in states:
            fail(
                "作業状態・世代が変更されました。状態を再取得してください。",
                "DESIRED_STALE",
            )
        return work

    def publish(self, operation, token, *, actor, reason, verify, guard=None):
        """Only a trusted adapter may provide verify; no Web/YAML boolean gate.

        verify runs before the writer and must check the Operation lock, exact
        artifacts, fresh Before, approval and runtime reservation. guard is the
        short authorization recheck. It must not wait on a network or lock.
        """
        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        if not callable(verify):
            fail("Operation の作業前検証が必要です。", "DESIRED_INCOMPLETE")
        observed = self.get(operation)
        if observed is None or observed["token"] != token:
            fail("作業世代が一致しません。", "DESIRED_STALE")
        verify(deepcopy(observed))
        store = self.store
        # Read saved Config before entering the allocation writer. Binding below
        # checks the same candidate and reservation again in the transaction.
        candidate = store.candidate(observed["candidate"])
        occupancy = None
        if len(candidate["changes"]) == 1:
            change = candidate["changes"][0]
            if change["kind"] == "l3vnis" and change["before"] is None and change["after"]:
                from .desired_state import effective
                new = change["after"]
                if any(effective(new, host).get("mode") == "traditional_vlan_svi" for host in new["targets"]["devices"]):
                    from .allocation_observation import observe
                    occupancy = observe(store.project.root)
            if change["kind"] == "l3vnis" and change["before"] and change["after"]:
                from .desired_state import effective
                old, new = change["before"], change["after"]
                added = new["targets"]["devices"].keys() - old["targets"]["devices"].keys()
                if any(effective(new, host).get("vlan") is not None for host in added):
                    from .allocation_observation import observe
                    from .vlan_placement import owned_observation
                    owned_observation(store.project.root, store.fabric, old, kind="l3vnis", vacant_hosts=added)
                    occupancy = observe(store.project.root)
        with store.project.locked(readonly=True) as project_db:
            context = store._context(project_db)
            with store.allocation._db(write=True) as (db, allocation):
                work = self._expect(db, operation, token, {"prepared"})
                candidate = store._candidate(db, work["candidate"])
                self._fresh(db, context, candidate)
                from .desired_auxiliary_work import require_current
                require_current(store, db, work)
                self.require_publishable(db, operation=operation)
                store._other_owners(db, candidate["changes"])
                from .desired_allocation import require_coverage

                require_coverage(store, allocation, candidate)
                wanted = deepcopy(candidate["document"])
                wanted["metadata"]["revision"] += 1
                validate(wanted, export=True)
                with guard() if guard else nullcontext():
                    if reservation_id(allocation, candidate):
                        from .desired_allocation import validate_reservation

                        row = validate_reservation(
                            store, allocation, candidate, candidate["actor"]
                        )
                        if row.get("traditional_l3"):
                            from .allocation_vlan import validate_reserved_scope
                            validate_reserved_scope(allocation, row, occupancy)
                        from .vlan_desired_submission import publish_intents

                        publish_intents(allocation, candidate, row)
                        row.update(
                            state="bound",
                            operation_ref=operation,
                            desired_origin=dict(candidate=candidate["id"], candidate_hash=candidate["candidate_hash"],
                                                revision=wanted["metadata"]["revision"]),
                            plan_hash=work["artifacts"]["execution_plan"].removeprefix(
                                "sha256:"
                            ),
                        )
                        store.allocation._commit(
                            db, allocation, actor, "reservation.bind", reason, row["id"]
                        )
                    db.execute(
                        "INSERT INTO desired_revisions VALUES(?,?,?,?,?)",
                        (
                            store.fabric,
                            wanted["metadata"]["revision"],
                            encoded(wanted),
                            canonical_sha256(wanted),
                            candidate["id"],
                        ),
                    )
                    work.update(
                        state="published", revision=wanted["metadata"]["revision"]
                    )
                    return self._write(db, work, actor, reason)

    def advance(self, operation, token, state, *, actor, reason, evidence, guard=None):
        """Record executor boundaries. Unknown/failed sends are never retried here."""
        transitions = {
            "sending": {"published"},
            "applied": {"sending"},
            "unknown": {"sending"},
            "rollback_running": {
                "applied",
                "verified",
                "unknown",
                "verification_failed",
            },
            "rolled_back": {"rollback_running"},
            "rollback_unknown": {"rollback_running"},
            "verification_failed": {"applied", "verified", "verification_failed"},
            "rollback_verification_failed": {
                "rolled_back",
                "rollback_verified",
                "rollback_verification_failed",
            },
        }
        if state not in transitions:
            fail("未対応の作業状態です。")
        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        if not isinstance(evidence, dict) or not evidence:
            fail("工程と送信結果の根拠が必要です。")
        store = self.store
        with store.project.locked(readonly=True) as project_db:
            context = store._context(project_db)
            with store.allocation._db(write=True) as (db, allocation):
                work = self._expect(db, operation, token, transitions[state])
                if state in {"sending", "rollback_running"}:
                    from .desired_auxiliary_work import require_current
                    require_current(store, db, work)
                candidate = store._candidate(db, work["candidate"])
                if state in {"sending", "rollback_running"} and (
                    store._current(db, context)["metadata"]["revision"]
                    != work["revision"]
                    or context["inventory"] != candidate["inventory"]
                    or context["devices"] != candidate["devices"]
                ):
                    fail("送信前に管理状態・台帳が更新されました。", "DESIRED_STALE")
                with guard() if guard else nullcontext():
                    if reservation_id(allocation, candidate) and state in {
                        "sending",
                        "applied",
                        "unknown",
                    }:
                        row = store.allocation._row(
                            allocation, reservation_id(allocation, candidate)
                        )
                        expected = "bound" if state == "sending" else "inflight"
                        if (
                            row["state"] != expected
                            or row.get("operation_ref") != operation
                            or row.get("plan_hash")
                            != work["artifacts"]["execution_plan"].removeprefix(
                                "sha256:"
                            )
                        ):
                            fail(
                                "割当予約と作業の対応が変更されています。",
                                "DESIRED_CONFLICT",
                            )
                        row["state"] = {
                            "sending": "inflight",
                            "applied": "used",
                            "unknown": "unknown",
                        }[state]
                        store.allocation._commit(
                            db,
                            allocation,
                            actor,
                            "reservation." + row["state"],
                            reason,
                            row["id"],
                        )
                    work.update(state=state, evidence=deepcopy(evidence))
                    return self._write(db, work, actor, reason)

    def verify_configuration(
        self, operation, token, *, actor, reason, verify, guard=None, recovery=False
    ):
        """Update the applied baseline only from adapter-validated Config evidence.

        This does not approve health exceptions, persist running Config, release
        reservations, or complete an Operation. Those remain independent gates.
        """
        from .desired_state import effective

        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        if not callable(verify):
            fail("固定成果物の構成照合が必要です。", "DESIRED_INCOMPLETE")
        work = self.get(operation)
        allowed = {
            "applied",
            "rolled_back",
            "verified",
            "rollback_verified",
            "verification_failed",
            "rollback_verification_failed",
        }
        if recovery:
            allowed |= {"sending", "unknown", "rollback_running", "rollback_unknown"}
        if work is None or work["token"] != token or work["state"] not in allowed:
            fail("構成照合できる作業状態ではありません。", "DESIRED_STALE")
        evidence = verify(deepcopy(work))
        phase = (
            "rollback"
            if work["state"]
            in {
                "rolled_back",
                "rollback_verified",
                "rollback_verification_failed",
                "rollback_running",
                "rollback_unknown",
            }
            else "after"
        )
        if (
            not isinstance(evidence, dict)
            or evidence.get("result") != "PASS"
            or evidence.get("phase") != phase
            or not evidence.get("sources")
        ):
            fail("固定した全対象機器の構成照合成功が必要です。", "DESIRED_INCOMPLETE")
        store = self.store
        with store.project.locked(readonly=True) as project_db:
            context = store._context(project_db)
            with store.allocation._db(write=True) as (db, allocation):
                work = self._expect(db, operation, token, allowed)
                if (
                    store._current(db, context)["metadata"]["revision"]
                    != work["revision"]
                ):
                    fail(
                        "採用後に希望状態が変更されています。再照合してください。",
                        "DESIRED_STALE",
                    )
                candidate = store._candidate(db, work["candidate"])
                if (
                    context["inventory"] != candidate["inventory"]
                    or context["devices"] != candidate["devices"]
                ):
                    fail("固定台帳・機器 ID が変更されています。", "DESIRED_STALE")
                changes = []
                for change in candidate["changes"]:
                    old, new = change["before"], change["after"]
                    for host in set(
                        (old or {}).get("targets", {}).get("devices", {})
                    ) | set((new or {}).get("targets", {}).get("devices", {})):
                        before = (
                            effective(old, host)
                            if old and host in old["targets"]["devices"]
                            else None
                        )
                        after = (
                            effective(new, host)
                            if new and host in new["targets"]["devices"]
                            else None
                        )
                        if before != after:
                            changes.append(
                                (
                                    (new or old)["id"],
                                    host,
                                    before if phase == "rollback" else after,
                                )
                            )
                auxiliary_hosts = {
                    r["hostname"] for r in work.get("auxiliary", {}).get("report", {}).get("routes", [])
                    if r["decision"] == "DELETE"
                }
                scope_hosts = {
                    h for c in candidate["changes"] for r in (c["before"], c["after"])
                    if r for h in r["targets"]["devices"]
                }
                if set(evidence["sources"]) != scope_hosts | auxiliary_hosts:
                    fail("構成照合の対象機器が一致しません。", "DESIRED_INCOMPLETE")
                for source in evidence["sources"].values():
                    if (
                        not isinstance(source, dict)
                        or not isinstance(source.get("sha256"), str)
                        or not re.fullmatch(r"sha256:[0-9a-f]{64}", source["sha256"])
                        or not source.get("attempt")
                    ):
                        fail(
                            "構成照合の attempt・Config hash が必要です。",
                            "DESIRED_INCOMPLETE",
                        )
                with guard() if guard else nullcontext():
                    from .desired_auxiliary_work import verified
                    verified(store, db, work, phase, actor=actor, reason=reason)
                    if recovery:
                        work["recovery"] = dict(
                            previous_state=work["state"],
                            actor=actor,
                            reason=reason,
                            evidence=deepcopy(evidence),
                        )
                        if reservation_id(allocation, candidate):
                            row = store.allocation._row(
                                allocation, reservation_id(allocation, candidate)
                            )
                            if (
                                row.get("operation_ref") != operation
                                or row.get("plan_hash")
                                != work["artifacts"]["execution_plan"].removeprefix(
                                    "sha256:"
                                )
                                or row["state"] not in {"inflight", "unknown", "used"}
                            ):
                                fail(
                                    "回復対象の予約と作業が一致しません。",
                                    "DESIRED_CONFLICT",
                                )
                            row["state"] = "used"
                            store.allocation._commit(
                                db,
                                allocation,
                                actor,
                                "reservation.reconcile",
                                reason,
                                row["id"],
                            )
                    for resource, host, config in changes:
                        db.execute(
                            "DELETE FROM desired_applied WHERE fabric=? AND resource=? AND device=?",
                            (store.fabric, resource, host),
                        )
                        if config is not None:
                            baseline = dict(
                                config=config,
                                source=evidence["sources"][host],
                                origin=phase,
                                operation=operation,
                                health="UNKNOWN",
                                saved="UNKNOWN",
                            )
                            db.execute(
                                "INSERT INTO desired_applied VALUES(?,?,?,?,?,?)",
                                (
                                    store.fabric,
                                    resource,
                                    host,
                                    work["revision"],
                                    encoded(baseline),
                                    canonical_sha256(baseline),
                                ),
                            )
                    work.update(
                        state="rollback_verified"
                        if phase == "rollback"
                        else "verified",
                        configuration=evidence,
                    )
                    return self._write(db, work, actor, reason)
