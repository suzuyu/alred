"""Desired-state plans pinned to the existing Before/approval/Operation contract."""

from pathlib import Path
import json
from types import SimpleNamespace

import yaml

from .desired_plan import render_review
from .desired_state import effective, fail
from .desired_work import DesiredWork
from .operation import (
    atomic_write_bytes,
    atomic_write_json,
    load_operation_metadata,
    transition_workflow,
    now_in_timezone,
)
from .schema import canonical_sha256, source_sha256


def build_plan(
    store,
    candidate_id,
    workspace,
    *,
    inventory_path,
    lock,
    actor,
    reason,
    acknowledge_before_fail=False,
    before_fail_reason="",
    forwarding_request=None,
    planning_fence=None,
    expected_forwarding_hash=None,
    communication_plan=None,
    lab_scope=None,
    endpoint_probe=None,
    src_enrollment=None,
    prohibit_save=False,
):
    """Public planner requires a trusted work boundary for route-leak changes."""
    conditions = None
    if lab_scope is not None or endpoint_probe is not None:
        if not communication_plan or not forwarding_request or not forwarding_request.get("communication_required"):
            fail("ラボ依存確認には必須の通信試験を指定してください。", "DESIRED_INVALID")
        with store.project.locked(readonly=True) as db:
            if store.project.meta(db)["environment"].lower() != "lab":
                fail("ラボ依存確認は lab Project でのみ利用できます。", "DESIRED_INVALID")
    if communication_plan is not None and forwarding_request is None:
        fail("通信 plan には FIB 確認条件が必要です。", "DESIRED_INVALID")
    if forwarding_request is not None:
        from .desired_route_work import PlanningFence
        if not isinstance(planning_fence, PlanningFence):
            fail("FIB 入力と同じ Fabric の有効な変更予約が必要です。", "DESIRED_INCOMPLETE")
        conditions = dict(not_before=planning_fence.check(), forwarding_request=forwarding_request)
        if communication_plan is not None:
            conditions["communication_plan"] = communication_plan
    return _build_plan(store, candidate_id, workspace, inventory_path=inventory_path,
        lock=lock, actor=actor, reason=reason,
        acknowledge_before_fail=acknowledge_before_fail, before_fail_reason=before_fail_reason,
        route_conditions=conditions, route_fence=planning_fence, lab_scope=lab_scope, endpoint_probe=endpoint_probe,
        expected_forwarding_hash=expected_forwarding_hash, src_enrollment=src_enrollment, prohibit_save=prohibit_save)


