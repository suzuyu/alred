"""Offline CLI adapter for desired-state previews and immutable candidates."""

import json
import os
from pathlib import Path
import sys

import yaml

from .desired_state import public_document, DesiredError, load, MAX_INPUT
from .desired_store import DesiredStore
from .desired_observation import observe, compare
from .project import ProjectError
from .resource_allocation import AllocationError
from .operation import OperationError, OperationLock, open_operation_workspace
from .capability import CapabilityError
from .qualification import QualificationError
from .schema import DocumentValidationError
from .runtime_locks import LockError
from .ssh_bastion import BastionError
from .clab_environment import ProbeError


def run(args):
    try:
        action = args.desired_action
        if action == "validate":
            result = load(read(args.file))
            print(json.dumps(dict(valid=True, kind=result["kind"]), ensure_ascii=False))
            return 0
        service = DesiredStore(args.project_dir, args.fabric_id)
        if action == "export":
            print(
                yaml.safe_dump(public_document(service.export()), allow_unicode=True, sort_keys=False),
                end="",
            )
            return 0
        if action == "preview":
            result = service.preview(read(args.file))
        elif action == "candidate-save":
            result = service.save_candidate(
                read(args.file),
                request_id=args.request_id,
                actor=f"cli:uid:{os.getuid()}",
                reason=args.reason,
                allocation_id=args.allocation_id,
            )
        elif action == "candidate":
            result = service.candidate(args.candidate_id)
        elif action == "reserve-placement":
            from .desired_extension import reserve

            result = reserve(
                service,
                args.candidate_id,
                actor=f"cli:uid:{os.getuid()}",
                reason=args.reason,
                roles={"owner"},
                vlan_pool_id=args.vlan_pool_id,
            )
        elif action == "config-review":
            from .desired_plan import review

            result = review(service, args.candidate_id)
        elif action == "register-auxiliary":
            from .desired_auxiliary import register

            ledger = register(
                service, args.candidate_id,
                review_hash=args.review_hash,
                route_ids=args.route_id,
                reason=args.reason,
                actor=f"cli:uid:{os.getuid()}",
                confirm_exclusive=args.confirm_exclusive,
            )
            result = dict(revision=ledger["revision"], route_ids=sorted(args.route_id))
        elif action == "plan":
            from .desired_operation import build_plan

            workspace = open_operation_workspace(args.operations_root, args.change_id)
            forwarding = None
            fence = None
            communication = None
            if args.communication_plan:
                if not args.forwarding_request:
                    raise DesiredError("DESIRED_INVALID", "--communication-plan には --forwarding-request が必要です。")
                from .desired_route_communication import validate_plan
                communication = validate_plan(yaml.safe_load(read(args.communication_plan)))
            if args.forwarding_request:
                from .schema import validate_document
                from .desired_route_work import cli_fence
                forwarding = yaml.safe_load(read(args.forwarding_request))
                validate_document(forwarding, kind="RouteLeakForwardingRequest")
                fence = cli_fence(service, service.candidate(args.candidate_id), workspace,
                    inventory_path=args.hosts, runtime_path=args.runtime_config, work_lease=args.work_lease)
            from .lab_route_probe_cli import open_probe
            scope_file = getattr(args, "lab_reference_scope", None)
            scope = yaml.safe_load(read(scope_file)) if scope_file else None
            if scope_file and (not isinstance(scope, dict) or not getattr(args, "lab_endpoint_context", None)):
                raise DesiredError("DESIRED_INVALID", "参考範囲の指定には端点照合 YAML が必要です。")
            with open_probe(args, service.project, communication) as probe, OperationLock(workspace, "desired-plan") as lock:
                result = build_plan(
                    service,
                    args.candidate_id,
                    workspace,
                    inventory_path=args.hosts,
                    lock=lock,
                    actor=f"cli:uid:{os.getuid()}",
                    reason=args.reason,
                    acknowledge_before_fail=args.acknowledge_before_fail,
                    prohibit_save=args.prohibit_save,
                    before_fail_reason=args.before_fail_reason,
                    forwarding_request=forwarding, planning_fence=fence,
                    communication_plan=communication, lab_scope=scope, endpoint_probe=probe,
                )
        elif action == "cancel-restored-routes":
            from .desired_route_cancellation import cancel
            result = cancel(service, args.candidate_id, candidate_hash=args.candidate_hash, revision=args.expected_revision,
                            actor=f"cli:uid:{os.getuid()}", reason=args.reason)
        elif action == "recover-configuration":
            from .desired_result import verify, _document

            workspace = open_operation_workspace(args.operations_root, args.change_id)
            root = workspace.operation_root.resolve()
            context = _document(root, "plan/desired_context.json")
            if (
                Path(context["project_root"]).resolve()
                != service.project.root.resolve()
                or context["fabric"] != service.fabric
            ):
                raise DesiredError(
                    "DESIRED_CONFLICT", "作業と指定 Project／Fabric が一致しません。"
                )
            with OperationLock(workspace, "desired-configuration-recovery") as lock:
                result = verify(
                    workspace,
                    _document(root, "plan/execution-plan.json"),
                    root / "health" / args.phase / "snapshot.json",
                    lock=lock,
                    recovery=True,
                    actor=f"cli:uid:{os.getuid()}",
                    reason=args.reason,
                )
        elif action == "observe":
            result = observe(service.project.root, service.fabric)
        elif action == "compare":
            result = compare(
                service.export(),
                observe(service.project.root, service.fabric),
                service.applied(),
            )
        elif action == "adoption-candidate":
            key = args.resource_key
            if args.resource_kind == "l2vnis":
                try:
                    key = int(key)
                except ValueError as exc:
                    raise DesiredError(
                        "DESIRED_INVALID", "L2VNI の資源キーは数値で指定してください。"
                    ) from exc
            result = service.adoption_candidate(
                [dict(kind=args.resource_kind, key=key)],
                request_id=args.request_id,
                actor=f"cli:uid:{os.getuid()}",
                reason=args.reason,
                source_hash=args.source_hash,
            )
        elif action == "adopt":
            result = service.adopt(
                args.candidate_id,
                candidate_hash=args.candidate_hash,
                actor=f"cli:uid:{os.getuid()}",
                reason=args.reason,
            )
        else:
            result = service.candidates(offset=args.offset, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (DesiredError, ProjectError, AllocationError, BastionError, ProbeError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (
        OperationError,
        CapabilityError,
        QualificationError,
        DocumentValidationError,
        LockError,
        yaml.YAMLError,
    ) as exc:
        print(f"{getattr(exc, 'code', 'DESIRED_INCOMPLETE')}: {exc}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError):
        print(
            "DESIRED_STORAGE: 入力・保存先の権限、容量、形式を確認してください。",
            file=sys.stderr,
        )
        return 2


def read(path):
    source = Path(path)
    with source.open("rb") as stream:
        raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise DesiredError("DESIRED_INVALID", "YAML は 32 MiB 以下にしてください。")
    return raw.decode("utf-8")


def add_parser(commands):
    parser = commands.add_parser(
        "desired",
        help="Validate and preview Overlay desired state without device access",
    )
    actions = parser.add_subparsers(dest="desired_action", required=True)
    for action in (
        "validate",
        "export",
        "preview",
        "candidate-save",
        "candidate",
        "candidates",
        "observe",
        "compare",
        "adoption-candidate",
        "adopt",
        "config-review",
        "register-auxiliary",
        "plan",
        "reserve-placement",
        "recover-configuration",
        "cancel-restored-routes",
    ):
        child = actions.add_parser(action)
        if action != "validate":
            child.add_argument("--project-dir", required=True)
            child.add_argument("--fabric-id", required=True)
        if action in {"validate", "preview", "candidate-save"}:
            child.add_argument("--file", required=True)
        if action in {"candidate-save", "adoption-candidate"}:
            child.add_argument("--request-id", required=True)
        if action in {
            "candidate-save",
            "adoption-candidate",
            "adopt",
            "register-auxiliary",
            "plan",
            "reserve-placement",
            "recover-configuration",
            "cancel-restored-routes",
        }:
            child.add_argument("--reason", required=True)
        if action == "cancel-restored-routes":
            child.add_argument("--expected-revision", type=int, required=True)
            child.add_argument("--candidate-id", required=True)
            child.add_argument("--candidate-hash", required=True)
            child.add_argument("--confirm-management", required=True, action="store_true")
        if action == "candidate-save":
            child.add_argument("--allocation-id")
        if action in {
            "candidate",
            "adopt",
            "config-review",
            "register-auxiliary",
            "plan",
            "reserve-placement",
        }:
            child.add_argument("--candidate-id", required=True)
        if action == "register-auxiliary":
            child.add_argument("--review-hash", required=True)
            child.add_argument("--route-id", required=True, action="append",
                               help="登録する経路 ID（経路ごとに指定）")
            child.add_argument("--confirm-exclusive", action="store_true", required=True,
                               help="選択した全経路がルートリーク専用であることを確認")
        if action == "reserve-placement":
            child.add_argument("--vlan-pool-id")
        if action in {"plan", "recover-configuration"}:
            child.add_argument("--operations-root", required=True)
            child.add_argument("--change-id", required=True)
        if action == "recover-configuration":
            child.add_argument("--phase", required=True, choices=("after", "rollback"))
        if action == "plan":
            child.add_argument("--hosts", required=True)
            child.add_argument("--forwarding-request", help="Route-leak destination IP and After intent YAML")
            child.add_argument("--communication-plan", help="Explicit fixed endpoint/probe plan YAML; requires --forwarding-request; planning never sends probes")
            child.add_argument("--lab-endpoint-context", help="Lab acceptance: verify server-bound Linux endpoints before plan and apply")
            child.add_argument("--lab-reference-scope", help="Optional lab BGR reference selectors and trunk boundaries YAML")
            child.add_argument("--work-lease", help="Private reservation acquired before collecting Before")
            child.add_argument("--runtime-config", help="Common runtime mapping for the entire Fabric")
            child.add_argument("--prohibit-save", action="store_true", help="計画の承認条件で設定保存を禁止する")
            child.add_argument("--acknowledge-before-fail", action="store_true")
            child.add_argument("--before-fail-reason", default="")
        if action == "adoption-candidate":
            child.add_argument(
                "--resource-kind", required=True, choices=("l2vnis", "l3vnis")
            )
            child.add_argument("--resource-key", required=True)
            child.add_argument("--source-hash", required=True)
        if action == "adopt":
            child.add_argument("--candidate-hash", required=True)
            child.add_argument(
                "--confirm-management",
                required=True,
                action="store_true",
                help="Confirm management adoption only; never connects to a device",
            )
        if action == "candidates":
            child.add_argument("--offset", type=int, default=0)
            child.add_argument("--limit", type=int, default=25)
        child.set_defaults(func=run)
