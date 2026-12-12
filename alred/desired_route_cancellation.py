"""Explicitly compensate verified, closed route-leak creations in the desired journal."""

from contextlib import contextmanager, nullcontext
from pathlib import Path

from .allocation_observation import observe
from .config_body import project_config
from .desired_allocation import reservation_id
from .desired_auxiliary import registry
from .desired_auxiliary_work import require_current
from .desired_compensation import _execution_approvals
from .desired_release import locked_observation
from .desired_result import _document, _timestamp, pinned_configuration_contract, verify
from .desired_state import fail, validate
from .desired_store import encoded, label
from .desired_unsaved import _bodies, _normalized
from .desired_work import DesiredWork
from .operation import OperationLock, load_operation_metadata, open_operation_workspace
from .project_collections import ProjectCollections
from .rollback_review import validate_closure
from .route_leak_transition import _projection, _tree
from .schema import canonical_sha256


def _created(candidate):
    changes = candidate["changes"]
    if not changes or any(
        c["kind"] != "route_leaks" or c["before"] is not None or not c["after"]
        for c in changes
    ):
        fail(
            "ルートリークの新規追加だけを含む候補を指定してください。",
            "DESIRED_CONFLICT",
        )
    return [c["after"]["id"] for c in changes]


def _origin(store, db, candidate):
    journal = DesiredWork(store)
    if (
        not db
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_work'"
        ).fetchone()
    ):
        return None
    rows = db.execute(
        "SELECT operation FROM desired_work WHERE fabric=? AND json_extract(body,'$.candidate')=?",
        (store.fabric, candidate["id"]),
    )
    works = [
        work
        for (path,) in rows
        if (work := journal._read(db, path))["candidate"] == candidate["id"]
        and work.get("revision") is not None
    ]
    if not works:
        return None
    if len(works) != 1 or works[0]["candidate_hash"] != candidate["candidate_hash"]:
        fail("候補を採用した元作業を一意に確認できません。", "DESIRED_CONFLICT")
    return works[0]


def cancellable_revision(store, candidate):
    if not candidate["changes"] or any(
        c["kind"] != "route_leaks" or c["before"] is not None
        for c in candidate["changes"]
    ):
        return None
    with store._read() as db:
        work = _origin(store, db, candidate)
        if work and work["state"] == "rollback_verified":
            current = store._read_current(
                db, candidate["document"]["metadata"]["project"], store.fabric
            )
            if current["metadata"]["revision"] == work["revision"]:
                return work["revision"]
    return None


def _verified_bodies(before, before_path, rollback, rollback_path, host, contract):
    if before["collection_id"] == rollback["collection_id"] or _timestamp(
        before["created_at"]
    ) >= _timestamp(rollback["created_at"]):
        fail("工程前後の独立した収集原本が必要です。", "DESIRED_INCOMPLETE")
    running, startup, first = _bodies(before, before_path, host)
    restored, saved, last = _bodies(rollback, rollback_path, host)
    if _normalized(running) != _normalized(restored) or _normalized(
        startup
    ) != _normalized(saved):
        fail(
            f"{host} の Running または Startup が工程前の状態と異なります。",
            "DESIRED_CONFLICT",
        )
    try:
        sections = _projection(_tree(saved))
    except ValueError:
        fail(f"{host} の Startup の設定範囲を確認できません。", "DESIRED_INCOMPLETE")
    changed = {
        s
        for s in contract["before"].keys() | contract["after"].keys()
        if contract["before"].get(s) != contract["after"].get(s)
    }
    if not changed or any(
        s in sections and sections[s] != contract["before"].get(s) for s in changed
    ):
        fail(f"{host} の Startup に計画対象の設定が残っています。", "DESIRED_CONFLICT")
    return _normalized(restored), dict(before=first, rollback=last)


@contextmanager
def _restored(store, work, candidate):
    root = Path(work["operation"])
    if (
        root.resolve() != root
        or not root.is_relative_to(store.project.root)
        or any(p.is_symlink() for p in (root, *root.parents))
    ):
        fail("元作業の保存範囲を確認してください。", "DESIRED_CONFLICT")
    workspace = open_operation_workspace(root.parent, root.name)
    if workspace.operation_root != root:
        fail("元作業の固定パスが一致しません。", "DESIRED_CONFLICT")
    with OperationLock(workspace, "cancel-restored-route-leaks") as lock:
        status = load_operation_metadata(root)["spec"]
        if status["workflow_state"] != "rollback_closed" or status["lifecycle"] not in {
            "completed",
            "completed_with_warnings",
        }:
            fail("切り戻し作業の終了確認が必要です。", "DESIRED_INCOMPLETE")
        closure = validate_closure(root)
        save_paths = [
            root / phase / "save-execution.json" for phase in ("apply", "rollback")
        ]
        if (
            closure["saved"]
            or {"apply_save", "rollback_save"} & closure["artifacts"].keys()
            or any(path.exists() or path.is_symlink() for path in save_paths)
        ):
            fail("設定保存を行った工程は対象外です。", "DESIRED_CONFLICT")
        plan = _document(root, "plan/execution-plan.json")
        rollback_path = root / "health/rollback/snapshot.json"
        report = verify(
            workspace, plan, rollback_path, lock=lock, recheck_rollback=True
        )
        approvals = _execution_approvals(root, work, report["sources"])
        contract = pinned_configuration_contract(workspace, candidate, plan)
        before_path = Path(plan["artifacts"]["before_snapshot"])
        before, rollback = _document(root, before_path), _document(root, rollback_path)
        observed = observe(store.project.root)
        latest = {s["hostname"]: s for s in observed["sources"]}
        collections = ProjectCollections(store.project.root)
        bodies = {}
        for host in report["sources"]:
            restored, bodies[host] = _verified_bodies(
                before,
                before_path,
                rollback,
                rollback_path,
                host,
                contract["devices"][host],
            )
            source = latest.get(host)
            if not source or _timestamp(source["collected_at"]) < _timestamp(
                bodies[host]["rollback"]["running"]["collected_at"]
            ):
                fail(
                    f"{host} の切り戻し後の Config を共通管理に登録してください。",
                    "DESIRED_INCOMPLETE",
                )
            raw = collections.catalog.content(source["record_id"])
            if (
                _normalized(
                    project_config(raw, hostname=host, mode="verbatim").content.decode()
                )
                != restored
            ):
                fail(
                    f"{host} の最新 Config が切り戻し原本と異なります。",
                    "DESIRED_STALE",
                )
        yield (
            dict(
                closure=canonical_sha256(closure),
                approvals=approvals,
                report=report["hash"],
                sources=bodies,
            ),
            observed,
        )


