"""VLAN policy snapshots and durable allocation submission primitives.

This service is independent of HTTP and device connections. The caller supplies
normalized, trusted collection evidence, never browser-provided observations.
Filesystem/Web submission publication occurs between begin_submission and
confirm_submission; pending claims remain protected after a crash.
"""

from copy import deepcopy
from datetime import datetime, timezone
import re
import os
import stat
from hashlib import sha256
import uuid

from .resource_allocation import (
    ResourceAllocation,
    _preview,
    _request,
    _text,
    _id,
    fail,
)
from .vlan_policy import compile_policy, resolve_units, availability, choose, digest


def validate_candidate(candidate):
    """Reject malformed external candidates before following their references."""
    if (
        not isinstance(candidate, dict)
        or not isinstance(candidate.get("fabric_id"), str)
        or type(candidate.get("revision")) is not int
        or candidate["revision"] < 0
        or not isinstance(candidate.get("selection"), dict)
        or not isinstance(candidate.get("request"), dict)
        or not isinstance(candidate.get("segments"), list)
        or not candidate["segments"]
        or not isinstance(candidate.get("candidate_hash"), str)
        or type(candidate.get("new_l3vni")) is not bool
        or not isinstance(candidate.get("vrf_name"), str)
        or (
            candidate.get("extension_candidate") is not None
            and not isinstance(candidate["extension_candidate"], str)
        )
    ):
        fail("固定候補の形式を確認し、候補を再取得してください。")
    req = _request(candidate["request"])
    if req["fabric_id"] != candidate["fabric_id"] or any(
        not isinstance(s, dict)
        or type(s.get("l2vni")) is not int
        or not isinstance(s.get("vlan_assignments"), dict)
        or set(s["vlan_assignments"]) != set(req["targets"])
        for s in candidate["segments"]
    ):
        fail("固定候補の対象・機器別 VLAN を確認してください。")
    for segment in candidate["segments"]:
        for af in (4, 6):
            address = segment.get(f"ipv{af}")
            if address is not None and (
                not isinstance(address, dict)
                or not isinstance(address.get("gateway"), str)
                or not isinstance(address.get("subnet"), str)
            ):
                fail("固定候補の IP アドレスを確認してください。")


