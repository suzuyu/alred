"""Explicit whole-reservation release after verified desired-state removal."""

from datetime import datetime, timezone
from contextlib import contextmanager, nullcontext
import ipaddress

from .schema import canonical_sha256

from . import allocation_vlan
from .desired_allocation import reservation_id
from .desired_store import DesiredStore, label
from .desired_work import DesiredWork
from .resource_allocation import AllocationError, _observation, fail
from .removal_coverage import review_sources


def _creation(journal, db, state, row):
    """Bind a desired-origin release to the incarnation that consumed the reservation."""
    origin = journal._read(db, row.get("operation_ref"))
    if origin is None:
        if row.get("desired_origin"):
            fail("予約を使用した希望状態の元作業がありません。", "ALLOCATION_COVERAGE")
        # Previously published desired candidates also distinguish a lost work
        # journal from a native CLI allocation that never had such a journal.
        for body, digest in db.execute(
            "SELECT c.body,c.hash FROM desired_revisions r JOIN desired_candidates c "
            "ON r.fabric=c.fabric AND r.candidate=c.id WHERE r.fabric=?", (journal.store.fabric,)
        ):
            if reservation_id(state, journal.store._decode(body, digest)) == row["id"]:
                fail("公開済みの割当候補に対応する元作業がありません。", "ALLOCATION_COVERAGE")
        return None
    candidate = journal.store._candidate(db, origin["candidate"])
    if "desired_origin" in row and row["desired_origin"] != dict(
        candidate=origin["candidate"], candidate_hash=origin["candidate_hash"], revision=origin["revision"]
    ):
        fail("予約と元作業の採用 revision が一致しません。", "ALLOCATION_CONFLICT")
    if (reservation_id(state, candidate) != row["id"]
            or origin["candidate_hash"] != candidate["candidate_hash"]
            or row["plan_hash"] != origin["artifacts"]["execution_plan"].removeprefix("sha256:")
            or type(origin["revision"]) is not int):
        fail("割当を使用した元作業と計画・候補を確認できません。", "ALLOCATION_CONFLICT")
    return origin["revision"], {
        (change["kind"], resource["id"]): resource["targets"]["devices"]
        for change in candidate["changes"]
        if (resource := change["after"]) and change["kind"] in {"l2vnis", "l3vnis"}
    }


@contextmanager
def locked_observation(store, observed, *, exclusive=False, older_generations=()):
    """Keep the inventory and latest Config identities stable through commit."""
    from .project_collections import ProjectCollections

    collections = ProjectCollections(store.project.root)
    with (
        store.project.locked(readonly=not exclusive) as project_db,
        collections.catalog.lock.guard(),
        collections.catalog.db() as index,
    ):
        context = store._context(project_db)
        sources = observed["sources"]
        if (context["inventory"] != observed["inventory_revision"]
                or context["inventory"] != collections.state["current"]
                or set(collections.rows) != {s["hostname"] for s in sources}
                or len(collections.rows) != len(sources)):
            fail("観測中に機器台帳が変更されました。", "ALLOCATION_STALE")
        for source in sources:
            latest = collections.catalog._latest(
                index, collections.device(source["hostname"]), "config", False, None,
                verify_content=False,
            )
            if (not latest or latest["status"] != "success" or latest["id"] != source["record_id"]
                    or latest["hostname"] != source["hostname"]
                    or latest["device_id"] != collections.device(source["hostname"])
                    or latest["object"]["sha256"] != source["sha256"]
                    or latest["collected_at"] != source["collected_at"]):
                fail("保存済み Config が更新されました。再確認してください。", "ALLOCATION_STALE")
        from .project_port_history import server_trunk_ancestors
        older = set(older_generations) - {context["inventory"]}
        ancestry = server_trunk_ancestors(
            store.project, collections.state["plan"], older,
            load_plan=lambda ident: store.project._plan(project_db, ident),
        ) if older else set()
        yield dict(context, project_devices={h: collections.device(h) for h in collections.rows},
                   host_fabrics={h: sorted(r.get("fabric_ids", [])) for h, r in collections.rows.items()},
                   port_only_ancestors=ancestry)