def cancel(store, ident, **kwargs):
    from .approval import ApprovalError
    from .collection_catalog import CatalogError
    from .config_body import ConfigBodyError
    from .health.snapshot import SnapshotBuildError
    from .operation import OperationError
    from .qualification import QualificationError
    from .schema import DocumentValidationError

    try:
        return _cancel(store, ident, **kwargs)
    except (
        ApprovalError,
        CatalogError,
        ConfigBodyError,
        DocumentValidationError,
        OperationError,
        QualificationError,
        SnapshotBuildError,
        OSError,
    ) as exc:
        from .desired_state import DesiredError

        raise DesiredError(
            "DESIRED_INCOMPLETE", "元作業の承認・終了証跡・構成原本を確認できません。"
        ) from exc


def _cancel(store, ident, *, candidate_hash, revision, reason, actor, guard=None):
    reason, actor = label(reason, "取消理由", 500), label(actor, "実施者", 200)
    candidate = store.candidate(ident)
    ids = _created(candidate)
    if candidate_hash != candidate["candidate_hash"]:
        fail("表示時の候補と一致しません。", "DESIRED_STALE")
    request = dict(
        candidate_hash=candidate_hash, revision=revision, actor=actor, reason=reason
    )
    with store._read() as db:
        work = _origin(store, db, candidate)
    if not work:
        fail("候補を採用した元作業がありません。", "DESIRED_INCOMPLETE")
    if (
        work["state"] == "creation_cancelled"
        and work.get("cancellation", {}).get("request") == request
    ):
        with guard() if guard else nullcontext():
            return work["cancellation"]
    if work["state"] != "rollback_verified" or work["revision"] != revision:
        fail("元作業の切り戻し確認と採用時の revision が必要です。", "DESIRED_STALE")
    with _restored(store, work, candidate) as (proof, observed):
        root = Path(work["operation"])
        with (
            locked_observation(store, observed) as context,
            store.allocation._db(write=True) as (db, state),
        ):
            journal = DesiredWork(store)
            fixed = journal._expect(db, str(root), work["token"], {"rollback_verified"})
            current = store._current(db, context)
            if (
                context["inventory"] != candidate["inventory"]
                or context["devices"] != candidate["devices"]
                or current["metadata"]["revision"] != revision
                or current["spec"] != candidate["document"]["spec"]
                or reservation_id(state, candidate)
            ):
                fail("採用時の台帳・割当・希望状態と一致しません。", "DESIRED_STALE")
            journal.require_publishable(db, operation=str(root))
            store._other_owners(db, candidate["changes"])
            require_current(store, db, fixed)
            auxiliary = fixed.get("auxiliary")
            if (
                not auxiliary
                or auxiliary["phase"] != "rollback"
                or registry(store, db)["routes"]
                != auxiliary["report"]["registry"]["routes"]
            ):
                fail(
                    "補助経路の所有・参照が工程前に戻っていません。", "DESIRED_CONFLICT"
                )
            if any(
                db.execute(
                    "SELECT 1 FROM desired_applied WHERE resource=?", (i,)
                ).fetchone()
                for i in ids
            ):
                fail("対象の適用済み配置が残っています。", "DESIRED_CONFLICT")
            removed = set(ids)
            current["spec"]["route_leaks"] = [
                r for r in current["spec"]["route_leaks"] if r["id"] not in removed
            ]
            origin = db.execute(
                "SELECT candidate FROM desired_revisions WHERE fabric=? AND revision=?",
                (store.fabric, revision),
            ).fetchone()
            prior = db.execute(
                "SELECT body, hash FROM desired_revisions WHERE fabric=? AND revision=?",
                (store.fabric, revision - 1),
            ).fetchone()
            from .desired_state import empty

            if (
                origin != (ident,)
                or (revision != 1 and not prior)
                or current["spec"]
                != (
                    store._decode(*prior)
                    if prior
                    else empty(context["project"], store.fabric)
                )["spec"]
            ):
                fail(
                    "取消後の構成が採用直前の希望状態と一致しません。",
                    "DESIRED_CONFLICT",
                )
            current["metadata"]["revision"] += 1
            validate(current, export=True)
            receipt = dict(
                request=request,
                candidate=ident,
                revision=revision + 1,
                resources=ids,
                operation=str(root),
                **proof,
                observation=observed["source_hash"],
            )
            with guard() if guard else nullcontext():
                db.execute(
                    "INSERT INTO desired_revisions VALUES(?,?,?,?,?)",
                    (
                        store.fabric,
                        revision + 1,
                        encoded(current),
                        canonical_sha256(current),
                        "cancel-restored-routes/" + ident,
                    ),
                )
                fixed.update(state="creation_cancelled", cancellation=receipt)
                journal._write(db, fixed, actor, reason)
            return receipt
