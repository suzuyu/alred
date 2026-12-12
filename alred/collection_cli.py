"""Explicit offline CLI access to Project collection catalog and Config Git."""

import json
from pathlib import Path
import sys

from .collection_catalog import CatalogError
from .config_body import ConfigBodyError
from .config_git import ConfigGit
from .collection_publication import publish, saved_status
from .project import ProjectError
from .project_collections import ProjectCollections, parse_manifest
from .runtime_locks import LockError


def run(args):
    try:
        service = ProjectCollections(args.project_dir)
        if args.collection_action == "rebuild":
            result = dict(records=service.catalog.rebuild())
        elif args.collection_action == "sync":
            path = Path(args.manifest)
            with path.open("rb") as stream:
                raw = stream.read(16 * 1024**2 + 1)
            if len(raw) > 16 * 1024**2:
                raise CatalogError(
                    "COLLECTION_INDEX_INVALID", "Manifest が 16 MiB を超えています。"
                )
            result = publish(
                service,
                parse_manifest(raw),
                raw_root=args.raw_root,
                source_store_id=args.source_store_id,
                target_hosts=args.target_host,
            )
        elif args.collection_action == "history":
            from .config_history import history

            result = dict(
                hostname=args.target_host,
                records=history(
                    service, args.target_host, kind=args.kind, limit=args.limit
                ),
            )
        elif args.collection_action == "diff":
            from .config_history import compare

            result = compare(
                service,
                args.target_host,
                args.before_record,
                args.after_record,
                mode=args.config_content,
                kind=args.kind,
                command_id=args.command_id,
            )
        elif args.collection_action == "publish-config":
            record = service.latest(args.target_host)
            if record is None:
                raise CatalogError(
                    "COLLECTION_INDEX_INVALID",
                    "成功した Config が未登録です。先に sync してください。",
                )
            result = ConfigGit(service.catalog).publish(
                record["id"], mode=args.config_content
            )
        else:
            targets = args.target_host or sorted(service.registry["bindings"])
            result = dict(
                project_id=service.state["project"]["id"],
                scope_id=service.catalog.scope_id,
                hosts={
                    host: {
                        kind: service.latest(host, kind) for kind in ("config", "log")
                    }
                    for host in targets
                },
                saved_status=saved_status(service, targets),
                status_content_verified=False,
                unresolved=service.registry["unresolved"],
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (CatalogError, ProjectError, ConfigBodyError, LockError) as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    except (OSError, UnicodeError, json.JSONDecodeError):
        print(
            "COLLECTION_INDEX_INPUT: 入力 file の形式・path・権限を確認してください。",
            file=sys.stderr,
        )
        raise SystemExit(2) from None


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "collection-index",
        help="Manage a Project collection catalog without device access",
    )
    commands = parser.add_subparsers(dest="collection_action", required=True)
    for action in ("status", "sync", "rebuild", "publish-config", "history", "diff"):
        command = commands.add_parser(action)
        command.add_argument("--project-dir", required=True)
        if action in ("status", "sync"):
            command.add_argument(
                "--target-host", action="append", required=action == "sync"
            )
        if action == "sync":
            command.add_argument("--manifest", required=True)
            command.add_argument("--raw-root", required=True)
            command.add_argument("--source-store-id", required=True)
        if action == "history":
            command.add_argument("--target-host", required=True)
            command.add_argument("--kind", choices=["config", "log"], default="config")
            command.add_argument("--limit", type=int, default=50)
        if action == "diff":
            command.add_argument("--command-id")
            command.add_argument("--kind", choices=["config", "log"], default="config")
            command.add_argument("--before-record", required=True)
            command.add_argument("--after-record", required=True)
        if action in {"publish-config", "diff"}:
            command.add_argument("--target-host", required=True)
            command.add_argument(
                "--config-content",
                "--content",
                choices=["sanitized", "verbatim"],
                default="sanitized",
            )
        command.set_defaults(func=run)