def release_removed(
    allocation, ident, revision, *, actor, reason, is_admin=False, guard=None
):
    return _removed(allocation, ident, revision, actor=actor, reason=label(reason, "解放理由"),
                    is_admin=is_admin, guard=guard, reviewing=False, windows=())


def review_removed(allocation, ident, revision, *, actor, is_admin=False, windows=()):
    """Read the same removal evidence as release, including its unverified coverage."""
    return _removed(allocation, ident, revision, actor=actor, reason=None, is_admin=is_admin,
                    guard=None, reviewing=True, windows=windows or ())


def transfer_removed(allocation, ident, revision, *, actor, reason, is_admin, windows, guard, request_id, authority, confirmation_hash):
    """Transfer a verified used reservation to system protection in one ledger commit."""
    if not is_admin or not guard:
        fail("保護付き返却には管理権限と停止記録の再確認が必要です。", "ALLOCATION_FORBIDDEN")
    return _removed(allocation, ident, revision, actor=actor, reason=label(reason, "返却理由"),
                    is_admin=True, guard=guard, reviewing=False, windows=windows,
                    request_id=label(request_id, "要求 ID", 128), authority=label(authority, "停止台帳 ID", 128), confirmation_hash=confirmation_hash)


def _removed(allocation, ident, revision, *, actor, reason, is_admin, guard, reviewing, windows, request_id=None, authority=None, confirmation_hash=None):
    from .allocation_observation import observe

    actor = label(actor, "実施者", 200)
    with allocation.read_snapshot() as (_, snapshot):
        selected = allocation._row(snapshot, ident)
        if request_id and (prior := snapshot.get("removal_holds", {}).get(ident)):
            if (prior["actor"], prior["request_id"], prior["reason"], prior["revision"], prior["authority"], prior["confirmation_hash"]) != (
                    actor, request_id, reason, revision + 1, authority, confirmation_hash):
                fail("別の要求で保護付き返却が確定しています。", "ALLOCATION_STALE")
            with guard():
                return dict(revision=snapshot["revision"], reservation=selected)
    store = DesiredStore(allocation.project, selected["fabric_id"])
    observed = observe(store.project.root)
    obs = _observation(observed)
    lock_options = dict(exclusive=bool(request_id), older_generations={w["generation"] for w in windows}) if windows or request_id else {}
    with locked_observation(store, observed, **lock_options) as context:
        with allocation.read_snapshot() if reviewing else allocation._db(write=True) as (db, state):
            allocation._expect(state, revision)
            row = allocation._row(state, ident)
            if row["state"] != "used" or (row["actor"] != actor and not is_admin):
                fail(
                    "撤去確認後の解放は使用中予約の本人または管理者が実施してください。",
                    "ALLOCATION_STATE",
                )
            if reviewing:
                if not store._version(db) or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_work'"
                ).fetchone():
                    fail("撤去を検証した作業記録がありません。", "ALLOCATION_STATE")
            else:
                store._migrate(db)
            journal = DesiredWork(store)
            journal.require_publishable(db)
            origin = _creation(journal, db, state, row)
            vnis = require_vacant(store, row, obs, context["project_devices"])
            for body, digest in db.execute(
                "SELECT r.body,r.hash FROM desired_revisions r JOIN "
                "(SELECT fabric,max(revision) AS revision FROM desired_revisions GROUP BY fabric) latest "
                "ON r.fabric=latest.fabric AND r.revision=latest.revision"
            ):
                current = store._decode(body, digest)
                if any(
                    r["vni"] in vnis
                    for kind in ("l2vnis", "l3vnis")
                    for r in current["spec"][kind]
                ):
                    fail(
                        "希望状態に予約した資源が残っています。", "ALLOCATION_CONFLICT"
                    )
            proved = set()
            evidence = []
            unverified, held = set(), set()
            current_hosts = {device: host for host, device in context["project_devices"].items()}
            stopped = {}
            for body, digest in db.execute(
                "SELECT body,hash FROM desired_work WHERE fabric=?", (store.fabric,)
            ):
                work = store._decode(body, digest)
                if work["state"] != "verified" or (origin and work["revision"] <= origin[0]):
                    continue
                candidate = store._candidate(db, work["candidate"])
                if work["candidate_hash"] != candidate["candidate_hash"]:
                    fail("撤去作業と固定した候補が一致しません。", "ALLOCATION_CONFLICT")
                for change in candidate["changes"]:
                    old = change["before"]
                    if (
                        old
                        and change["after"] is None
                        and old.get("vni") in vnis
                        and set(row["request"]["targets"])
                        <= set(old["targets"]["devices"])
                    ):
                        if origin:
                            original_devices = origin[1].get((change["kind"], old["id"]), {})
                            if any(host not in original_devices or
                                   original_devices[host]["device_id"] != old["targets"]["devices"][host]["device_id"]
                                   for host in row["request"]["targets"]):
                                continue
                        removed_devices = {p["device_id"] for p in old["targets"]["devices"].values()}
                        if (len(removed_devices) != len(old["targets"]["devices"])
                                or not removed_devices <= current_hosts.keys()):
                            fail("撤去対象の機器 ID を現在の公開台帳で確認できません。", "ALLOCATION_COVERAGE")
                        stamp = work["configuration"].get("collected_at")
                        coverage = review_sources(
                            observed, context["project_devices"], {current_hosts[d] for d in removed_devices},
                            verified_at=stamp, windows=windows, port_only_ancestors=context["port_only_ancestors"],
                            started_at=row.get("created_at") if windows and origin else None,
                        )
                        unverified.update(coverage["unverified"])
                        stopped.update({s["host"]: s for s in coverage["require_hold"]})
                        held.update(h["host"] for h in coverage["require_hold"])
                        if not reviewing and coverage["unverified"]:
                            fail(
                                f"撤去確認以降の Config が必要です（Project の未確認 {len(coverage['unverified'])} 台）。",
                                "ALLOCATION_COVERAGE",
                            )
                        proved.add(old["vni"])
                        evidence.append(
                            dict(
                                operation=work["operation"],
                                token=work["token"],
                                configuration=work["configuration"],
                                resource=old["id"],
                            )
                        )
            if proved != vnis or not vnis:
                fail(
                    "予約一式の撤去を検証した希望状態作業が必要です。",
                    "ALLOCATION_STATE",
                )
            # Keep the selected policy for audit/continuity, but a verified
            # final removal releases its protected number. Equal numbers in
            # other resources remain independently claimed.
            removed_ids = {item["resource"] for item in evidence}
            for intent in state.get("vlan_intents", {}).values():
                if intent["fabric"] != store.fabric or intent["vni"] not in proved:
                    continue
                if intent["resource"] in removed_ids:
                    # read_snapshot decodes a private ledger for the return preview.
                    intent.update(claims=[], assignments={}, released_after_removal=True)
                elif intent["claims"] or intent["assignments"]:
                    fail("同じ VNI に別の資源の VLAN 割当が残っています。", "ALLOCATION_CONFLICT")
            confirmation = canonical_sha256(dict(reservation=ident, revision=revision, source_hash=obs["source_hash"],
                                                  evidence=sorted(evidence, key=lambda e: (e["operation"], e["resource"])),
                                                  windows=sorted((w for w in windows if w["device_id"] in
                                                      {s["device_id"] for s in stopped.values()}), key=lambda w: w["id"]),
                                                  pending=sorted(held), unverified=sorted(unverified)))
            if reviewing:
                can_transfer = bool(origin and held and not unverified)
                blocker = None
                if can_transfer:
                    from .removal_holds import ensure_no_conflicts, protection_scope
                    scope = protection_scope(state, row, context, stopped.values())
                    row["state"] = "released"
                    try:
                        ensure_no_conflicts(db, state, proposed=(scope,))
                    except AllocationError as exc:
                        if exc.code != "ALLOCATION_CONFLICT":
                            raise
                        blocker = str(exc)
                        can_transfer = False
                return dict(revision=revision, reservation=ident, inventory=context["inventory"],
                            confirmation_hash=confirmation, can_transfer=can_transfer, transfer_blocker=blocker,
                            source_hash=obs["source_hash"], operations=sorted({e["operation"] for e in evidence}),
                            fresh=sorted(context["project_devices"].keys() - held - unverified),
                            require_hold=sorted(held - unverified), unverified=sorted(unverified))
            row.update(
                state="released",
                released_at=datetime.now(timezone.utc).isoformat(),
                removal_evidence=evidence,
                removal_source_hash=obs["source_hash"],
            )
            if request_id:
                if not origin or not held:
                    fail("停止機器と割当の元作業を確認できません。通常の返却条件を確認してください。", "ALLOCATION_COVERAGE")
                if confirmation_hash != confirmation:
                    fail("返却根拠が変わりました。返却範囲を再確認してください。", "ALLOCATION_STALE")
                from .removal_holds import install
                install(state, row, evidence, context, stopped.values(), actor, reason, request_id, authority, windows, confirmation)
            with guard() if guard else nullcontext():
                allocation._commit(
                    db, state, actor, "reservation.release_protected" if request_id else "reservation.release_removed", reason, ident
                )
                if request_id:
                    db.commit()
            return dict(revision=state["revision"], reservation=row)


