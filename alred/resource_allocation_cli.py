"""CLI adapter for Project allocation policies and reservations."""
import json
import os
from pathlib import Path
import sys

from .project import ProjectError, load_text
from .operation import OperationError
from .collection_catalog import CatalogError
from .resource_allocation import ResourceAllocation, AllocationError, pool_settings
from .desired_state import DesiredError


def _document(path):
    source = Path(path)
    if source.stat().st_size > 2 * 1024**2:
        raise AllocationError("ALLOCATION_INVALID", "入力は 2 MiB 以下にしてください。")
    value = load_text(source.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise AllocationError("ALLOCATION_INVALID", "YAML／JSON object を指定してください。")
    return value


def run(args):
    try:
        service = ResourceAllocation(args.project_dir)
        actor = f"cli:uid:{os.getuid()}" if hasattr(os, "getuid") else "cli:local"
        action = args.allocation_action
        if action.startswith("vlan-"):
            from .vlan_cli import run as vlan_run
            result = vlan_run(args, actor, _document)
        elif action == "status":
            result = service.snapshot()
            if args.include_observed:
                from .allocation_observation import observe
                result["observed"] = observe(args.project_dir)
        elif action in {"settings", "address-space", "vrf-settings"}:
            if args.file:
                if args.expected_revision is None or not args.reason:
                    raise AllocationError("ALLOCATION_INVALID", "設定保存には --expected-revision と --reason を指定してください。")
                from .allocation_observation import observe
                try:
                    observed = observe(args.project_dir)
                except (ProjectError, CatalogError):
                    # An unpublished Project can prepare pools; destructive pool
                    # changes remain forbidden without complete observation.
                    observed = None
                if action == "address-space":
                    result = service.save_address_space(args.space_id, _document(args.file), args.expected_revision,
                                                        actor=actor, reason=args.reason, observed=observed)
                else:
                    save = service.save_vrf if action == "vrf-settings" else service.save_settings
                    result = save(args.fabric_id, _document(args.file), args.expected_revision,
                                                   actor=actor, reason=args.reason, observed=observed if observed and observed.get("complete") else None)
            else:
                if args.expected_revision is not None or args.reason:
                    raise AllocationError("ALLOCATION_INVALID", "--expected-revision と --reason は設定保存時に指定してください。")
                state = service.snapshot()
                if action == "address-space":
                    result = {"revision": state["revision"], "address_space_id": args.space_id,
                              "settings": state["address_spaces"].get(args.space_id)}
                else:
                    result = {"revision": state["revision"], "fabric_id": args.fabric_id,
                              "settings": pool_settings(state["settings"].get(args.fabric_id, {}))}
        elif action in {"preview", "reserve"}:
            from .allocation_observation import observe
            observed = observe(args.project_dir)
            request = _document(args.request)
            if action == "preview":
                result = service.preview(request, observed, roles=["owner"])
            else:
                result = service.reserve(request, observed, args.expected_revision, args.candidate_hash,
                                         actor=actor, reason=args.reason, roles=["owner"])
        elif action == "cancel-plan":
            from .allocation_overlay import cancel_plan
            result = cancel_plan(args.project_dir, args.reservation_id, args.expected_revision,
                                 actor=actor, is_admin=True, reason=args.reason)
        elif action == "release":
            # CLI requires OS ownership of the Project; a supplied --actor cannot
            # impersonate a Web account. There is deliberately no --actor option.
            if args.cancel_restored_l2 or args.cancel_restored_l3:
                from .desired_compensation import cancel_restored_l2, cancel_restored_l3

                cancel = cancel_restored_l3 if args.cancel_restored_l3 else cancel_restored_l2
                result = cancel(service, args.reservation_id, args.expected_revision, actor=actor, is_admin=True, reason=args.reason)
            elif args.confirm_verified_removal:
                from .desired_release import release_removed

                result = release_removed(service, args.reservation_id, args.expected_revision, actor=actor, is_admin=True, reason=args.reason)
            else:
                result = service.release(args.reservation_id, args.expected_revision, actor=actor, is_admin=True, reason=args.reason)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (AllocationError, ProjectError, CatalogError, OperationError, DesiredError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError):
        print("ALLOCATION_STORAGE: 入力・保存先の形式、権限、容量を確認してください。", file=sys.stderr)
        return 2


def add_parser(commands):
    parser = commands.add_parser("allocations", help="Manage Project IP/VNI/VLAN pools and reservations without device access")
    actions = parser.add_subparsers(dest="allocation_action", required=True)
    from .vlan_cli import add_parsers
    add_parsers(actions, run)
    for action in ("status", "settings", "address-space", "vrf-settings", "preview", "reserve", "cancel-plan", "release"):
        help_text = {"settings": "Manage VNI/IP pools; VLAN settings use vlan-policy",
                     "preview": "Preview L3VNI only (count: 0); L2 uses vlan-preview",
                     "reserve": "Reserve L3VNI only; L2 uses vlan-reserve or vlan-submit"}.get(action)
        child = actions.add_parser(action, help=help_text)
        child.add_argument("--project-dir", required=True)
        if action == "status":
            child.add_argument("--include-observed", action="store_true", help="Include saved Config IP/VNI/VLAN observations; never connect to devices")
        if action in {"settings", "address-space", "vrf-settings"}:
            child.add_argument("--fabric-id" if action != "address-space" else "--space-id", required=True)
            child.add_argument("--file", help="Pool policy YAML/JSON; omit to read")
            child.add_argument("--expected-revision", type=int)
            child.add_argument("--reason")
        if action in {"preview", "reserve"}:
            child.add_argument("--request", required=True, help="Allocation request YAML/JSON")
        if action in {"reserve", "release", "cancel-plan"}:
            child.add_argument("--expected-revision", required=True, type=int)
            child.add_argument("--reason", required=True)
        if action == "reserve":
            child.add_argument("--candidate-hash", required=True)
        if action in {"release", "cancel-plan"}:
            child.add_argument("--reservation-id", required=True)
        if action == "release":
            release_mode = child.add_mutually_exclusive_group()
            release_mode.add_argument("--confirm-verified-removal", action="store_true")
            release_mode.add_argument("--cancel-restored-l3", action="store_true", help="切り戻し検証済みの新規 VRF／L3VNI の希望配置を取り消し、割当を解放")
            release_mode.add_argument("--cancel-restored-l2", action="store_true", help="切り戻し検証済みの新規 L2 の希望配置を取り消し、割当を解放")
        child.set_defaults(func=run)