def _build_plan(
    store, candidate_id, workspace, *, inventory_path, lock, actor, reason,
    acknowledge_before_fail=False, before_fail_reason="", route_conditions=None, route_fence=None, lab_scope=None, endpoint_probe=None,
    expected_forwarding_hash=None, src_enrollment=None, prohibit_save=False,
):
    """Caller supplies the held Operation lock, not an arbitrary Snapshot body.

    Fixed artifacts are immutable. A partial publication is retained for
    inspection, never overwritten or treated as a completed plan.
    """
    from .acceptance_extension import installed, require_ordinary, unavailable
    if not installed():
        require_ordinary(workspace.operation_root)
        if src_enrollment is not None:
            unavailable()
    from .cli import _resolve_overlay_plan_before
    from .capability import (
        evaluate_capability,
        load_capability_registry,
        required_overlay_capabilities,
    )
    from .qualification import pinned_running_config_bodies
    from .health.overlay import parse_overlay_running_config
    from .health.roles import load_resolved_roles
    from .health.profile import load_resolved_profiles
    from .overlay_before_eligibility import incomplete_observations
    from .health.execution_context import (
        load_health_execution_context,
        verify_source_file,
    )

    lock.assert_held()
    root = workspace.operation_root
    operation = load_operation_metadata(root)["spec"]
    if operation["lifecycle"] == "cancelled":
        fail("取り下げ済みの Operation は再計画できません。", "DESIRED_CONFLICT")
    if not root.resolve().is_relative_to(store.project.root.resolve()):
        fail("Operation は同じ Project 内に作成してください。", "DESIRED_CONFLICT")
    candidate = store.candidate(candidate_id)
    has_leaks = any(c["kind"] == "route_leaks" for c in candidate["changes"])
    if has_leaks and operation["purpose"] != "change":
        fail("ルートリーク計画には変更作業用の Before が必要です。点検結果は使用できません。", "DESIRED_INCOMPLETE")
    if has_leaks and route_conditions is None:
        fail("ルートリークの実行計画には FIB 入力と変更予約に基づく作業前確認が必要です。", "DESIRED_UNSUPPORTED")
    current = store.export()
    if candidate["document"]["metadata"]["revision"] != current["metadata"]["revision"]:
        fail(
            "希望 revision が変わりました。新しい候補で再計画してください。",
            "DESIRED_STALE",
        )
    with store.project.locked(readonly=True) as db:
        context = store._context(db)
    if (
        candidate["inventory"] != context["inventory"]
        or candidate["devices"] != context["devices"]
    ):
        fail("固定台帳が変わりました。候補を作り直してください。", "DESIRED_STALE")
    args = SimpleNamespace(
        operations_root=workspace.operations_root,
        acknowledge_before_fail=acknowledge_before_fail,
        before_fail_reason=before_fail_reason,
    )
    _, before, before_path, selection = _resolve_overlay_plan_before(
        args, workspace.change_id
    )
    coverage = None
    observed = candidate
    if has_leaks:
        from .lab_route_coverage import handoff_path, has_handoff, observed_candidate, validate_scope
        from .lab_rs_completion import PIN, RULE, review as rs_review, outage_records, write_once
        from .after_health_review import read
        if has_handoff(root):
            coverage = read(root, handoff_path(root, canonical_sha256(before)))
            if (route_fence is None or route_fence.evidence()["reservation_id"] != coverage["lease_id"]
                    or endpoint_probe is None or not isinstance(route_conditions, dict)
                    or route_conditions.get("communication_plan") is None
                    or canonical_sha256(route_conditions["communication_plan"]) != coverage["communication"]):
                fail("本体の工程予約と実測端点の引継ぎが必要です。", "DESIRED_STALE")
            validate_scope(coverage, candidate, before, store.project.root, before_path=before_path)
            checked = rs_review(coverage["scope"], store.project.inspect(),
                                outage_records(store.project.inspect(), Path(coverage["accounts_db"])),
                                before_path, now_in_timezone(workspace.timezone).isoformat(),
                                evidence_project=store.project if coverage.get("origin") == "webui-ds07" else None)
            if checked["result"] != "MATCH":
                fail("作業 Before と固定した RS の判定が一致しません。", "DESIRED_INCOMPLETE")
            rs_pin = dict(rule=RULE, change_id=workspace.change_id, scope=coverage["scope"],
                          lease_id=coverage["lease_id"], before=checked)
            observed = observed_candidate(candidate, coverage)
        from .desired_route_plan import require_fabric_coverage
        require_fabric_coverage(observed["devices"], before["hosts"])
    roles, profiles = (
        root / "health/resolved-roles.yaml",
        root / "health/resolved-profiles.yaml",
    )
    incomplete, _ = incomplete_observations(
        before,
        load_resolved_roles(roles) if roles.exists() else None,
        load_resolved_profiles(profiles) if profiles.exists() else None,
        route_snapshot_path=before_path if has_leaks else None,
    )
    if incomplete:
        fail(
            "観測対象の収集・解析が不完全です。" + " / ".join(incomplete[:8]),
            "DESIRED_INCOMPLETE",
        )
    bodies = pinned_running_config_bodies(
        before, sorted(before["hosts"]), snapshot_path=before_path
    )
    for host, body in bodies.items():
        from .config_body import extract_nxos_config, ConfigBodyError

        try:
            extract_nxos_config(body.encode("utf-8"), hostname=host)
        except ConfigBodyError as exc:
            fail(f"{host}: Before Config の本文を確認してください。{exc}", "DESIRED_INCOMPLETE")
        if before["hosts"][host].get("profiles", {}).get("nxos-overlay", {}).get(
            "config"
        ) != parse_overlay_running_config(body):
            fail(
                f"{host}: Config と固定 Snapshot が一致しません。", "DESIRED_INCOMPLETE"
            )
    from .desired_transit_origin import review as review_creation_svis
    creation_svis = review_creation_svis(store, candidate, bodies)
    if has_leaks:
        if coverage is not None:
            from .lab_route_coverage import require_baseline_isolation
            require_baseline_isolation(observed, bodies, before, before_path,
                                       communication_plan=route_conditions.get("communication_plan"))
        if not profiles.is_file():
            fail("固定したルートリーク正常性 profile が必要です。", "DESIRED_INCOMPLETE")
        resolved = load_resolved_profiles(profiles)["spec"]["resolved"]
        if (resolved["effective_sha256"] != before["profile_sha256"]
                or not any(c["id"] == "route_leak_collection_complete" for c in resolved["effective"]["spec"]["checks"])
                or not resolved["effective"]["spec"].get("convergence")):
            fail("Before と固定したルートリーク正常性条件が一致しません。", "DESIRED_INCOMPLETE")
        if not isinstance(route_conditions, dict) or set(route_conditions) not in (
            {"not_before", "forwarding_verification"}, {"not_before", "forwarding_request"},
            {"not_before", "forwarding_request", "communication_plan"},
        ):
            fail("作業開始境界・固定転送条件が必要です。", "DESIRED_INCOMPLETE")
        from .desired_auxiliary import registry
        from .desired_route_forwarding import validate
        from .desired_route_plan import compile_review
        resolution = None
        if "forwarding_request" in route_conditions:
            from .desired_route_request import resolve
            resolution = resolve(candidate, before, before_path, route_conditions["forwarding_request"],
                communication_plan=route_conditions.get("communication_plan"))
        fixed = validate(candidate, resolution["forwarding_verification"] if resolution else route_conditions["forwarding_verification"])
        if expected_forwarding_hash is not None and fixed["hash"] != expected_forwarding_hash:
            fail("作業 Before から解決した FIB 条件が計画確認時と異なります。再度確認してください。", "DESIRED_STALE")
        review = compile_review(current, observed, before, before_path, registry(store),
            not_before=route_conditions["not_before"], forwarding_verification=fixed,
            server_trunks=context.get("server_trunks"), creation_svis=creation_svis)
        if coverage:
            if "removal" in coverage:
                from .lab_route_removal import require_removal_review
                with store._read() as db:
                    require_removal_review(
                        coverage["removal"], review, db, registry(store, db),
                        route_conditions["not_before"],
                    )
            review["ds05a_coverage"] = coverage
        if route_fence is not None:
            if route_fence.check() != route_conditions["not_before"]:
                fail("作業開始境界と変更予約が一致しません。", "DESIRED_CONFLICT")
            review["planning_reservation"] = route_fence.evidence()
        if resolution:
            review["forwarding_resolution"] = resolution
        review["hash"] = canonical_sha256({k: v for k, v in review.items() if k != "hash"})
        if not review["operation_baseline"]["complete"] or review["configuration_contract"]["result"] != "PASS":
            fail("全 Fabric の依存確認・構成照合が未完了です。", "DESIRED_INCOMPLETE")
    else:
        from .desired_peer_removal import review as review_peer_links
        peer_links = review_peer_links(store, candidate, bodies, before=before, before_path=before_path)
        if peer_links and (operation["purpose"] != "change" or before.get("change_id") != workspace.change_id):
            fail("同じ撤去作業で新規収集した Before が必要です。", "DESIRED_INCOMPLETE")
        review = render_review(current, candidate, bodies, snapshot=before, peer_links=peer_links,
                               server_trunks=context.get("server_trunks"), creation_svis=creation_svis)
    if not review["devices"] or len(review["devices"]) > 50:
        fail("設定対象は 1～50 台にしてください。")
    # Preserve requirement checks for both forward and inverse operations.
    required = set()
    for side in ("before", "after"):
        spec = {"l2vnis": [], "l3vnis": []}
        for change in candidate["changes"]:
            if change["kind"] == "route_leaks":
                continue
            row = change[side]
            if row:
                spec[change["kind"]].extend(
                    effective(row, h) for h in row["targets"]["devices"]
                )
        required |= required_overlay_capabilities({"spec": spec})
    if has_leaks:
        required.update({"route_leak_policy", "route_leak_forwarding", "route_leak_rollback"})
    capability = evaluate_capability(
        load_capability_registry(), before, sorted(review["devices"]), required
    )
    collection_context = load_health_execution_context(root)
    inventory_ref = (collection_context or {}).get("spec", {}).get("inventory")
    if (
        not inventory_ref
        or collection_context["spec"].get("purpose") != "change"
        or collection_context["spec"].get("input_mode") != "collect"
    ):
        fail(
            "同じ作業で新規収集した Before と固定接続台帳が必要です。",
            "DESIRED_INCOMPLETE",
        )
    inventory = Path(
        verify_source_file(inventory_ref, inventory_path, label="inventory")
    ).read_bytes()
    if not isinstance(yaml.safe_load(inventory), dict):
        fail("固定する機器台帳の形式を確認してください。")
    if lab_scope is not None or endpoint_probe is not None:
        from .desired_result import _document
        from .lab_scope_sources import plan_evidence
        communication = review.get("forwarding_verification", {}).get("communication_plan")
        if endpoint_probe is None or communication is None:
            fail("ラボ端点の計画には通信 plan と確認用接続が必要です。", "DESIRED_INCOMPLETE")
        checkpoint = route_fence.check if route_fence is not None else lock.assert_held
        measured = endpoint_probe.verify_endpoints(communication, checkpoint)
        if measured != {k: e["binding_sha256"] for k, e in communication["endpoints"].items()}:
            fail("全試験端点の実測が必要です。", "DESIRED_INCOMPLETE")
        if coverage and coverage["endpoints"] != measured:
            fail("工程間で通信端点が変わりました。", "DESIRED_STALE")
        review["lab_measured_endpoints"] = measured
        if lab_scope is not None:
            review["lab_dependency_review"] = plan_evidence(
                scope=lab_scope, candidate=observed, review=review, snapshot=before, snapshot_path=before_path,
                health=_document(root.resolve(), before_path.parent / "health-result.json"),
                inventory_hash=inventory_ref["sha256"], bindings=endpoint_probe.bindings,
                lab_id=context["project"] + "/" + store.fabric, actor=actor, reason=reason)
        review["hash"] = canonical_sha256({k: v for k, v in review.items() if k != "hash"})
    if route_fence is not None:
        route_fence.check()
    plan_dir = root / "plan"
    if plan_dir.exists() and any(plan_dir.iterdir()):
        # Recover only a completely pinned, never-dispatched preparation. A
        # partial directory without its journal remains evidence, not a plan.
        from .approval import calculate_approval_artifact_hashes

        work = DesiredWork(store).get(str(root.resolve()))
        if (
            work is None
            or work["state"] != "prepared"
            or work["candidate"] != candidate_id
        ):
            fail(
                "計画成果物が存在します。同じ成果物を上書きできません。",
                "DESIRED_CONFLICT",
            )
        from .schema import validate_document

        plan = json.loads((plan_dir / "execution-plan.json").read_text())
        rollback = json.loads((plan_dir / "rollback-plan.json").read_text())
        validate_document(plan, kind="ExecutionPlan")
        validate_document(rollback, kind="RollbackPlan")
        if plan.get("prohibit_save", False) != prohibit_save:
            fail("保存方針が既存計画と異なります。新しい計画で確認してください。", "DESIRED_CONFLICT")
        if work["artifacts"] != calculate_approval_artifact_hashes(
            workspace, plan, rollback
        ):
            fail("再開する計画の固定成果物が変更されています。", "DESIRED_CONFLICT")
        if src_enrollment is not None:
            from .lab_src_foundation import ARTIFACT, PIN as SRC_PIN, SEGMENT_RULE
            if ARTIFACT not in work["artifacts"]:
                fail("既存計画に SRC の証跡を追加できません。新しい計画が必要です。", "DESIRED_CONFLICT")
            pin = json.loads((root / SRC_PIN).read_text())
            profile, _ = src_enrollment
            if (pin.get("vrf") != profile.get("segment", profile.get("vrf"))
                    or pin.get("withdrawal", {}).get("allocation") != profile.get("remove_allocation")
                    or (pin["rule"] == SEGMENT_RULE) != ("segment" in profile)
                    or ("routed_spine_link" in pin) != profile.get("routed_spine_link", False)
                    or pin["scope"] != profile["scope"] or pin.get("wiring") != profile.get("wiring")
                    or pin["candidate"] != profile["candidate_hash"] or pin["change_id"] != profile["change_id"]):
                fail("SRC の試験範囲が既存の計画と異なります。", "DESIRED_CONFLICT")
        if has_leaks and json.loads((plan_dir / "desired_review.json").read_text()) != review:
            fail("FIB 条件・作業 Before・依存情報が既存の計画と異なります。新しい計画で確認してください。", "DESIRED_CONFLICT")
        state = load_operation_metadata(root)["spec"]["workflow_state"]
        if state not in {
            None,
            "planned",
            "before_running",
            "before_completed",
            "plan_ready",
        }:
            fail("承認・投入開始後の計画は再作成できません。", "DESIRED_CONFLICT")
        path = [None, "planned", "before_running", "before_completed", "plan_ready"]
        for target in path[path.index(state) + 1 :]:
            transition_workflow(
                workspace, target, lock=lock, reason="desired_plan_resume"
            )
        return dict(plan=plan, rollback=rollback, work=work)
    artifacts = {}

    def write(name, value):
        if route_fence is not None:
            route_fence.check()
        path = plan_dir / (name + ".json")
        atomic_write_bytes(
            root,
            path,
            (
                json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
            ).encode(),
        )
        artifacts[name] = str(path)

    if coverage:
        write_once(root, PIN, rs_pin)
        artifacts["ds05a_rs_before"] = str((root / PIN).resolve())
    write("desired_candidate", candidate)
    write("desired_base", current)
    write(
        "desired_context",
        dict(
            project_root=str(store.project.root.resolve()),
            fabric=store.fabric,
            candidate=candidate_id,
            inventory=candidate["inventory"],
        ),
    )
    write("desired_review", review)
    write("capability", capability)
    atomic_write_bytes(root, plan_dir / "inventory.yaml", inventory)
    artifacts["inventory"] = str(plan_dir / "inventory.yaml")
    artifacts["before_snapshot"] = str(before_path)
    artifacts["before_health"] = str(before_path.parent / "health-result.json")
    artifacts["desired_collection_context"] = str(
        root / "health/execution-context.yaml"
    )
    warnings = [dict(code=w["code"], message=f"{w['hostname']}: {w['message']}") for w in review.get("warnings", [])
                if w.get("code") in {"SERVER_TRUNK_ALL_VLANS", "VERIFIED_VPC_PEER_LINK"}]
    if selection["health_result"] == "FAIL":
        acknowledgement = dict(
            actor=actor,
            reason=before_fail_reason,
            before_snapshot_sha256=source_sha256(before_path),
            candidate_hash=candidate["candidate_hash"],
        )
        write(
            "before_fail_acknowledgement",
            acknowledgement,
        )
        warnings.append(
            dict(
                code="BEFORE_FAIL_ACKNOWLEDGED",
                message="FAIL の Before を明示確認した計画です。構成照合・投入後の正常性確認は免除されません。",
                acknowledgement=acknowledgement,
            )
        )
    if capability["level"] != "APPLY_VERIFIED":
        warnings.append(
            dict(
                code="APPLY_CAPABILITY_UNVERIFIED"
                if capability["level"] == "PLAN_ONLY"
                else "APPLY_CAPABILITY_BLOCKED",
                message="機種・OS の Capability と生成 Config を確認してください。",
            )
        )
    devices, inverse = {}, {}
    for host, item in review["devices"].items():
        for direction, output in (("forward", devices), ("rollback", inverse)):
            path = plan_dir / direction / (host + ".cfg")
            atomic_write_bytes(root, path, item[direction + "_config"].encode())
            output[host] = {
                "status": "PLANNED" if item[direction + "_config"] else "NO_CHANGE",
                direction + "_config": str(path.relative_to(root)),
                direction + "_sha256": source_sha256(path),
            }
    plan = dict(
        schema_version=1,
        change_id=workspace.change_id,
        capability_level=capability["level"],
        **({"prohibit_save": True} if prohibit_save else {}),
        devices=devices,
        warnings=warnings,
        artifacts=dict(
            desired_candidate=artifacts["desired_candidate"],
            desired_context=artifacts["desired_context"],
            before_snapshot=str(before_path),
            inventory=artifacts["inventory"],
            inventory_sha256=source_sha256(artifacts["inventory"]),
            capability_evaluation=artifacts["capability"],
            approval_artifacts=artifacts,
        ),
        constraints=dict(
            serial=1,
            max_devices=50,
            requires_interactive_approval=True,
            save_after_health_check_only=True,
        ),
    )
    rollback = dict(
        schema_version=1,
        change_id=workspace.change_id,
        policy="manual",
        devices=inverse,
        ownership=dict(
            scope="operation_owned_resources_only",
            source=artifacts["desired_candidate"],
        ),
        artifacts=dict(before_snapshot=str(before_path)),
        verification=dict(
            running_config_diff="required",
            health_check="required",
            expected_difference="none",
        ),
    )
    if src_enrollment is not None:
        from .lab_src_foundation import ARTIFACT, PIN as SRC_PIN
        artifacts[ARTIFACT] = str(root.resolve() / SRC_PIN)
    # Only validated and completely written artifacts can acquire a journal.
    atomic_write_json(
        root, plan_dir / "execution-plan.json", plan, kind="ExecutionPlan"
    )
    atomic_write_json(
        root, plan_dir / "rollback-plan.json", rollback, kind="RollbackPlan"
    )
    from .approval import calculate_approval_artifact_hashes

    if src_enrollment is not None:
        from .lab_src_foundation import seal_enrollment
        seal_enrollment(workspace, store, candidate, src_enrollment)
    hashes = calculate_approval_artifact_hashes(workspace, plan, rollback)
    if route_fence is not None:
        route_fence.check()
    work = DesiredWork(store).prepare(
        candidate_id, str(root.resolve()), hashes, actor=actor, reason=reason,
        auxiliary=review.get("auxiliary_routes") if has_leaks else None,
    )
    metadata = load_operation_metadata(root)
    if metadata["spec"]["workflow_state"] is None:
        for state in ("planned", "before_running", "before_completed"):
            transition_workflow(
                workspace, state, lock=lock, reason="desired_fixed_before"
            )
    transition_workflow(
        workspace, "plan_ready", lock=lock, reason="desired_plan_pinned"
    )
    return dict(plan=plan, rollback=rollback, work=work)