class VlanAllocations:
    def __init__(self, project_root, *, guard=None):
        self.ledger = ResourceAllocation(project_root)
        self.project = self.ledger.project
        self.guard = guard

    def commit(self, *args):
        from contextlib import nullcontext

        with self.guard() if self.guard else nullcontext():
            return self.ledger._commit(*args)

    def _extension_recheck(self, candidate, observed, roles):
        from .vlan_placement import extension_preview

        result = extension_preview(
            self,
            candidate["fabric_id"],
            candidate["extension_candidate"],
            observed,
            roles=roles,
        )
        return result["candidate"], result["statistics"]

    def _context(self, db, fabric, *, include_other_fabrics=False):
        from .project_dci import groups_document

        value = self.project._inspect(db)
        plan = value["plan"]
        if value["pending"] or not plan or not plan.get("device_registry"):
            fail(
                "機器 ID とグループを含む台帳を公開してください。",
                "ALLOCATION_COVERAGE",
            )
        devices = {
            r["hostname"]: plan["device_registry"]["bindings"][r["hostname"]]
            for r in value["rows"]
            if fabric in r.get("fabric_ids", [])
        }
        groups = {}
        document = plan["definitions"].get("device-groups")
        if document:
            resolved = groups_document(document, {r["hostname"] for r in value["rows"]})
            groups = {
                ("device-groups.yaml", k): v["devices"]
                for k, v in resolved.groups.items()
            }
        # Fixed local sources are also used by the existing definition editor.
        # The caller holds the Project lock, as does the editor during commit.
        from .project import load_text, ProjectError
        from .device_groups import resolve_group_document

        sources = {}
        for source in (
            "settings/device-groups.yaml",
            f"fabrics/{_id(fabric)}/device-groups.yaml",
        ):
            try:
                path = self.project.path(source)
                try:
                    fd = os.open(
                        path,
                        os.O_RDONLY
                        | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_NONBLOCK", 0),
                    )
                except FileNotFoundError:
                    continue
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                        raise ValueError()
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        raw = stream.read(65537)
                    if len(raw) > 65536:
                        raise ValueError()
                finally:
                    os.close(fd)
                names = (
                    set(devices)
                    if source.startswith("fabrics/")
                    else {r["hostname"] for r in value["rows"]}
                )
                resolved = resolve_group_document(
                    load_text(raw.decode(), max_bytes=65536), names
                )
                for name, group in resolved.groups.items():
                    groups[(source, name)] = group["devices"]
                sources[source] = sha256(raw).hexdigest()
            except (OSError, ValueError, ProjectError):
                fail(
                    f"{source} を解析できません。機器台帳の Device Group 設定で形式・公開機器・子グループを確認してください。",
                    "ALLOCATION_COVERAGE",
                )
        context = dict(
            project=value["project"]["id"],
            fabric=fabric,
            devices=devices,
            groups=groups,
            group_sources=sources,
            inventory_revision=value["current"],
        )

        if include_other_fabrics:
            scopes = {}
            for row in value["rows"]:
                for name in row.get("fabric_ids", []):
                    scopes.setdefault(name, {})[row["hostname"]] = plan["device_registry"]["bindings"][row["hostname"]]
            context["fabric_devices"] = scopes
        return context

    def save_policy(self, document, expected_revision, *, actor, reason, observed=None):
        from .resource_allocation import _observation

        observation = _observation(observed) if observed is not None else None
        fabric = _id(document.get("metadata", {}).get("fabric"))
        with self.project.locked() as project_db:
            context = self._context(project_db, fabric)
            compiled = compile_policy(document, **context)
            with self.ledger._db(write=True) as (db, state):
                self.ledger._expect(state, expected_revision)
                policies = state.setdefault("vlan_policies", {})
                previous = policies.get(fabric)
                if document["metadata"]["revision"] != (
                    previous["revision"] if previous else 0
                ):
                    fail(
                        "現在の割当方針 revision を指定してください。",
                        "ALLOCATION_STALE",
                    )
                if previous:
                    if previous["hash"] == compiled["hash"]:
                        return dict(
                            revision=state["revision"],
                            policy=deepcopy(previous),
                            reused=True,
                        )
                    from .vlan_policy import numbers

                    if observation is None:
                        fail(
                            "方針変更には全 Project の Config 観測が必要です。",
                            "ALLOCATION_COVERAGE",
                        )
                    protected = numbers(previous["spec"]["fabric"]["allowed_ranges"])
                    if protected & observation["used_vlans"].get(fabric, set()):
                        fail(
                            "観測済み VLAN を含む方針変更は影響確認が必要です。",
                            "ALLOCATION_CONFLICT",
                        )
                if any(
                    r["fabric_id"] == fabric and r["state"] != "released"
                    for r in state["reservations"]
                ):
                    fail(
                        "既存の予約・使用済み割当を保護するため、「既存割当への影響を確認」を実施してから保存してください。",
                        "ALLOCATION_CONFLICT",
                    )
                if previous:
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_revisions'"
                    ).fetchone()
                    if (
                        exists
                        and db.execute(
                            "SELECT 1 FROM desired_revisions WHERE fabric=? LIMIT 1",
                            (fabric,),
                        ).fetchone()
                    ):
                        fail(
                            "管理開始済みの資源への影響確認が必要です。",
                            "ALLOCATION_CONFLICT",
                        )
                compiled["revision"] += 1
                compiled["hash"] = digest(
                    {k: v for k, v in compiled.items() if k != "hash"}
                )
                policies[fabric] = compiled
                state["schema_version"] = max(state["schema_version"], 4)
                self.commit(db, state, actor, "vlan-policy.save", reason, fabric)
                return dict(revision=state["revision"], policy=deepcopy(compiled))

    @staticmethod
    def _policy(state, context):
        policy = state.get("vlan_policies", {}).get(context["fabric"])
        if not policy:
            fail("Fabric の VLAN 割当方針を設定してください。")
        if digest({k: v for k, v in policy.items() if k != "hash"}) != policy["hash"]:
            fail("割当方針の固定版 hash が一致しません。", "ALLOCATION_STORAGE")
        if (
            policy["inventory_revision"] != context["inventory_revision"]
            or policy["devices"] != context["devices"]
        ):
            fail(
                "公開台帳が変わりました。割当方針のメンバー・機器 ID を再確認してください。",
                "ALLOCATION_STALE",
            )
        for key, group in policy["spec"]["group_policies"].items():
            ref = group["group_ref"]
            members = context["groups"].get((ref["file"], ref["name"]))
            if (
                members is None
                or sorted(context["devices"].get(h, "") for h in members)
                != policy["memberships"][key]
            ):
                fail(
                    "Device Group が変更・削除されました。VLAN 割当方針で影響を確認して保存してください。",
                    "ALLOCATION_STALE",
                )
        for source, expected in policy.get("group_sources", {}).items():
            if context.get("group_sources", {}).get(source) != expected:
                fail(
                    "Device Group の保存版が変わりました。VLAN 割当方針で影響を確認して保存してください。",
                    "ALLOCATION_STALE",
                )
        return policy

    def _desired(self, db, context):
        from .desired_store import DesiredStore
        from .desired_state import effective

        versions, claims, vnis, subnets = {}, [], set(), {}
        for fabric, current in DesiredStore.current_fabrics(db, context["project"], context["fabric"]):
            versions[fabric] = current["metadata"]["revision"]
            for kind in ("l2vnis", "l3vnis"):
                for row in current["spec"].get(kind, []):
                    vnis.add(row["vni"])
                    for host, target in row["targets"]["devices"].items():
                        value = effective(row, host)
                        if value.get("vlan") is not None:
                            claims.append(
                                dict(
                                    fabric=fabric,
                                    members=[target["device_id"]],
                                    vlan=value["vlan"],
                                    mode="device",
                                    resource=row["id"],
                                )
                            )
                        if kind == "l2vnis" and value.get("vrf"):
                            import ipaddress

                            nets = subnets.setdefault(fabric, {}).setdefault(
                                value["vrf"], set()
                            )
                            for af in (4, 6):
                                nets.update(
                                    str(ipaddress.ip_interface(addr).network)
                                    for addr in value.get("svi", {}).get(
                                        f"ipv{af}_addresses", []
                                    )
                                )
        return (
            versions,
            claims,
            dict(
                vnis=sorted(vnis),
                subnets={
                    f: {v: sorted(n) for v, n in vs.items()}
                    for f, vs in subnets.items()
                },
            ),
        )

    @staticmethod
    def _desired_versions(db, fabric):
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desired_revisions'"
        ).fetchone()
        versions = (
            dict(
                db.execute(
                    "SELECT fabric,MAX(revision) FROM desired_revisions GROUP BY fabric"
                )
            )
            if exists
            else {}
        )
        versions.setdefault(fabric, 0)
        return versions

    @staticmethod
    def _claims(state, policy, *, fabric_devices=None):
        from .allocation_vlan import reserved_numbers

        claims = []
        local_ids = set(policy["devices"].values())
        from .removal_holds import active
        for hold in active(state):
            protected = sorted(local_ids.intersection(hold["pending_devices"]))
            if protected:
                claims.extend(dict(fabric=policy["fabric"], members=protected, mode="device", vlan=n)
                              for n in hold["resources"]["vlans"])


        def project_claim(claim):
            if claim["fabric"] == policy["fabric"]:
                claims.append(claim)
            elif shared := local_ids.intersection(claim["members"]):
                claims.append(dict(fabric=policy["fabric"], members=sorted(shared),
                                   vlan=claim["vlan"], mode="device"))

        for intent in state.get("vlan_intents", {}).values():
            if intent["fabric"] != policy["fabric"] and fabric_devices is None:
                continue
            for claim in intent["claims"]:
                project_claim(claim)
        for row in state["reservations"]:
            if row["state"] == "released":
                continue
            if row["fabric_id"] != policy["fabric"]:
                if row.get("transit_devices"):
                    project_claim(dict(fabric=row["fabric_id"], members=row["transit_devices"].values(),
                                       vlan=row["transit_vlan"]))
                elif fabric_devices is not None:
                    if "vlan_claims" in row:
                        for claim in row.get("vlan_resolved_claims", row["vlan_claims"]):
                            project_claim(claim)
                    else:
                        # Legacy reservations may have only a Fabric or hostname scope.
                        # Use published identities, stopping if the scope disappeared.
                        numbers = reserved_numbers(row)
                        if not numbers:
                            continue
                        devices = fabric_devices.get(row["fabric_id"])
                        scope = row.get("vlan_scope", {"type": "fabric"})
                        if devices is None or not set(scope.get("members", [])) <= devices.keys():
                            fail("別 Fabric の既存 VLAN 予約の保護機器を特定できません。", "ALLOCATION_COVERAGE")
                        hosts = devices if scope["type"] == "fabric" else scope["members"]
                        for vlan in numbers:
                            project_claim(dict(fabric=row["fabric_id"], vlan=vlan, members=[devices[h] for h in hosts]))
                continue
            if "vlan_claims" in row:
                claims.extend(row["vlan_claims"])
                continue
            scope = row.get("vlan_scope", {"type": "fabric"})
            hosts = (
                list(policy["devices"])
                if scope["type"] == "fabric"
                else scope["members"]
            )
            if not set(hosts) <= policy["devices"].keys():
                fail("既存予約の機器 ID を確認できません。", "ALLOCATION_COVERAGE")
            claims.extend(
                dict(
                    fabric=policy["fabric"],
                    mode=scope["type"],
                    members=[policy["devices"][h] for h in hosts],
                    vlan=n,
                )
                for n in reserved_numbers(row)
            )
        return claims

    def _prepare(
        self,
        state,
        context,
        desired_revision,
        desired_claims,
        desired_evidence,
        request,
        observed,
        selection,
        roles,
    ):
        policy = self._policy(state, context)
        req = _request(request)
        if (
            req["fabric_id"] != context["fabric"]
            or req["new_l3vni"]
            or req["count"] < 1
        ):
            fail(
                "この割当方針は L2 セグメント追加用です。L3VNI 作成は従来の処理を使用してください。"
            )
        if req.get("vlan_pool_id") or req.get("device_group"):
            fail("旧プール選択と VLAN 割当方針の選択は併用できません。")
        if not isinstance(selection, dict) or set(selection) - {
            "mode",
            "group_policies",
            "shared_rule",
            "pool",
            "fixed",
            "vnis",
        }:
            fail("VLAN 割当単位の選択項目を確認してください。")
        bindings = policy["devices"]
        if not set(req["targets"]) <= bindings.keys():
            fail("設定対象が公開 Fabric にありません。", "ALLOCATION_COVERAGE")
        selection = deepcopy(selection)
        fixed_vnis = selection.pop("vnis", None)
        if fixed_vnis is not None and (
            not isinstance(fixed_vnis, list)
            or len(fixed_vnis) != req["count"]
            or any(type(n) is not int or not 1 <= n <= 16777215 for n in fixed_vnis)
        ):
            fail("固定 L2VNI は各セグメントの有効な番号を指定してください。")
        fixed = selection.pop("fixed", None)
        if fixed is not None and (
            not isinstance(fixed, list) or len(fixed) != req["count"]
        ):
            fail("固定 VLAN は各セグメントの機器別実効値を指定してください。")
        pairs = observed.get("vpc_groups", {}).get(policy["fabric"], {})
        if any(not set(hosts) <= bindings.keys() for hosts in pairs.values()):
            fail("vPC ペアに公開 Fabric 外の機器があります。", "ALLOCATION_COVERAGE")
        units = resolve_units(
            policy,
            targets=[bindings[h] for h in req["targets"]],
            pairs={k: [bindings[h] for h in hs] for k, hs in pairs.items()},
            **selection,
        )
        obs = {
            bindings[h]: v
            for h, v in observed.get("host_vlans", {}).get(policy["fabric"], {}).items()
            if h in bindings
        }
        claims = self._claims(state, policy)
        allocated, choices, statistics = [], [], []
        reverse = {v: k for k, v in bindings.items()}
        for i in range(req["count"]):
            rows = availability(
                policy,
                units,
                observed=obs,
                claims=claims + allocated,
                desired=desired_claims,
                roles=roles,
                complete=observed.get("complete") is True,
            )
            if fixed is not None:
                values = fixed[i]
                if not isinstance(values, dict) or set(values) != set(req["targets"]):
                    fail("固定 VLAN は設定対象すべての実効値を指定してください。")
                values = {bindings[h]: n for h, n in values.items()}
            else:
                values = None
            picked = choose(rows, fixed=values)
            allocated.extend(
                dict(c, fabric=policy["fabric"], segment=i) for c in picked
            )
            choices.append(
                {reverse[h]: c["vlan"] for c in picked for h in c["targets"]}
            )
            statistics.append(rows)
        combined = deepcopy(observed)
        combined["used_vnis"] = sorted(
            set(observed.get("used_vnis", [])) | set(desired_evidence["vnis"])
        )
        for fabric, vrfs in desired_evidence["subnets"].items():
            for vrf, nets in vrfs.items():
                target = (
                    combined.setdefault("used_subnets", {})
                    .setdefault(fabric, {})
                    .setdefault(vrf, [])
                )
                target[:] = sorted(set(target) | set(nets))
        result = _preview(
            state, req, combined, roles, vlan_choices=choices, l2vni_choices=fixed_vnis
        )
        result.update(
            vlan_policy=deepcopy(policy),
            vlan_claims=allocated,
            desired_revision=desired_revision,
            selection=dict(
                deepcopy(selection),
                fixed=deepcopy(choices),
                vnis=[s["l2vni"] for s in result["segments"]],
            ),
            vlan_scope=dict(
                type="device_group",
                members=sorted({reverse[h] for c in allocated for h in c["members"]}),
            ),
        )
        result.pop("candidate_hash")
        result["candidate_hash"] = digest(result)
        return result, statistics

    def preview(self, request, observed, *, selection=None, roles=None):
        fabric = _id(request.get("fabric_id"))
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db, fabric)
            with self.ledger.read_snapshot() as (db, state):
                desired_revision, desired_claims, desired_evidence = self._desired(
                    db, context
                )
                state = deepcopy(state)
            result, statistics = self._prepare(
                state,
                context,
                desired_revision,
                desired_claims,
                desired_evidence,
                request,
                observed,
                selection or {},
                roles,
            )
        return dict(
            candidate=result, statistics=statistics, reservation_state="unreserved"
        )

    def statistics(self, fabric, targets, observed, *, selection=None, roles=None):
        from .vlan_placement import units

        with self.project.locked(readonly=True) as db:
            context = self._context(db, fabric)
            with self.ledger.read_snapshot() as (db, state):
                policy = self._policy(state, context)
                versions, desired, _ = self._desired(db, context)
                state = deepcopy(state)
            resolved = units(policy, targets, observed, selection or {})
            rows = availability(
                policy,
                resolved,
                observed={
                    policy["devices"][h]: v
                    for h, v in observed.get("host_vlans", {}).get(fabric, {}).items()
                    if h in policy["devices"]
                },
                claims=self._claims(state, policy),
                desired=desired,
                roles=roles,
                complete=observed.get("complete") is True,
            )
        reverse = {v: k for k, v in policy["devices"].items()}
        for row in rows:
            row["members"] = [reverse[h] for h in row["unit"]["members"]]
            row["targets"] = [reverse[h] for h in row["unit"]["targets"]]
        return dict(
            revision=state["revision"],
            policy_revision=policy["revision"],
            policy_hash=policy["hash"],
            desired_revision=versions,
            source_hash=observed["source_hash"],
            statistics=rows,
            calculated_at=datetime.now(timezone.utc).isoformat(),
        )

    def begin_submission(
        self,
        candidate,
        observed,
        *,
        request_id,
        plan_ref,
        plan_hash,
        actor,
        reason,
        roles=None,
    ):
        """Atomically reserve fixed values and journal an unpublished submission.

        The same request/actor/content recovers the committed result after a
        crash. No retry reallocates. A caller must reauthorize before every call.
        """
        validate_candidate(candidate)
        request_id, plan_ref = _id(request_id), _text(plan_ref, "計画参照", 512)
        actor, reason = _text(actor, "実施者"), _text(reason, "申請理由", 1000)
        if not isinstance(plan_hash, str) or not re.fullmatch(
            r"[a-f0-9]{64}", plan_hash
        ):
            fail("固定した計画 hash を指定してください。")
        if (
            not isinstance(candidate, dict)
            or "candidate_hash" not in candidate
            or digest({k: v for k, v in candidate.items() if k != "candidate_hash"})
            != candidate["candidate_hash"]
        ):
            fail("候補の hash が一致しません。", "ALLOCATION_CONFLICT")
        input_hash = digest(
            dict(
                candidate=candidate,
                plan_ref=plan_ref,
                plan_hash=plan_hash,
                reason=reason,
            )
        )
        fabric = candidate["fabric_id"]
        with self.project.locked(readonly=True) as project_db:
            context = self._context(project_db, fabric)
            with self.ledger.read_snapshot() as (db, state):
                previous = state.get("allocation_submissions", {}).get(request_id)
                if previous:
                    if (
                        previous["actor"] != actor
                        or previous["input_hash"] != input_hash
                    ):
                        fail(
                            "要求 ID が別の申請・実施者に使用されています。",
                            "ALLOCATION_CONFLICT",
                        )
                    return deepcopy(previous)
                self.ledger._expect(state, candidate["revision"])
                desired_revision, desired_claims, desired_evidence = self._desired(
                    db, context
                )
                state = deepcopy(state)
            # Expensive resolution occurs outside the allocation writer lock.
            selection = dict(
                candidate["selection"],
                fixed=[s["vlan_assignments"] for s in candidate["segments"]],
            )
            result, _ = (
                self._prepare(
                    state,
                    context,
                    desired_revision,
                    desired_claims,
                    desired_evidence,
                    candidate["request"],
                    observed,
                    selection,
                    roles,
                )
                if not candidate.get("extension_candidate")
                else self._extension_recheck(candidate, observed, roles)
            )
            if result["candidate_hash"] != candidate["candidate_hash"]:
                fail(
                    "候補・観測・希望状態が変わりました。番号を変更せず再確認してください。",
                    "ALLOCATION_STALE",
                )
            with self.ledger._db(write=True) as (db, current):
                if candidate.get("extension_candidate"):
                    from .desired_store import DesiredStore
                    DesiredStore(self.project, candidate["fabric_id"])._candidate(db, candidate["extension_candidate"])
                previous = current.get("allocation_submissions", {}).get(request_id)
                if previous:
                    if (
                        previous["actor"] != actor
                        or previous["input_hash"] != input_hash
                    ):
                        fail(
                            "要求 ID が別の申請・実施者に使用されています。",
                            "ALLOCATION_CONFLICT",
                        )
                    return deepcopy(previous)
                self.ledger._expect(current, candidate["revision"])
                latest = self._desired_versions(db, context["fabric"])
                if latest != desired_revision:
                    fail(
                        "希望状態が変更されました。再確認してください。",
                        "ALLOCATION_STALE",
                    )
                ident = uuid.uuid4().hex
                row = dict(
                    result,
                    id=ident,
                    actor=actor,
                    reason=reason,
                    state="reserved",
                    created_at=datetime.now(timezone.utc).isoformat(),
                    operation_ref=None,
                    plan_hash=None,
                    submission_ref=request_id,
                )
                entry = dict(
                    id=request_id,
                    actor=actor,
                    input_hash=input_hash,
                    plan_ref=plan_ref,
                    plan_hash=plan_hash,
                    reservation_id=ident,
                    state="pending",
                    fabric_id=fabric,
                )
                current["reservations"].append(row)
                current.setdefault("allocation_submissions", {})[request_id] = entry
                current["schema_version"] = max(4, current["schema_version"])
                self.commit(
                    db, current, actor, "submission.reserve", reason, request_id
                )
                return deepcopy(entry)

    def confirm_submission(self, request_id, *, actor, plan_ref, plan_hash):
        """Trusted publisher confirms that the matching submission is durable."""
        with self.ledger._db(write=True) as (db, state):
            entry = state.get("allocation_submissions", {}).get(request_id)
            if not entry or (entry["actor"], entry["plan_ref"], entry["plan_hash"]) != (
                actor,
                plan_ref,
                plan_hash,
            ):
                fail("申請と実施者・固定計画が一致しません。", "ALLOCATION_CONFLICT")
            if entry["state"] not in {"pending", "submitted"}:
                fail("取消済みの申請は確定できません。", "ALLOCATION_STATE")
            if entry["state"] == "pending":
                entry["state"] = "submitted"
                self.commit(
                    db,
                    state,
                    actor,
                    "submission.confirm",
                    "固定計画との申請関連を確定",
                    request_id,
                )
            return deepcopy(entry)

    def cancel_pending(
        self, request_id, observed, *, expected_revision, actor, reason, is_admin=False
    ):
        return self._cancel_unused(
            request_id,
            observed,
            expected_revision=expected_revision,
            actor=actor,
            reason=reason,
            is_admin=is_admin,
            required_state="pending",
        )

    def _cancel_unused(
        self,
        request_id,
        observed,
        *,
        expected_revision,
        actor,
        reason,
        is_admin,
        required_state,
    ):
        """Release only this never-published request, after fresh full evidence.

        Submitted/bound/inflight/unknown claims need the Operation cancellation
        workflow. This recovery operation cannot serve as a general unlock.
        """
        from .resource_allocation import _observation

        obs = _observation(observed)
        reason = _text(reason, "取消理由", 1000)
        with self.project.locked(readonly=True) as project_db:
            with self.ledger.read_snapshot() as (db, state):
                self.ledger._expect(state, expected_revision)
                entry = deepcopy(
                    state.get("allocation_submissions", {}).get(request_id)
                )
                if not entry or (entry["actor"] != actor and not is_admin):
                    fail(
                        "申請者本人または管理者が確認してください。",
                        "ALLOCATION_FORBIDDEN",
                    )
                row = deepcopy(self.ledger._row(state, entry["reservation_id"]))
                context = self._context(project_db, entry["fabric_id"])
                versions, desired, _ = self._desired(db, context)
            if (
                entry["state"] != required_state
                or row["state"] != "reserved"
                or row["operation_ref"] is not None
            ):
                fail("申請確定前の未使用予約だけを取り消せます。", "ALLOCATION_STATE")
            if versions != row["desired_revision"]:
                fail(
                    "希望状態が変更されています。資源との関連確認が必要です。",
                    "ALLOCATION_STALE",
                )
            policy = self._policy(state, context)
            reverse = {v: k for k, v in policy["devices"].items()}
            used = obs["host_vlans"].get(entry["fabric_id"], {})
            for claim in row["vlan_claims"]:
                if any(reverse[h] not in used for h in claim["members"]):
                    fail(
                        "確保範囲の Config 観測が不足しています。",
                        "ALLOCATION_COVERAGE",
                    )
                if any(claim["vlan"] in used[reverse[h]] for h in claim["members"]):
                    fail(
                        "予約した VLAN が観測済みです。照合してから解放してください。",
                        "ALLOCATION_CONFLICT",
                    )
            if row.get("desired_extension"):
                for host, placement in row["desired_extension"]["placements"].items():
                    if placement["vlan"] in used.get(host, set()):
                        fail(
                            "追加配置先の VLAN が観測済みです。切り戻し・構成照合後に解放してください。",
                            "ALLOCATION_CONFLICT",
                        )
            if not row.get("desired_extension") and any(
                s["l2vni"] in obs["used_vnis"] for s in row["segments"]
            ):
                fail(
                    "予約した VNI が観測済みです。照合してから解放してください。",
                    "ALLOCATION_CONFLICT",
                )
            with self.ledger._db(write=True) as (db, current):
                self.ledger._expect(current, expected_revision)
                if self._desired_versions(db, entry["fabric_id"]) != versions:
                    fail(
                        "希望状態が変更されました。再確認してください。",
                        "ALLOCATION_STALE",
                    )
                entry = current["allocation_submissions"][request_id]
                row = self.ledger._row(current, entry["reservation_id"])
                entry["state"] = "cancelled"
                if entry.get("preexisting"):
                    row.pop("submission_ref")
                else:
                    row.update(
                        state="released",
                        released_at=datetime.now(timezone.utc).isoformat(),
                    )
                self.commit(
                    db, current, actor, "submission.cancel_pending", reason, request_id
                )
                return dict(revision=current["revision"], submission=deepcopy(entry))

    def reserve_early(
        self, candidate, observed, *, request_id, actor, reason, roles=None
    ):
        """Explicit early reservation, using the same recoverable fixed claims.

        The staging journal is deliberately retained after detaching the claim
        from submission: a crash/retry must never create a second reservation.
        """
        validate_candidate(candidate)
        entry = self.begin_submission(
            candidate,
            observed,
            request_id=request_id,
            plan_ref="early:" + request_id,
            plan_hash=candidate["candidate_hash"],
            actor=actor,
            reason=reason,
            roles=roles,
        )
        with self.ledger._db(write=True) as (db, state):
            return self._finish_early(db, state, entry["id"], actor, reason)

    def _finish_early(self, db, state, request_id, actor, reason):
        current = state["allocation_submissions"][request_id]
        row = self.ledger._row(state, current["reservation_id"])
        if current["state"] == "early_reserved":
            return dict(revision=state["revision"], reservation=deepcopy(row))
        if current["state"] != "pending" or row["state"] != "reserved":
            fail("先行予約の状態が変更されています。", "ALLOCATION_STATE")
        current["state"] = "early_reserved"
        row.pop("submission_ref")
        row["early_request"] = request_id
        self.commit(db, state, actor, "reservation.early", reason, row["id"])
        return dict(revision=state["revision"], reservation=deepcopy(row))

    def submit_early(
        self,
        reservation_id,
        *,
        expected_revision,
        request_id,
        plan_ref,
        plan_hash,
        actor,
        reason,
        roles=None,
    ):
        """Associate a preexisting unused reservation without allocating again."""
        from .allocation_vlan import authorize
        from .resource_allocation import effective_settings

        request_id = _id(request_id)
        plan_ref, actor = _text(plan_ref, "計画参照", 512), _text(actor, "実施者")
        reason = _text(reason, "申請理由", 1000)
        if not isinstance(plan_hash, str) or not re.fullmatch(
            r"[a-f0-9]{64}", plan_hash
        ):
            fail("固定した計画 hash を指定してください。")
        input_hash = digest(
            dict(
                reservation_id=reservation_id,
                plan_ref=plan_ref,
                plan_hash=plan_hash,
                reason=reason,
            )
        )
        with self.project.locked(readonly=True) as project_db:
            with self.ledger.read_snapshot() as (_, snapshot):
                fabric = self.ledger._row(snapshot, reservation_id)["fabric_id"]
            context = self._context(project_db, fabric)
            with self.ledger._db(write=True) as (db, state):
                row = self.ledger._row(state, reservation_id)
                if row["actor"] != actor:
                    fail(
                        "先行予約した実施者が申請してください。", "ALLOCATION_FORBIDDEN"
                    )
                if roles is not None:
                    authorize(effective_settings(state, row["fabric_id"]), row, roles)
                previous = state.get("allocation_submissions", {}).get(request_id)
                if previous:
                    if (
                        previous["actor"] != actor
                        or previous["input_hash"] != input_hash
                    ):
                        fail(
                            "要求 ID が別の申請に使用されています。",
                            "ALLOCATION_CONFLICT",
                        )
                    return deepcopy(previous)
                self.ledger._expect(state, expected_revision)
                if (
                    row["state"] != "reserved"
                    or row.get("submission_ref")
                    or not row.get("early_request")
                ):
                    fail("未使用の明示先行予約だけを引き継げます。", "ALLOCATION_STATE")
                self._policy(state, context)
                entry = dict(
                    id=request_id,
                    actor=actor,
                    input_hash=input_hash,
                    plan_ref=plan_ref,
                    plan_hash=plan_hash,
                    reservation_id=reservation_id,
                    state="pending",
                    fabric_id=row["fabric_id"],
                    preexisting=True,
                )
                row["submission_ref"] = request_id
                state.setdefault("allocation_submissions", {})[request_id] = entry
                self.commit(
                    db, state, actor, "submission.use_early", reason, request_id
                )
                return deepcopy(entry)

    def cancel_confirmed(
        self, request_id, observed, *, expected_revision, actor, reason, is_admin=False
    ):
        """Invalidate a never-sent Operation before compensating its claims.

        Crash after operation cancellation leaves the reservation protected and
        retryable. The Operation lock spans final observation/CAS checks so an
        approval cannot race compensation into a device send.
        """
        from pathlib import Path
        from .allocation_overlay import cancel_plan
        from .operation import (
            OperationLock,
            open_operation_workspace,
            load_operation_metadata,
        )

        with self.ledger.read_snapshot() as (_, state):
            self.ledger._expect(state, expected_revision)
            entry = deepcopy(state.get("allocation_submissions", {}).get(request_id))
            if not entry or (entry["actor"] != actor and not is_admin):
                fail(
                    "申請者本人または管理者が確認してください。", "ALLOCATION_FORBIDDEN"
                )
            row = deepcopy(self.ledger._row(state, entry["reservation_id"]))
        if entry["state"] != "submitted":
            fail("確定済みの申請を指定してください。", "ALLOCATION_STATE")
        path = Path(entry["plan_ref"])
        if (
            not path.is_absolute()
            or ".." in path.parts
            or not path.resolve().is_relative_to(self.project.root)
            or any(p.is_symlink() for p in [path, *path.parents])
        ):
            fail(
                "計画の保存先と Project の対応を確認してください。",
                "ALLOCATION_STORAGE",
            )
        if row["state"] == "bound":
            if (
                row["operation_ref"] != entry["plan_ref"]
                or row["plan_hash"] != entry["plan_hash"]
            ):
                fail(
                    "申請後に別の実行計画へ移行しています。作業側で取り消してください。",
                    "ALLOCATION_STATE",
                )
            result = cancel_plan(
                self.project.root,
                row["id"],
                expected_revision,
                actor=actor,
                is_admin=is_admin,
                reason=reason,
            )
            expected_revision = result["revision"]
        workspace = open_operation_workspace(path.parent, path.name)
        with OperationLock(workspace, "allocation-submission-cancel"):
            if load_operation_metadata(path)["spec"]["lifecycle"] != "cancelled":
                fail(
                    "計画を無効化してから申請を取り消してください。", "ALLOCATION_STATE"
                )
            return self._cancel_unused(
                request_id,
                observed,
                expected_revision=expected_revision,
                actor=actor,
                reason=reason,
                is_admin=is_admin,
                required_state="submitted",
            )


