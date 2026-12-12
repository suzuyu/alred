"""Standalone CLI over the same VLAN services; never requires Web login."""

from pathlib import Path
import json

from .vlan_allocation import VlanAllocations
from .resource_allocation import fail
from .allocation_observation import observe
from .vlan_placement import associate, extension_preview
from .vlan_policy_update import update


def run(args, actor, document):
    api = VlanAllocations(args.project_dir)
    action = args.allocation_action
    if action == "vlan-policy" and not args.file:
        state = api.ledger.snapshot()
        return dict(
            revision=state["revision"],
            policy=state.get("vlan_policies", {}).get(args.fabric_id),
        )
    observed = observe(args.project_dir)
    if action == "vlan-policy":
        value = document(args.file)
        if value.get("metadata", {}).get("fabric") != args.fabric_id:
            fail("選択 Fabric の方針を指定してください。")
        if not args.reason:
            fail("--reason を指定してください。")
        if args.impact or args.confirmation_hash:
            return update(
                api,
                value,
                observed,
                actor=actor,
                reason=args.reason,
                expected_revision=args.expected_revision,
                confirm_hash=args.confirmation_hash,
            )
        if args.expected_revision is None:
            fail("--expected-revision を指定してください。")
        return api.save_policy(
            value,
            args.expected_revision,
            actor=actor,
            reason=args.reason,
            observed=observed,
        )
    if action in {"vlan-preview", "vlan-statistics"}:
        value = document(args.request)
        if value.get("kind") == "VlanAllocationRequest":
            from .vlan_request import preview

            result = preview(api, value, observed)
            return (
                result
                if action == "vlan-preview"
                else dict(statistics=result["statistics"])
            )
        if set(value) - {"request", "selection"} or not isinstance(
            value.get("request"), dict
        ):
            fail("request と selection を含む YAML を指定してください。")
        if action == "vlan-preview":
            return api.preview(
                value["request"], observed, selection=value.get("selection", {})
            )
        req = value["request"]
        if (
            not isinstance(req.get("fabric_id"), str)
            or not isinstance(req.get("targets"), list)
            or not req["targets"]
            or any(not isinstance(h, str) for h in req["targets"])
        ):
            fail("統計の request に fabric_id と対象機器 targets を指定してください。")
        return api.statistics(
            req["fabric_id"],
            req["targets"],
            observed,
            selection=value.get("selection", {}),
        )
    if action == "vlan-associate":
        selection = document(args.selection) if args.selection else {}
        return associate(
            api,
            args.fabric_id,
            args.resource_id,
            observed,
            selection=selection,
            actor=actor,
            reason=args.reason,
            expected_revision=args.expected_revision,
            confirm_hash=args.confirmation_hash,
        )
    if action == "vlan-extension":
        return extension_preview(api, args.fabric_id, args.candidate_id, observed)
    if action in {"vlan-reserve", "vlan-submit"}:
        value = document(args.candidate)
        candidate = value.get("candidate", value)
        if action == "vlan-reserve":
            return api.reserve_early(
                candidate,
                observed,
                request_id=args.request_id,
                actor=actor,
                reason=args.reason,
            )
        from .operation import open_operation_workspace
        from .vlan_submission import attach
        from .overlay_preparation_baseline import validate
        from .project import load_text

        root = Path(args.operation_dir)
        if (
            not root.is_absolute()
            or not root.resolve().is_relative_to(api.project.root)
            or any(p.is_symlink() for p in [root, *root.parents])
        ):
            fail(
                "同じ Project 内の Operation を指定してください。", "ALLOCATION_STORAGE"
            )
        ws = open_operation_workspace(root.parent, root.name)
        baseline = root / "plan/preparation-baseline.json"
        if baseline.exists():
            if baseline.is_symlink() or baseline.stat().st_size > 8 * 1024**2:
                fail("計画ファイルを確認してください。")
            desired = validate(json.loads(baseline.read_text()))["desired"]
        else:
            from .approval import build_approval_summary

            build_approval_summary(
                ws,
                plan_path=root / "plan/execution-plan.json",
                rollback_plan_path=root / "plan/rollback-plan.json",
            )
            plan = json.loads((root / "plan/execution-plan.json").read_text())
            if plan.get("desired_state") or "desired_candidate" in plan.get(
                "artifacts", {}
            ):
                from .vlan_desired_submission import attach as attach_desired
                from .desired_work import DesiredWork
                from .desired_store import DesiredStore

                work = DesiredWork(
                    DesiredStore(api.project, candidate["fabric_id"])
                ).get(str(root.resolve()))
                if not work:
                    fail("固定した希望状態候補を確認してください。")
                return attach_desired(
                    api,
                    ws,
                    candidate,
                    observed,
                    candidate_id=work["candidate"],
                    request_id=args.request_id,
                    actor=actor,
                    reason=args.reason,
                )
            source = Path(plan["artifacts"]["change_set"])
            if (
                source.is_symlink()
                or not source.resolve().is_relative_to(root)
                or source.stat().st_size > 2 * 1024**2
            ):
                fail(
                    "固定された ChangeSet の保存先を確認してください。",
                    "ALLOCATION_STORAGE",
                )
            desired = load_text(source.read_text())
        return attach(
            api,
            ws,
            candidate,
            observed,
            request_id=args.request_id,
            actor=actor,
            reason=args.reason,
            document=desired,
        )
    if action == "vlan-cancel":
        state = api.ledger.snapshot()
        entry = state.get("allocation_submissions", {}).get(args.request_id)
        if not entry:
            fail("指定の申請がありません。", "ALLOCATION_STATE")
        fn = (
            api.cancel_confirmed
            if entry["state"] == "submitted"
            else api.cancel_pending
        )
        return fn(
            args.request_id,
            observed,
            expected_revision=args.expected_revision,
            actor=actor,
            reason=args.reason,
            is_admin=True,
        )


def add_parsers(actions, runner):
    for action in (
        "vlan-policy",
        "vlan-preview",
        "vlan-statistics",
        "vlan-associate",
        "vlan-extension",
        "vlan-reserve",
        "vlan-submit",
        "vlan-cancel",
    ):
        p = actions.add_parser(
            action, help="VLAN policy / allocation workflow without device access"
        )
        p.add_argument("--project-dir", required=True)
        if action in {"vlan-policy", "vlan-associate", "vlan-extension"}:
            p.add_argument("--fabric-id", required=True)
        if action == "vlan-policy":
            p.add_argument("--file")
            p.add_argument("--impact", action="store_true")
        if action in {"vlan-policy", "vlan-associate", "vlan-cancel"}:
            p.add_argument(
                "--expected-revision", type=int, required=action == "vlan-cancel"
            )
        if action in {"vlan-policy", "vlan-associate"}:
            p.add_argument("--confirmation-hash")
        if action in {"vlan-preview", "vlan-statistics"}:
            p.add_argument("--request", required=True)
        if action == "vlan-associate":
            p.add_argument("--resource-id", required=True)
            p.add_argument("--selection")
        if action == "vlan-extension":
            p.add_argument("--candidate-id", required=True)
        if action in {"vlan-reserve", "vlan-submit"}:
            p.add_argument("--candidate", required=True)
        if action == "vlan-submit":
            p.add_argument("--operation-dir", required=True)
        if action in {"vlan-reserve", "vlan-submit", "vlan-cancel"}:
            p.add_argument("--request-id", required=True)
        if action not in {"vlan-preview", "vlan-statistics", "vlan-extension"}:
            p.add_argument("--reason", required=action != "vlan-policy")
        p.set_defaults(func=runner)
