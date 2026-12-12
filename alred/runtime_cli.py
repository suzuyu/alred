"""OS-local diagnostics; no Web login or job database required."""

import json
import sys
from .runtime_locks import LockRoot, LockError


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "runtime", help="Inspect and recover cooperative runtime locks"
    )
    groups = parser.add_subparsers(required=True)
    locks = groups.add_parser("locks")
    actions = locks.add_subparsers(dest="lock_action", required=True)
    for name in ("list", "inspect", "release", "resolve"):
        p = actions.add_parser(name)
        p.add_argument("--lock-root", required=True)
        if name != "list":
            p.add_argument("--resource", required=True)
        if name in {"release", "resolve"}:
            p.add_argument("--confirmation", required=True)
            p.add_argument("--confirm-resource", required=True)
            p.add_argument("--reason", required=True)
        p.set_defaults(func=run)


def run(args):
    try:
        root = LockRoot(args.lock_root)
        if args.lock_action == "list":
            result = root.listing()
        elif args.lock_action == "inspect":
            result = root.inspect(args.resource)
        else:
            result = root.recover(
                args.resource,
                args.confirmation,
                args.confirm_resource,
                args.reason,
                resolve=args.lock_action == "resolve",
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except LockError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except OSError:
        print(
            "RUNTIME_LOCK_STORAGE: lock root の容量・権限を確認してください。",
            file=sys.stderr,
        )
        return 2
