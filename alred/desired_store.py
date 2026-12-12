"""Project desired-state store on the common allocation database.

Candidate bodies and their request journal commit together. There are no mutable
filesystem pointers and no dependence on a Web login database.
"""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import json
import re
import sqlite3

from .desired_state import DesiredError, empty, fail, load, resolve, uuid7, validate
from .project import Project, load_text
from .resource_allocation import ResourceAllocation
from .schema import canonical_sha256

STORE_VERSION = 2


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def label(value, name, maximum=1000):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(c) < 32 for c in value)
    ):
        fail(f"{name} の形式を確認してください。")
    return value


class DesiredStore:
    def __init__(self, project_root, fabric):
        self.project = (
            project_root if isinstance(project_root, Project) else Project(project_root)
        )
        self.fabric = label(fabric, "Fabric", 254)
        self.allocation = ResourceAllocation(self.project)

    def _context(self, db):
        state = self.project._inspect(db)
        plan = state["plan"]
        if state["pending"] or not plan or "device_registry" not in plan:
            fail("機器 ID を含む台帳を公開してください。", "DESIRED_INCOMPLETE")
        devices = {
            r["hostname"]: plan["device_registry"]["bindings"][r["hostname"]]
            for r in state["rows"]
            if self.fabric in r.get("fabric_ids", [])
        }
        if not devices:
            fail("公開台帳に対象 Fabric の機器がありません。", "DESIRED_INCOMPLETE")
        return dict(
            project=state["project"]["id"],
            fabric=self.fabric,
            inventory=state["current"],
            devices=devices,
            server_trunks={r["hostname"]: r["server_trunks"] for r in state["rows"]
                           if r["hostname"] in devices and r.get("server_trunks")},
        )

    @staticmethod
    def _version(db):
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_meta'"
        ).fetchone()
        if not exists:
            return False
        row = db.execute("SELECT version FROM desired_meta WHERE id=1").fetchone()
        if row is None or row[0] not in (1, STORE_VERSION):
            fail(
                "未対応の希望状態 store version です。更新を中止しました。",
                "DESIRED_STORAGE",
            )
        return True

    @classmethod
    def _migrate(cls, db):
        if cls._version(db):
            if db.execute("SELECT version FROM desired_meta WHERE id=1").fetchone()[0] == 1:
                db.execute("CREATE TABLE desired_work (fabric TEXT NOT NULL, operation TEXT NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(fabric,operation))")
                db.execute("UPDATE desired_meta SET version=2 WHERE id=1")
            return
        # execute, not executescript: never implicitly commit the allocation txn.
        for statement in (
            "CREATE TABLE desired_meta (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)",
            "INSERT INTO desired_meta VALUES(1,2)",
            "CREATE TABLE desired_revisions (fabric TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, candidate TEXT NOT NULL, PRIMARY KEY(fabric,revision))",
            "CREATE TABLE desired_candidates (id TEXT PRIMARY KEY, fabric TEXT NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL)",
            "CREATE TABLE desired_requests (fabric TEXT NOT NULL, request TEXT NOT NULL, input_hash TEXT NOT NULL, actor TEXT NOT NULL, candidate TEXT NOT NULL REFERENCES desired_candidates(id), PRIMARY KEY(fabric,request))",
            "CREATE TABLE desired_events (id INTEGER PRIMARY KEY, fabric TEXT NOT NULL, created_at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL, reason TEXT NOT NULL, body TEXT NOT NULL)",
            "CREATE TABLE desired_applied (fabric TEXT NOT NULL, resource TEXT NOT NULL, device TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(fabric,resource,device))",
            "CREATE TABLE desired_work (fabric TEXT NOT NULL, operation TEXT NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(fabric,operation))",
        ):
            db.execute(statement)

    @contextmanager
    def _read(self):
        for suffix in ("", "-journal", "-wal", "-shm"):
            self.project.path(f".alred/resource-allocation.sqlite3{suffix}")
        if not self.allocation.path.exists():
            yield None
            return
        db = None
        try:
            db = sqlite3.connect(
                self.allocation.path.as_uri() + "?mode=ro",
                uri=True,
                timeout=10,
                isolation_level=None,
            )
            db.execute("BEGIN")
            yield db if self._version(db) else None
        except sqlite3.DatabaseError as exc:
            raise DesiredError(
                "DESIRED_STORAGE",
                "希望状態 DB の保存先・整合性・ロックを確認してください。",
            ) from exc
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _decode(body, expected_hash):
        try:
            value = json.loads(body)
        except (ValueError, TypeError):
            fail("希望状態の保存内容を読み取れません。", "DESIRED_STORAGE")
        if canonical_sha256(value) != expected_hash:
            fail("希望状態の保存 hash が一致しません。", "DESIRED_STORAGE")
        return value

    def _current(self, db, context):
        return self._read_current(db, context["project"], self.fabric)

    @classmethod
    def _read_current(cls, db, project, fabric):
        row = (
            db.execute(
                "SELECT body,hash,revision FROM desired_revisions WHERE fabric=? ORDER BY revision DESC LIMIT 1",
                (fabric,),
            ).fetchone()
            if db
            else None
        )
        if row is None:
            return empty(project, fabric)
        value = cls._decode(row[0], row[1])
        try:
            validate(value, export=True)
        except DesiredError as exc:
            raise DesiredError(
                "DESIRED_STORAGE", "保存済み希望状態の schema が不正です。"
            ) from exc
        if value["metadata"] != dict(
            project=project, fabric=fabric, revision=row[2]
        ):
            fail("保存済み希望状態の範囲・revision が一致しません。", "DESIRED_STORAGE")
        return value

    def export(self):
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db)
            with self._read() as db:
                return self._current(db, context)

    @classmethod
    def current_fabrics(cls, db, project, fabric):
        """Read adopted documents in the caller's shared allocation snapshot."""
        versioned = cls._version(db)
        fabrics = {fabric}
        if versioned:
            fabrics.update(r[0] for r in db.execute("SELECT DISTINCT fabric FROM desired_revisions"))
        for fabric in sorted(fabrics):
            yield fabric, cls._read_current(db if versioned else None, project, fabric)

    def _input(self, document):
        value = (
            load(document)
            if isinstance(document, str)
            else validate(deepcopy(document))
        )
        ref = value["spec"].get("device_groups_ref")
        if ref:
            path = self.project.path(ref["path"])
            if path.stat().st_size > 2 * 1024**2:
                fail("group file は 2 MiB 以下にしてください。")
            groups = load_text(path.read_text(encoding="utf-8"))
            from .schema import DocumentValidationError, validate_document

            try:
                validate_document(groups, kind="OverlayDeviceGroups")
            except DocumentValidationError as exc:
                raise DesiredError(
                    "DESIRED_INVALID", "group file の schema を確認してください。"
                ) from exc
            value["spec"].pop("device_groups_ref")
            value["spec"]["device_groups"] = groups["spec"]["device_groups"]
        return value

    def preview(self, document):
        value = self._input(document)
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db)
            with self._read() as db:
                current = self._current(db, context)
        result = resolve(current, value, devices=context["devices"])
        return dict(
            result,
            inventory=context["inventory"],
            temporary_ids=True,
            note="未採用の候補です。preview の新規 ID は仮 ID であり、保存時に UUID v7 を発行します。",
        )

    def save_candidate(
        self,
        document,
        *,
        request_id,
        actor,
        reason,
        observation=None,
        guard=None,
        allocation_id=None,
    ):
        request_id = label(request_id, "要求 ID", 128)
        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        value = self._input(document)
        input_hash = canonical_sha256(
            dict(
                document=value,
                reason=reason,
                observation=observation,
                allocation_id=allocation_id,
            )
        )
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db)
            with self._read() as db:
                replay = self._replay(db, request_id, input_hash, actor)
                if replay:
                    return replay
                current = self._current(db, context)
            prepared = resolve(current, value, devices=context["devices"], new_id=uuid7)
            if observation:
                selected = {(c["kind"], identity_key(c["kind"], c["after"]))
                            for c in prepared["changes"] if c["after"]}
                for warning in observation.get("consistency_warnings", []):
                    if ((warning["kind"], warning["key"]) in selected
                            and warning not in prepared["consistency_warnings"]):
                        prepared["consistency_warnings"].append(warning)
            candidate = dict(
                prepared,
                id=uuid7(),
                persistent=True,
                temporary_ids=False,
                source=value,
                input_hash=input_hash,
                inventory=context["inventory"],
                devices=context["devices"],
                actor=actor,
                reason=reason,
                observation=observation,
                allocation_id=allocation_id,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            raw = encoded(candidate)
            self.project.capacity(len(raw.encode()) * 3 + 65536)
            return self._save_prepared(
                candidate,
                request_id,
                input_hash,
                actor,
                reason,
                context,
                current,
                guard=guard,
            )

    def _save_prepared(
        self,
        candidate,
        request_id,
        input_hash,
        actor,
        reason,
        context,
        current,
        *,
        guard=None,
    ):
        raw = encoded(candidate)
        with self.allocation._db(write=True) as (db, _allocation_state):
            self._migrate(db)
            replay = self._replay(db, request_id, input_hash, actor)
            if replay:
                return replay
            if (
                self._current(db, context)["metadata"]["revision"]
                != current["metadata"]["revision"]
            ):
                fail("管理状態が更新されました。再確認してください。", "DESIRED_STALE")
            if candidate.get("allocation_id"):
                from .desired_allocation import validate_reservation

                validate_reservation(self, _allocation_state, candidate, actor)
            digest = canonical_sha256(candidate)
            with guard() if guard else nullcontext():
                db.execute(
                    "INSERT INTO desired_candidates VALUES(?,?,?,?)",
                    (candidate["id"], self.fabric, raw, digest),
                )
                db.execute(
                    "INSERT INTO desired_requests VALUES(?,?,?,?,?)",
                    (self.fabric, request_id, input_hash, actor, candidate["id"]),
                )
                self._event(
                    db,
                    actor,
                    "candidate.create",
                    candidate["id"],
                    reason,
                    {"input_hash": input_hash},
                )
        return candidate

    def _replay(self, db, request, input_hash, actor):
        if db is None:
            return None
        row = db.execute(
            "SELECT input_hash,actor,candidate FROM desired_requests WHERE fabric=? AND request=?",
            (self.fabric, request),
        ).fetchone()
        if row is None:
            return None
        if row[:2] != (input_hash, actor):
            fail(
                "要求 ID は同じ入力・実施者の再送にだけ使用できます。",
                "DESIRED_CONFLICT",
            )
        return self._candidate(db, row[2])

    def _candidate(self, db, ident, *, include_discarded=False):
        row = (
            db.execute(
                "SELECT body,hash FROM desired_candidates WHERE id=? AND fabric=?",
                (ident, self.fabric),
            ).fetchone()
            if db
            else None
        )
        if row is None:
            fail("対象範囲に候補がありません。", "DESIRED_CONFLICT")
        value = self._decode(*row)
        validate(value["document"], export=True)
        if (
            value["id"] != ident
            or value["document"]["metadata"]["fabric"] != self.fabric
        ):
            fail("候補の範囲が一致しません。", "DESIRED_STORAGE")
        if not include_discarded:
            from .desired_discard import receipt
            if receipt(db, self.fabric, ident):
                fail("破棄済みの候補は使用できません。新しい候補を作成してください。", "DESIRED_CONFLICT")
        return value

    def candidate(self, ident, *, include_discarded=False):
        if not re.fullmatch(r"[0-9a-f-]{36}", ident):
            fail("候補 ID の形式を確認してください。")
        with self.project.locked(readonly=True) as project_db:
            self._context(project_db)
            with self._read() as db:
                return self._candidate(db, ident, include_discarded=include_discarded)

    def candidates(self, *, offset=0, limit=25, include_discarded=False):
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            fail("ページ範囲を確認してください。")
        with self.project.locked(readonly=True) as project_db:
            self._context(project_db)
            with self._read() as db:
                if db is None:
                    return dict(total=0, items=[])
                predicate = "fabric=?"
                if not include_discarded:
                    predicate += " AND NOT EXISTS (SELECT 1 FROM desired_events e WHERE e.fabric=desired_candidates.fabric AND e.subject=desired_candidates.id AND e.action='candidate.discard')"
                total = db.execute(
                    "SELECT count(*) FROM desired_candidates WHERE " + predicate,
                    (self.fabric,),
                ).fetchone()[0]
                rows = db.execute(
                    "SELECT id FROM desired_candidates WHERE " + predicate + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    (self.fabric, limit, offset),
                ).fetchall()
                return dict(
                    total=total, items=[self._candidate(db, row[0], include_discarded=include_discarded) for row in rows]
                )

    def _event(self, db, actor, action, subject, reason, body):
        db.execute(
            "INSERT INTO desired_events(fabric,created_at,actor,action,subject,reason,body) VALUES(?,?,?,?,?,?,?)",
            (
                self.fabric,
                datetime.now(timezone.utc).isoformat(),
                actor,
                action,
                subject,
                reason,
                encoded(body),
            ),
        )

    def applied(self, *, include_evidence=False):
        with self.project.locked(readonly=True) as project_db:
            self._context(project_db)
            with self._read() as db:
                rows = (
                    db.execute(
                        "SELECT resource,device,body,hash,revision FROM desired_applied WHERE fabric=?",
                        (self.fabric,),
                    ).fetchall()
                    if db
                    else []
                )
                result = {}
                for resource, device, body, digest, revision in rows:
                    record = self._decode(body, digest)
                    result.setdefault(resource, {})[device] = (
                        dict(record, revision=revision)
                        if include_evidence else record["config"]
                    )
                return result

    def adoption_candidate(
        self, selection, *, request_id, actor, reason, source_hash, guard=None
    ):
        from .desired_observation import observe, adoption_patch

        observed = observe(self.project.root, self.fabric)
        if observed["source_hash"] != source_hash:
            fail(
                "観測世代が更新されています。取込候補を再確認してください。",
                "DESIRED_STALE",
            )
        value = adoption_patch(self.export(), observed, selection)
        return self.save_candidate(
            value,
            request_id=request_id,
            actor=actor,
            reason=reason,
            observation=observed,
            guard=guard,
        )

    def adopt(self, ident, *, candidate_hash, actor, reason, guard=None):
        """Explicit management adoption only, never a substitute for device approval.

        The caller authorizes all affected resources. Fresh catalog evidence is
        compared to the fixed candidate; an arbitrary edited candidate cannot be
        adopted using this path.
        """
        from .desired_observation import observe, adoption_patch

        actor, reason = label(actor, "実施者", 200), label(reason, "理由")
        candidate = self.candidate(ident)
        if candidate_hash != candidate["candidate_hash"] or not candidate.get(
            "observation"
        ):
            fail("観測に基づく取込候補と確認 hash が必要です。", "DESIRED_CONFLICT")
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db)
            if context["inventory"] != candidate["inventory"]:
                fail(
                    "台帳が変更されました。取込候補を作り直してください。",
                    "DESIRED_STALE",
                )
            observed = observe(self.project.root, self.fabric)
            if observed["source_hash"] != candidate["observation"]["source_hash"]:
                fail(
                    "観測世代が変更されました。取込候補を再確認してください。",
                    "DESIRED_STALE",
                )
            with self._read() as db:
                published = (
                    db.execute(
                        "SELECT body,hash FROM desired_revisions WHERE fabric=? AND candidate=?",
                        (self.fabric, ident),
                    ).fetchone()
                    if db
                    else None
                )
                if published:
                    return self._decode(*published)
                current = self._current(db, context)
            selection = [
                {"kind": c["kind"], "key": identity_key(c["kind"], c["after"])}
                for c in candidate["changes"]
                if c["action"] == "add"
            ]
            if len(selection) != len(candidate["changes"]) or not selection:
                fail(
                    "明示取込では既存資源の更新・削除を採用できません。",
                    "DESIRED_CONFLICT",
                )
            restored = candidate["observation"].get("ds05a_verified_rollback")
            if restored is None:
                reconstructed = adoption_patch(current, observed, selection)
            else:
                from .lab_route_readoption import reconstruct
                if not isinstance(restored, dict):
                    fail("試験用の切り戻し証跡を確認してください。", "DESIRED_INVALID")
                reconstructed, checked = reconstruct(self, restored.get("change_id"), current, observed)
                if restored != checked:
                    fail("候補作成後に切り戻しの取込根拠が変わりました。", "DESIRED_STALE")
            # IDs were allocated when the candidate was saved. Reuse them
            # only after independently reconstructing the source fields.
            ids = iter(c["after"]["id"] for c in candidate["changes"])
            actual = resolve(
                current,
                reconstructed,
                devices=context["devices"],
                new_id=lambda: next(ids),
            )
            # Resource order is deterministic, but compare by natural key
            # because the diff order is by UUID, not row order.
            wanted = deepcopy(candidate["document"])
            for kind in ("l2vnis", "l3vnis", "route_leaks"):
                id_map = {identity_key(kind, r): r["id"] for r in wanted["spec"][kind]}
                for row in actual["document"]["spec"][kind]:
                    row["id"] = id_map[identity_key(kind, row)]
            if actual["document"] != wanted:
                fail(
                    "取込候補が観測値と一致しません。変更計画を使用してください。",
                    "DESIRED_CONFLICT",
                )
            revision = current["metadata"]["revision"] + 1
            wanted["metadata"]["revision"] = revision
            validate(wanted, export=True)
            from .desired_state import effective

            baselines = []
            for change in candidate["changes"]:
                row = change["after"]
                for host in row["targets"]["devices"]:
                    baseline = dict(
                        config=effective(row, host),
                        source=observed["hosts"][host]["source"],
                        health="UNKNOWN",
                        saved="UNKNOWN",
                        origin="adoption",
                    )
                    baselines.append(
                        (
                            self.fabric,
                            row["id"],
                            host,
                            revision,
                            encoded(baseline),
                            canonical_sha256(baseline),
                        )
                    )
            wanted_raw, wanted_hash = encoded(wanted), canonical_sha256(wanted)
            with self.allocation._db(write=True) as (db, _allocation):
                self._migrate(db)
                self._candidate(db, ident)
                published = db.execute(
                    "SELECT body,hash FROM desired_revisions WHERE fabric=? AND candidate=?",
                    (self.fabric, ident),
                ).fetchone()
                if published:
                    return self._decode(*published)
                if (
                    self._current(db, context)["metadata"]["revision"]
                    != current["metadata"]["revision"]
                ):
                    fail(
                        "管理状態が更新されました。取込候補を再確認してください。",
                        "DESIRED_STALE",
                    )
                from .desired_work import DesiredWork
                DesiredWork(self).require_publishable(db)
                if restored is not None:
                    from .lab_route_readoption import require_current
                    require_current(self, db, restored)
                self._other_owners(db, candidate["changes"])
                from .vlan_allocation import guard_management_adoption
                guard_management_adoption(_allocation, candidate['changes'], self.fabric)
                with guard() if guard else nullcontext():
                    db.execute(
                        "INSERT INTO desired_revisions VALUES(?,?,?,?,?)",
                        (
                            self.fabric,
                            revision,
                            wanted_raw,
                            wanted_hash,
                            ident,
                        ),
                    )
                    db.executemany(
                        "INSERT INTO desired_applied VALUES(?,?,?,?,?,?)", baselines
                    )
                    self._event(
                        db,
                        actor,
                        "desired.adopt",
                        ident,
                        reason,
                        dict(revision=revision, source_hash=observed["source_hash"]),
                    )
                return wanted

    def _other_owners(self, db, changes):
        """Shared devices cannot acquire competing owners in another Fabric."""
        from .desired_state import effective

        def ownership(kind, device, value):
            if kind == "route_leaks":
                policy = value["policy"]
                keys = {(device, "leak", identity_key(kind, value)),
                        (device, "vrf_policy", (value["vrf"]["name"], value["address_family"], policy["type"]))}
                for name in ("import_route_map", "export_route_map", "import_prefix_list", "export_prefix_list", "own_rt_list", "source_rt_list"):
                    if name in policy:
                        family = "map" if "route_map" in name else "prefix" if "prefix" in name else "rt_list"
                        keys.add((device, family, policy[name]))
                return keys
            keys = {(device, "vni", value["vni"])}
            if value.get("vlan"):
                keys.add((device, "vlan", value["vlan"]))
            if kind == "l3vnis":
                keys.add((device, "vrf", value["vrf"]))
            return keys

        wanted = set()
        for change in changes:
            row = change.get("after")
            if row is None:
                continue
            for host, placement in row["targets"]["devices"].items():
                value = effective(row, host)
                device = placement["device_id"]
                wanted.update(ownership(change["kind"], device, value))
        for body, digest in db.execute(
            "SELECT d.body,d.hash FROM desired_revisions d JOIN (SELECT fabric,max(revision) AS r FROM desired_revisions GROUP BY fabric) m ON m.fabric=d.fabric AND m.r=d.revision WHERE d.fabric<>?",
            (self.fabric,),
        ):
            state = self._decode(body, digest)
            validate(state, export=True)
            for kind in ("l2vnis", "l3vnis", "route_leaks"):
                for row in state["spec"][kind]:
                    for host, placement in row["targets"]["devices"].items():
                        value = effective(row, host)
                        device = placement["device_id"]
                        occupied = ownership(kind, device, value)
                        if wanted & occupied:
                            fail(
                                "同じ機器の資源は別の管理範囲で管理されています。所有範囲を確認してください。",
                                "DESIRED_CONFLICT",
                            )


def identity_key(kind, row):
    from .desired_state import identity

    return identity(kind, row)