def verify_prepared_artifacts(workspace, plan, hashes):
    """Compare the complete fixed artifact set to the durable planning record."""
    from .desired_store import DesiredStore

    root = workspace.operation_root.resolve()
    context_path = Path(plan["artifacts"]["desired_context"])
    if context_path.is_symlink() or not context_path.resolve().is_relative_to(root):
        fail("希望状態の参照が Operation の外にあります。", "DESIRED_CONFLICT")
    context = json.loads(context_path.read_text())
    project_root = Path(context["project_root"]).resolve()
    if not root.is_relative_to(project_root):
        fail("希望状態と Operation の Project が一致しません。", "DESIRED_CONFLICT")
    journal = DesiredWork(DesiredStore(project_root, context["fabric"]))
    work = journal.get(str(root))
    if work is None or work["candidate"] != context["candidate"] or work["artifacts"] != hashes:
        fail("希望状態の作業 journal と固定成果物が一致しません。", "DESIRED_CONFLICT")
    return journal, work


class ApplyGuard:
    """Existing serial executor boundary, with a fenced desired-state journal."""

    allowed_states = {"prepared", "published"}

    def __init__(self, workspace, plan, lock):
        from .approval import calculate_approval_artifact_hashes

        self.workspace, self.lock, self.plan = workspace, lock, plan
        self.started = False
        self.finished = False
        lock.assert_held()
        root = workspace.operation_root.resolve()
        rollback = json.loads((root / "plan/rollback-plan.json").read_text())
        hashes = calculate_approval_artifact_hashes(workspace, plan, rollback)
        self.journal, work = verify_prepared_artifacts(workspace, plan, hashes)
        self.store = self.journal.store
        self.operation = str(root)
        if work["state"] not in self.allowed_states:
            fail(
                "送信開始済み・結果不明の作業は再送できません。状態を確認してください。",
                "DESIRED_CONFLICT",
            )
        self.work = work
        self.actor = work["actor"]
        # Existing-resource edits/removals preserve reservations. New numbers,
        # addresses and placements still require explicit reservation coverage.
        state = self.store.allocation.snapshot()
        candidate = self.store.candidate(work["candidate"])
        from .desired_allocation import require_coverage

        if type(self) is ApplyGuard:
            require_coverage(self.store, state, candidate)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.started and not self.finished:
            self.finish(success=False)

    def start(self):
        self.lock.assert_held()
        if self.started:
            self.checkpoint()
            return
        if self.work["state"] == "prepared":
            # Approval, Capability, fixed inventory and same-session Config
            # precheck have already passed in execute_approved_apply.
            def verify(work):
                self.lock.assert_held()
                if (
                    load_operation_metadata(self.workspace.operation_root)["spec"][
                        "workflow_state"
                    ]
                    != "approved"
                ):
                    fail("承認済みの作業が必要です。", "DESIRED_CONFLICT")

            self.work = self.journal.publish(
                self.operation,
                self.work["token"],
                actor=self.actor,
                reason="承認済み計画の投入直前",
                verify=verify,
            )
        self.work = self.journal.advance(
            self.operation,
            self.work["token"],
            "sending",
            actor=self.actor,
            reason="送信前の記録",
            evidence={"execution_plan": self.work["artifacts"]["execution_plan"]},
        )
        self.started = True

    def checkpoint(self):
        self.lock.assert_held()
        if self.journal.get(self.operation) != self.work:
            fail(
                "作業 journal の世代が変更されました。送信を停止します。",
                "DESIRED_STALE",
            )
        if (
            self.work["state"] in {"published", "sending", "rollback_running"}
            and self.store.export()["metadata"]["revision"] != self.work["revision"]
        ):
            fail(
                "投入中に希望 revision が変更されました。送信を停止します。",
                "DESIRED_STALE",
            )

    def finish(self, *, success):
        self.lock.assert_held()
        if not self.started or self.finished:
            return
        self.work = self.journal.advance(
            self.operation,
            self.work["token"],
            "applied" if success else "unknown",
            actor=self.actor,
            reason="既存 executor の送信結果",
            evidence={"execution": "apply/execution.json", "success": success},
        )
        self.finished = True


class RollbackGuard(ApplyGuard):
    allowed_states = {"applied", "verified", "unknown", "verification_failed"}

    def start(self):
        self.lock.assert_held()
        if self.started:
            self.checkpoint()
            return
        if self.store.export()["metadata"]["revision"] != self.work["revision"]:
            fail(
                "別の希望 revision が採用されています。切り戻し範囲を再確認してください。",
                "DESIRED_STALE",
            )
        self.work = self.journal.advance(
            self.operation,
            self.work["token"],
            "rollback_running",
            actor=self.actor,
            reason="切り戻し送信前の記録",
            evidence={"rollback_plan": self.work["artifacts"]["rollback_plan"]},
        )
        self.started = True

    def finish(self, *, success):
        self.lock.assert_held()
        if not self.started or self.finished:
            return
        self.work = self.journal.advance(
            self.operation,
            self.work["token"],
            "rolled_back" if success else "rollback_unknown",
            actor=self.actor,
            reason="既存 executor の切り戻し結果",
            evidence={"execution": "rollback/execution.json", "success": success},
        )
        self.finished = True
