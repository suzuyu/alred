"""Prove that a terminated managed apply only read its approved dependencies."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re

from ..desired_result import _document
from ..desired_route_preflight import inputs
from ..health import forwarding, route_leak_adjacency, route_leak_nve
from ..operation import OperationError, load_operation_metadata
from ..runtime_locks import alive
from ..schema import canonical_sha256
from .config import WebUIError
from .console_journal import MAX_JOURNAL, MAX_LINE
from .large_files import digest_file, opened


def _bytes(path, maximum):
    with opened(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > maximum:
            raise ValueError("oversized evidence")
        data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError("evidence size changed")
        return data


def _journal_matches(path, job, expected):
    with opened(path) as stream:
        if os.fstat(stream.fileno()).st_size > MAX_JOURNAL:
            return False
        pending = None
        seen = set()
        seq = 0
        while line := stream.readline(MAX_LINE + 1):
            seq += 1
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                return False
            event = json.loads(line)
            key = (event["host"], event["command"])
            if (
                event["version"] != 1
                or event["job_id"] != job
                or event["sequence"] != seq
                or key not in expected
                or key in seen
            ):
                return False
            if pending is None and (event["type"], event["status"]) == (
                "command_started",
                "RUNNING",
            ):
                pending = key
            elif pending == key and (event["type"], event["status"]) == (
                "command_completed",
                "SUCCESS",
            ):
                seen.add(key)
                pending = None
            else:
                return False
        return bool(seen) and seen == expected and pending is None


def _read_scope_matches(review, rows):
    observed = set(review["operation_baseline"]["devices"])
    reserved = {row["hostname"] for row in rows}
    if len(reserved) != len(rows):
        return False
    if reserved == observed:
        return True
    # The signed ADC trial retains the stopped RS in the write reservation.
    # All live devices must still have a complete read-only precheck.
    coverage = review.get("ds05a_coverage")
    if not coverage:
        return False
    scope = coverage["scope"]
    return reserved == set(scope["devices"]) and observed == reserved - set(scope["outages"])


def read_only_failure(jobs, row, workspace):
    """The evidence is for withdrawal only. It never authorizes replay or apply."""
    try:
        payload = json.loads(row["payload"])
        root = workspace.operation_root
        if (
            payload["kind"] != "managed-change"
            or payload["action"] != "apply"
            or payload["change_id"] != workspace.change_id
            or payload["operation_root"] != str(workspace.operations_root)
            or row["state"] not in {"unknown", "failed"}
            or row["error"] not in {"DESIRED_INCOMPLETE", "DESIRED_STALE"}
            or not row["worker"]
            or alive(json.loads(row["worker"])) is not False
            or load_operation_metadata(root)["spec"]["workflow_state"] != "approved"
            or any(
                p.exists() or p.is_symlink()
                for p in (
                    root / "approval/execution-start.json",
                    root / "approval/execution-starts",
                    root / "rollback",
                )
            )
            or {p.name for p in (root / "apply").iterdir()} != {"dependency-prechecks"}
        ):
            return False
        folder = jobs.folder(row["id"], payload)
        attempt = folder / "attempt"
        if (
            set(p.name for p in attempt.iterdir())
            != {"dispatch.started", "attempt.json"}
            or _bytes(attempt / "dispatch.started", 32) != b"single-managed-attempt\n"
            or json.loads(_bytes(attempt / "attempt.json", 4096))
            != dict(
                schema_version=1,
                action="apply",
                change_id=workspace.change_id,
                status="NOT_STARTED",
            )
        ):
            return False
        (check,) = (root / "apply/dependency-prechecks").iterdir()
        if not re.fullmatch(r"check-[a-f0-9]{24}", check.name):
            return False
        result = json.loads(_bytes(check / "result.json", 4 * 1024**2))
        plan = _document(root, "plan/execution-plan.json")
        review = inputs(workspace, plan)
        approval = _bytes(Path(payload["approval_path"]), 4 * 1024**2)
        if hashlib.sha256(approval).hexdigest() != payload["approval_sha256"]:
            return False
        signed = json.loads(approval)
        started = datetime.fromisoformat(result["started_at"])
        completed = datetime.fromisoformat(result["completed_at"])
        if (
            not review
            or signed["change_id"] != workspace.change_id
            or signed["artifacts"]["desired_review"] != canonical_sha256(review)
            or signed["artifacts"]["execution_plan"] != canonical_sha256(plan)
            or result["version"] != 1
            or result["status"] != "FAILED"
            or result["error_code"] != row["error"]
            or result["review_sha256"] != review["hash"]
            or set(result["hosts"]) != set(review["operation_baseline"]["devices"])
            or not set(result.get("forwarding_sources", {})) <= set(result["hosts"])
            or not _read_scope_matches(review, payload["rows"])
            or started.tzinfo is None
            or completed.tzinfo is None
            or not row["created"]
            <= started.timestamp()
            <= completed.timestamp()
            <= row["updated"]
        ):
            return False
        allowed = {
            "show module",
            "show bgp l2vpn evpn summary",
            *forwarding.COMMANDS.values(),
            *route_leak_adjacency.COMMANDS.values(),
            *route_leak_nve.COMMANDS.values(),
        }
        files = {"result.json"}
        expected = set()
        for index, (host, config) in enumerate(sorted(result["hosts"].items())):
            sources = result.get("forwarding_sources", {}).get(host, {})
            if not set(sources) <= allowed:
                return False
            for command, source in [("show running-config", config), *sources.items()]:
                path = root / source["file"]
                if command == "show running-config":
                    valid_name = path.name == f"config-{index:04d}.txt"
                else:
                    valid_name = re.fullmatch(
                        rf"show-{index:04d}-[0-9]{{2}}\.txt", path.name
                    )
                if path.parent != check or path.name in files or not valid_name:
                    return False
                with opened(path) as stream:
                    if (
                        os.fstat(stream.fileno()).st_size > 64 * 1024**2
                        or "sha256:" + digest_file(stream) != source["sha256"]
                    ):
                        return False
                files.add(path.name)
                expected.add((host, command))
        return files == {p.name for p in check.iterdir()} and _journal_matches(
            folder / "events.jsonl", row["id"], expected
        )
    except (KeyError, OSError, TypeError, ValueError, OperationError, WebUIError):
        return False