def require_vacant(store, row, obs, project_devices):
    """Check the complete reservation against project Config observations."""
    from .removal_holds import reserved_vnis
    vnis = reserved_vnis(row)
    if vnis & obs["used_vnis"]:
        fail(
            "予約した VNI が保存済み Config に残っています。",
            "ALLOCATION_CONFLICT",
        )
    scope = row.get("vlan_scope", {"type": "fabric"})
    occupied = False
    if not row.get("vlan_policy"):
        occupied = bool(allocation_vlan.reserved_numbers(row) & allocation_vlan.used_vlans(obs, store.fabric, scope))
    claims = list(row.get("vlan_resolved_claims", row.get("vlan_claims", [])))
    if row.get("transit_vlan"):
        claims.append(dict(vlan=row["transit_vlan"], members=row["transit_devices"].values()))
    if claims:
        # A pinned member may have moved to another Fabric or changed hostname.
        # Resolve the current public identity and use every observed placement.
        by_id = {device_id: host for host, device_id in project_devices.items()}
        by_host = {}
        for hosts in obs["host_vlans"].values():
            for host, numbers in hosts.items():
                by_host.setdefault(host, set()).update(numbers)
        for claim in claims:
            for device_id in claim["members"]:
                host = by_id.get(device_id)
                if host not in by_host:
                    fail("保護範囲の機器 ID と Config 観測を照合できません。", "ALLOCATION_COVERAGE")
                if claim["vlan"] in by_host[host]:
                    occupied = True
    if occupied:
        fail(
            "予約した VLAN が保存済み Config に残っています。",
            "ALLOCATION_CONFLICT",
        )
    for segment in row["segments"]:
        for af in (4, 6):
            if segment.get(f"ipv{af}"):
                subnet = ipaddress.ip_network(segment[f"ipv{af}"]["subnet"])
                # Conservative across address spaces: a partial release
                # must not free a prefix still used in another scope.
                if any(
                    subnet.version == net.version and subnet.overlaps(net)
                    for vrfs in obs["used_subnets"].values()
                    for nets in vrfs.values()
                    for net in nets
                ):
                    fail(
                        "予約したアドレスが保存済み Config に残っています。",
                        "ALLOCATION_CONFLICT",
                    )
    return vnis