def guard_management_adoption(state, changes, fabric):
    """An observed configuration cannot take another submission's new claims."""
    from .allocation_vlan import claims_for_device
    from .desired_state import effective, fail as desired_fail

    from .removal_holds import blocks_changes
    if blocks_changes(state, changes, fabric):
        desired_fail("停止機器の撤去後保護と重複しています。", "DESIRED_CONFLICT")
    active = [
        r
        for r in state["reservations"]
        if r["state"] != "released" and (r.get("vlan_claims") or r.get("transit_vlan"))
    ]
    for change in changes:
        row = change.get("after")
        if row is None or change["kind"] not in {"l2vnis", "l3vnis"}:
            continue
        for host, placement in row["targets"]["devices"].items():
            value = effective(row, host)
            device = placement["device_id"]
            for reservation in active:
                if reservation.get("transit_vlan") is not None and (
                    value["vni"] == reservation["l3vni"] or
                    (value.get("vlan") == reservation["transit_vlan"] and
                     (fabric == reservation["fabric_id"] or device in reservation.get("transit_devices", {}).values()))
                ):
                    desired_fail("新規 VRF の割当と VNI または transit VLAN が重複しています。", "DESIRED_CONFLICT")
                if (value["vni"] in {s["l2vni"] for s in reservation["segments"]}
                        or (reservation.get("purpose") == "ds05a_fixture_withdrawal"
                            and reservation.get("l3vni") == value["vni"])):
                    desired_fail(
                        "同じ VNI に未完了の割当申請があります。所有関係を確認してから管理開始してください。",
                        "DESIRED_CONFLICT",
                    )
                if value.get("vlan") in claims_for_device(reservation, fabric, host, device):
                    desired_fail(
                        "同じ機器の VLAN に未完了の割当申請があります。別の予約を管理開始で引き取れません。",
                        "DESIRED_CONFLICT",
                    )
