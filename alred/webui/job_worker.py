"""Allowlisted offline worker and local supervisor; no shell command execution."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
import threading

from .config import WebUIError, private_directory
from .store import Store
from .iam import IAM
from .jobs import Jobs, ACTIVE
from .audit_usage import require_capacity
from ..runtime_locks import LockRoot, LockError, identity, alive
from ..inventory_export import render_export, write_export
from ..operation import OperationError
from ..approval import ApprovalError
from ..qualification import QualificationError
from ..desired_state import DesiredError
from ..project import ProjectError
from ..route_diff.domain import RouteInputError
from ..route_diff.cli import RouteCLIError
from ..schema import DocumentValidationError, UnsupportedSchemaError
from ..transcript_prefix import TranscriptPrefixError
from ..health.profile import ProfileResolutionError
from ..collection_control import CollectionStopped
from ..collection_catalog import CatalogError
from ..config_body import ConfigBodyError
from ..evpn_diagram import EVPNDiagramError
from ..cli import TopologyDiagramError
from ..portable_evidence import EvidencePackageError
from ..lab_transform import LabTransformError
from ..clab_environment import ProbeError
from ..clab_servers import ServerError
from ..backup_crypto import BackupCryptoError
from ..backup_snapshot import BackupSnapshotError


class Cancelled(Exception):
    pass


class Stopped(Exception):
    pass


def checkpoint(jobs, ident, claim, *, start=False, on_activity=None):
    with jobs.store.transaction() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if not row or row["claim_hash"] != hashlib.sha256(claim.encode()).hexdigest():
            raise Stopped()
        if row["state"] not in {"running", "cancel_requested"}:
            raise Stopped()
        if alive(json.loads(row["manager"])) is not True:
            raise Stopped()
        if row["state"] == "cancel_requested":
            jobs.transition(db, row, "unknown" if json.loads(row["payload"]).get("mutation") else "cancelled", error="mutation_stopped_review_required" if json.loads(row["payload"]).get("mutation") else None)
            return None
        if not jobs.eligible(db, row):
            jobs.transition(db, row, "unknown" if json.loads(row["payload"]).get("mutation") else "failed", error="permission_changed")
            return None
        if start:
            if row["worker"]:
                raise Stopped()
            db.execute(
                "UPDATE jobs SET worker=? WHERE id=?", (json.dumps(identity()), ident)
            )
        elif json.loads(row["worker"] or "null") != identity():
            raise Stopped()
        if on_activity is not None:
            on_activity(db)
        record = dict(row)
        if start:
            from .exception_evidence import eligible_job
            if eligible_job(json.loads(row["payload"])):
                from .exception_application import frozen
                record["check_rules"] = frozen(jobs, db, row["project"], time.time())
        return record


def active_image_worker(jobs, db, ident, claim):
    """Use the same authorization checks for progress and registry commit."""
    row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
    if (not row or row["claim_hash"] != hashlib.sha256(claim.encode()).hexdigest()
            or json.loads(row["worker"] or "null") != identity()
            or alive(json.loads(row["manager"])) is not True):
        raise Stopped()
    return row["state"] == "running" and jobs.eligible(db, row)


def image_checkpoint(jobs, ident, claim, *, wait=300):
    """Recheck an active image worker without competing for the SQLite writer."""
    deadline = time.monotonic() + wait
    delay = 0.2
    while True:
        try:
            with jobs.store.read_snapshot() as db:
                if active_image_worker(jobs, db, ident, claim):
                    return
            break
        except sqlite3.OperationalError as exc:
            if time.monotonic() >= deadline or (getattr(exc, "sqlite_errorcode", 0) & 255) not in (
                sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
            ):
                raise
            time.sleep(delay)
            delay = min(5, delay * 2)
    # Cancellation and loss of access require a fresh check under the writer.
    if checkpoint(jobs, ident, claim) is None:
        raise Cancelled()


def run_worker(jobs, ident, claim, credentials=None, *, runtime_source=None, on_activity=None):
    lease = None
    finish_timeout = 5
    progress = None
    journal = None
    publish_answer = None
    worker_kind = None
    try:
        row = checkpoint(jobs, ident, claim, start=True)
        if row is None:
            return 0
        require_capacity(jobs.store, additional_bytes=64 * 1024**2)
        payload = json.loads(row["payload"])
        worker_kind = payload.get("kind")
        lease_root = jobs.store.state / 'backup-plans/.job-locks' if payload.get('kind') == 'backup-create' else jobs.lock_path
        lease = LockRoot(lease_root).acquire(
            ["output:job:" + ident], "offline-analysis" if payload.get("kind") else "inventory-export"
        )
        private_directory(jobs.root)
        folder = jobs.folder(ident, payload)
        if payload.get("input_source")=="device":
            # A change may run before the first collection. mkdir(parents=True)
            # only applies 0700 to the leaf and can leave operations/webui at 0755.
            private_directory(folder.parent)
        private_directory(folder)
        offline = payload.get("kind") in {"route-diff", "health-snapshot"}
        if payload.get("kind") == "ai-turn":
            from .ai_turns import execute
            def ai_check():
                if checkpoint(jobs, ident, claim, on_activity=on_activity) is None:
                    raise Cancelled()
            publish_answer = execute(jobs, ident, ai_check)
            result, data = {}, None
        elif payload.get('kind') == 'overlay-auto':
            from .overlay_auto import execute
            if runtime_source is not None:
                from ..runtime_config import load_runtime_config
                runtime = load_runtime_config(runtime_source)
                if runtime.root != jobs.lock_path:
                    raise LockError("RUNTIME_CONFIG_INVALID", "自動実行の共通 lock root が変わりました。")
                jobs.runtime = runtime
            def auto_check():
                if checkpoint(jobs,ident,claim) is None: raise Cancelled()
                require_capacity(jobs.store,additional_bytes=8*1024**2)
            credentials=credentials or jobs.credentials.take(ident)
            result,data=execute(jobs,folder,payload,auto_check,credentials)
        elif payload.get('kind') == 'backup-create':
            from .backups import execute
            credentials = credentials or jobs.credentials.take(ident)
            result, data = execute(jobs, folder, payload, claim, credentials)
        elif payload.get('kind') == 'clab-image-register':
            from .clab_images import execute
            finish_timeout = 60
            image_check_at = 0.0
            def image_check(force=False):
                nonlocal image_check_at
                now = time.monotonic()
                if not force and now < image_check_at:
                    return
                image_check_at = now + 0.25
                image_checkpoint(jobs, ident, claim, wait=900 if payload.get('local_image') else 300)
                require_capacity(jobs.store, additional_bytes=8 * 1024**2)
            image_check.force = lambda: image_check(True)
            result, data = execute(
                jobs, folder, payload, image_check,
                authorized=lambda db: active_image_worker(jobs, db, ident, claim),
            )
        elif payload.get("kind") in {"clab-image-load", "clab-image-load-observe", "clab-image-load-preview"}:
            if payload["kind"] == "clab-image-load-preview":
                from .clab_image_previews import execute
            else:
                from .clab_image_installs import execute

            def image_load_check():
                # Retry only the active claim read, never the transfer or Docker load.
                image_checkpoint(jobs, ident, claim, wait=15)
                require_capacity(jobs.store, additional_bytes=8 * 1024**2)

            credentials = credentials or jobs.credentials.take(ident)
            result, data = execute(jobs, folder, payload, image_load_check, credentials)
        elif payload.get('kind') in {'clab-server-probe', 'clab-server-setup'}:
            from .clab_servers import execute_probe
            finish_timeout = 60
            def probe_check():
                # The same live claim and IAM checks as image registration.
                # Only the read may be retried, never the SSH action.
                image_checkpoint(jobs, ident, claim, wait=15)
                require_capacity(jobs.store, additional_bytes=8 * 1024**2)
            result, data = execute_probe(jobs, folder, payload, probe_check, credentials)
        elif payload.get("cli_import"):
            from .cli_health_results import execute
            def import_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, import_check)
        elif payload.get("kind") == "collection-export":
            from .collection_exports import execute
            def export_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=2 * 1024**2)
            result, data = execute(folder, payload, export_check)
        elif payload.get("kind") == "overlay-plan":
            from .overlay_plans import execute, managed_directory
            working = folder if payload.get("preparation_input") else managed_directory(folder, payload)
            require_capacity(jobs.store, path=working, additional_bytes=payload["source_bytes"] * 3 + 64 * 1024**2)
            def plan_check():
                from .inspection_maintenance import require_overlay
                from .project_inventory import ProjectInventory
                with jobs.store.transaction() as db:
                    require_overlay(ProjectInventory(jobs.iam, jobs), db, payload)
                if checkpoint(jobs, ident, claim, on_activity=on_activity) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
                require_capacity(jobs.store, path=working, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, plan_check)
        elif payload.get("kind") in {"managed-change", "managed-health"}:
            if payload["kind"] == "managed-health":
                from .managed_health import execute_job as execute
            else:
                from .managed_changes import execute
            from .device_execution import secret_execution
            from .console_journal import ConsoleJournal
            from .device_collection import verify_inputs
            def managed_check():
                if checkpoint(jobs, ident, claim, on_activity=on_activity) is None:
                    raise Stopped()
                verify_inputs(payload, probe_runtime=False)
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
                require_capacity(jobs.store, path=payload["operation_root"], additional_bytes=8 * 1024**2)
            credentials = credentials or jobs.credentials.take(ident)
            with secret_execution(credentials):
                journal = ConsoleJournal(folder, ident, [r['hostname'] for r in payload['rows']],
                    secrets=[v for k,v in (credentials or {}).items() if k != 'username' and v],
                    capacity=lambda: require_capacity(jobs.store,path=folder,additional_bytes=1024**2))
                try:
                    result, data = execute(jobs, folder, payload, managed_check, journal, credentials)
                finally:
                    journal.close()
            from ..managed_attempt import SUCCESS as MANAGED_SUCCESS
            if payload["kind"] == "managed-change" and result["managed"]["status"] not in MANAGED_SUCCESS:
                with jobs.store.transaction() as db:
                    current = db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
                    jobs.transition(db,current,'unknown',result=result,error='mutation_partial_review_required')
                lease.release()
                return 2
        elif payload.get("kind") == "direct-change":
            from .direct_changes import execute
            from .device_execution import secret_execution
            from .console_journal import ConsoleJournal
            from .device_collection import verify_inputs
            from .offline_analysis import publish
            def mutation_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Stopped()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
                verify_inputs(payload, probe_runtime=False)
            credentials = credentials or jobs.credentials.take(ident)
            with secret_execution(credentials):
                journal = ConsoleJournal(folder, ident, [r['hostname'] for r in payload['rows']],
                    secrets=[v for k,v in (credentials or {}).items() if k != 'username' and v],
                    capacity=lambda: require_capacity(jobs.store,path=folder,additional_bytes=1024**2))
                try:
                    direct = execute(jobs, folder, payload, mutation_check, journal, credentials)
                finally:
                    journal.close()
            result, data = publish(folder, payload, mutation_check, 'attempt/execution.json', direct.get('cli', ''), dict(direct=direct))
            if direct['status'] not in {'SUCCESS', 'WARN'}:
                with jobs.store.transaction() as db:
                    current = db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
                    jobs.transition(db,current,'unknown',result=result,error='mutation_partial_review_required')
                lease.release()
                return 2
        elif payload.get('kind') == 'lab-transfer':
            from .lab_transfers import execute
            transfer_check_at = 0.0
            def transfer_check(force=False):
                nonlocal transfer_check_at
                now = time.monotonic()
                if not force and now < transfer_check_at:
                    return
                transfer_check_at = now + 0.25
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=1024**2)
            transfer_check(True)
            credentials = credentials or jobs.credentials.take(ident)
            result, data = execute(jobs, folder, payload, transfer_check, credentials)
            transfer_check(True)
        elif payload.get('kind') in {'lab-project-plan', 'lab-endpoint-generation'}:
            if payload['kind'] == 'lab-endpoint-generation':
                from .lab_endpoint_jobs import execute
            else:
                from .lab_projects import execute
            def lab_check():
                profile = payload.get("profile_check")
                if profile:
                    from ..lab_capability import stamp
                    from .lab_projects import fail as fail_profile
                    with jobs.store.read_snapshot() as db:
                        if stamp(db, payload["project"], profile["image"]) != profile["stamp"]:
                            fail_profile("受付後に Image 互換性が変わりました。再確認してください。")
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=Path(payload['project_root']), additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, lab_check)
        elif payload.get("kind") == "evidence-import":
            from .evidence_imports import execute
            def import_evidence_check():
                if checkpoint(jobs,ident,claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store,path=folder,additional_bytes=8*1024**2)
            result,data=execute(folder,payload,import_evidence_check)
        elif payload.get("kind") in {"topology-generate", "location-plan"}:
            if payload["kind"] == "location-plan":
                from .location_plans import execute
            else:
                from .topology_generation import execute
            require_capacity(jobs.store, path=folder, additional_bytes=payload["source_bytes"] * 4 + 64 * 1024**2)
            def topology_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, topology_check)
        elif payload.get("kind") == "support-create":
            from .support_packages import execute
            def support_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, support_check)
        elif payload.get("kind") == "evidence-create":
            from .evidence_packages import execute
            def evidence_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, evidence_check)
        elif payload.get("kind") == "overlay-diagnostics":
            if payload.get("convergence"):
                from .overlay_convergence import execute
            else:
                from .overlay_diagnostics import execute
            def diagnostic_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, diagnostic_check)
        elif payload.get("kind") == "saved-logging":
            from .log_diagnostics import execute
            def logging_check():
                if checkpoint(jobs, ident, claim) is None:
                    raise Cancelled()
                require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
            result, data = execute(folder, payload, logging_check)
        elif offline:
            from .offline_analysis import execute
            last_check = [0.0]
            def check(*, archive=False):
                # ZIP creation controls its own polling and forces a final check.
                if not archive and payload.get("input_source") != "device" and time.monotonic() - last_check[0] < 0.25:
                    return
                last_check[0] = time.monotonic()
                try:
                    if checkpoint(jobs, ident, claim, on_activity=on_activity) is None:
                        raise Cancelled()
                    if not archive:
                        require_capacity(jobs.store, path=folder, additional_bytes=8 * 1024**2)
                    if payload.get("input_source") == "device":
                        from .device_collection import verify_inputs
                        verify_inputs(payload, probe_runtime=False)
                        if getattr(check, "reservation_capability", None):
                            from ..runtime_reservations import Reservations
                            from ..runtime_locks import LockRoot, LockError
                            try:
                                Reservations(LockRoot(payload["runtime_document"]["locks"]["root"])).check(check.reservation_capability)
                            except LockError as exc:
                                raise CollectionStopped(exc.code) from None
                except (Cancelled, Stopped, WebUIError) as exc:
                    if payload.get("input_source") == "device":
                        raise CollectionStopped(getattr(exc, "code", "collection_stopped")) from None
                    raise
            check.archive = lambda: check(archive=True)
            if payload.get("input_source") == "device":
                credentials = credentials or jobs.credentials.take(ident)
                from .device_execution import secret_execution
                with secret_execution(credentials):
                    if payload.get("access_key"):
                        with jobs.store.transaction() as db:
                            mode = db.execute("SELECT value FROM metadata WHERE key=?", (payload["access_key"],)).fetchone()
                            if mode and mode[0] == "write":
                                from .direct_changes import reservation
                                saved = reservation(db, payload["access_key"])
                                if payload.get("overlay_work") and payload.get("work_reservation_id") != saved["id"]:
                                    raise CollectionStopped("RUNTIME_RESERVATION_EXPIRED")
                                check.reservation_capability = saved["capability"]
                    from .collection_progress import CollectionProgress
                    progress = CollectionProgress(jobs.store.state, ident, payload["rows"])
                    check.event = progress.event
                    from .console_journal import ConsoleJournal
                    journal = ConsoleJournal(folder, ident, [r['hostname'] for r in payload['rows']],
                        secrets=[v for k,v in (credentials or {}).items() if k != 'username' and v],
                        capacity=lambda: require_capacity(jobs.store, path=folder, additional_bytes=1024**2))
                    check.console = journal.append
                    original_event = check.event
                    def collection_event(*args, **kwargs):
                        if getattr(check, "reservation_capability", None) and kwargs.get("command"):
                            from ..runtime_reservations import Reservations
                            from ..runtime_locks import LockRoot, LockError
                            try:
                                Reservations(LockRoot(payload["runtime_document"]["locks"]["root"])).check(check.reservation_capability, activity=True)
                            except LockError as exc:
                                raise CollectionStopped(exc.code) from None
                        return original_event(*args, **kwargs)
                    check.event = collection_event
                    try:
                        result, data = execute(folder, payload, check, credentials)
                    finally:
                        if journal:
                            journal.close()
                        if progress:
                            progress.close()
            else:
                result, data = execute(folder, payload, check)
        else:
            result, data = render_export(
                payload["state"], payload["rows"], "zip",
                definitions_hash=payload["definitions_hash"],
            )
            if result["sha256"] != payload["expected_sha256"]:
                raise WebUIError("WEBUI_JOB_RESULT", "固定入力と生成物が一致しません。", 409)
        if progress:
            progress.event(phase="publishing")
        if payload.get("kind") == "clab-image-register":
            image_checkpoint(jobs, ident, claim, wait=900 if payload.get('local_image') else 300)
        elif payload.get("kind") in {"clab-server-probe","clab-server-setup"}:
            image_checkpoint(jobs, ident, claim, wait=15)
        elif checkpoint(jobs, ident, claim) is None:
            lease.release()
            return 0
        if data is not None:
            write_export(folder / ("result.zip" if offline else "hosts.zip"), data)
        # Persist directory entries before the database advertises a durable result.
        for directory in (folder, jobs.root, jobs.store.state):
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if "check_rules" in row:
            from .exception_application import evaluate as evaluate_rules, publish as publish_rules
            assessments = evaluate_rules(jobs, row, payload, folder, result)
        # A completed file is not published until authorization/cancel is checked atomically.
        with jobs.store.transaction(timeout=finish_timeout) as db:
            current = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            if (
                current["state"] not in {"running", "cancel_requested"}
                or current["claim_hash"] != row["claim_hash"]
                or alive(json.loads(current["manager"])) is not True
            ):
                raise Stopped()
            if current["state"] == "cancel_requested":
                jobs.transition(db, current, "unknown" if payload.get("mutation") else "cancelled", error="mutation_stopped_review_required" if payload.get("mutation") else None)
            elif not jobs.eligible(db, current):
                jobs.transition(db, current, "unknown" if payload.get("mutation") else "failed", error="permission_changed")
            else:
                if "check_rules" in row:
                    publish_rules(jobs, db, row, payload, result, assessments)
                if publish_answer is not None:
                    publish_answer(db)
                jobs.transition(db, current, "succeeded", result=result)
        lease.release()
        return 0
    except CollectionStopped as exc:
        with jobs.store.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            if row and row['state'] in ACTIVE:
                jobs.transition(db, row, 'cancelled' if row['state'] == 'cancel_requested' or str(exc) == 'WEBUI_BACKUP_CANCELLED' else 'failed', error=str(exc))
        if lease:
            lease.release()
        return 2
    except Cancelled:
        if lease:
            lease.release()
        return 0
    except Stopped:
        # No auto-unlock when the supervisor/claim changed; preserve evidence.
        with jobs.store.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            if (
                row
                and row["state"] in ACTIVE
                and row["claim_hash"] == hashlib.sha256(claim.encode()).hexdigest()
            ):
                jobs.transition(
                    db, row, "unknown", error="worker_ownership_unconfirmed"
                )
        return 2
    except (ServerError, BackupCryptoError, BackupSnapshotError, ProbeError, LabTransformError, EvidencePackageError, EVPNDiagramError, TopologyDiagramError, CatalogError, ConfigBodyError, WebUIError, ProjectError, OperationError, ApprovalError, QualificationError, DesiredError, LockError, OSError, sqlite3.OperationalError, RouteInputError, RouteCLIError, DocumentValidationError, UnsupportedSchemaError, TranscriptPrefixError, ProfileResolutionError) as exc:
        if isinstance(exc, sqlite3.OperationalError):
            # Unknown SQL errors (such as an invalid query) are programming
            # failures, not transient storage conditions.
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if code not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_FULL,
                            sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN}:
                raise
        from .storage_error import image_worker_diagnostic
        input_not_saved = False
        if worker_kind in {"clab-image-load", "clab-image-load-observe"}:
            from .clab_image_installs import ImageInputSaveError
            input_not_saved = isinstance(exc, ImageInputSaveError)
        image_worker_diagnostic(worker_kind, exc.__cause__ if input_not_saved else exc)
        from ..lab_image_preflight import ImageUnavailable
        from ..clab_operator import OperatorError
        from ..clab_smoke import SmokeError
        from ..location_guard import LocationConfigError
        from ..desired_route_preflight import RouteDependencyPrecheckError
        from .managed_preflight import ManagedPreflightError
        from .rollback_publication import RollbackPublicationError
        smoke_not_started = isinstance(exc, SmokeError) and exc.code == "CLAB_SMOKE_NOT_STARTED"
        location_not_started = isinstance(exc, LocationConfigError) and exc.mutation_not_started
        managed_not_started = isinstance(exc, (ManagedPreflightError, RouteDependencyPrecheckError))
        with jobs.store.transaction(timeout=finish_timeout) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            if (
                row
                and row["state"] in ACTIVE
                and row["claim_hash"] == hashlib.sha256(claim.encode()).hexdigest()
            ):
                if json.loads(row["payload"]).get("kind") == "ai-turn":
                    from .ai_provider import InvalidDecision

                    if isinstance(exc, InvalidDecision):
                        db.execute(
                            "UPDATE ai_activity SET detail=json_set(detail,'$.invalid_decision',?) WHERE id=?",
                            (exc.issue, ident),
                        )
                jobs.transition(
                    db, row, "unknown" if json.loads(row["payload"]).get("mutation") and not (input_not_saved or smoke_not_started or location_not_started or managed_not_started or isinstance(exc, RollbackPublicationError)) else "failed", result=({"managed_preflight": {"not_started": True}} if managed_not_started
                        else {"unverified_image": exc.reference}
                        if isinstance(exc, ImageUnavailable) and json.loads(row["payload"]).get("inspect_start")
                        else {"operator_error": str(exc)[:512]}
                        if isinstance(exc, (OperatorError,SmokeError)) and json.loads(row["payload"]).get("kind") == "clab-server-setup"
                        else {"composition_error": str(exc)[:512], "lab_focus": getattr(exc, "lab_focus", None)}
                        if isinstance(exc, ProjectError)
                        and (exc.code == "PROJECT_LAB_COMPOSITION" or hasattr(exc, "lab_focus"))
                        and json.loads(row["payload"]).get("kind")=="lab-project-plan" else None), error="WEBUI_EVIDENCE_VALIDATION" if isinstance(exc, EvidencePackageError) else getattr(exc, "code", "WEBUI_JOB_STORAGE")
                )
        if lease:
            lease.release()
        return 2


def internal_main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--lock-root", required=True)
    parser.add_argument("--runtime-config")
    parser.add_argument("--lab-route-profile", type=Path)
    args = parser.parse_args(argv)
    from .audit import local_db

    db = local_db(args.state_dir)
    db.close()
    claim = sys.stdin.readline(130).strip()
    if len(claim) != 64:
        return 2
    line = sys.stdin.readline(16385)
    if len(line) > 16384:
        return 2
    credentials = json.loads(line) if line.strip() else None
    store = Store(Path(args.state_dir))
    jobs = Jobs(store, IAM(store, Path(args.workspace)), Path(args.lock_root))
    jobs.lab_route_profile = args.lab_route_profile
    return run_worker(jobs, args.job_id, claim, credentials, runtime_source=args.runtime_config)


def exited_state(row):
    payload = json.loads(row["payload"])
    if (payload.get("kind") == "managed-health" and payload.get("mutation") is False
            and payload.get("action") in {"after", "verify-rollback"}):
        return "failed"
    return "unknown"


SHUTDOWN_STORAGE_SECONDS = 10
WORKER_GRACE_SECONDS = 10


_QUEUED = " FROM jobs WHERE state='queued' AND json_extract(payload,'$.auto_parent') IS NULL"


class Supervisor:
    def __init__(self, jobs):
        self.jobs, self.children = jobs, {}
        self.owner = identity()
        self.stopping = False
        self.mutex = threading.RLock()
        self.cleanup_at = 0.0

    def reconcile(self):
        from .rollback_publication import completed_rollback_publication

        # Operation evidence can live on another filesystem. Check it outside
        # the SQLite write transaction and compare revisions before recording.
        with self.jobs.store.read_snapshot() as db:
            uncertain = db.execute(
                "SELECT * FROM jobs WHERE state='unknown' AND error='WEBUI_JOB_RESULT' "
                "AND json_extract(payload,'$.action')='rollback' AND worker IS NOT NULL"
            ).fetchall()
        completed = [row for row in uncertain
                     if alive(json.loads(row["worker"])) is False
                     and completed_rollback_publication(self.jobs, row)]
        with self.jobs.store.transaction() as db:
            for row in completed:
                current = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
                if current and current["revision"] == row["revision"] and current["state"] == "unknown":
                    self.jobs.transition(db, current, "failed", error="WEBUI_ROLLBACK_PUBLICATION")

            # Earlier supervisors recorded a dead read-only worker as unknown.
            # Keep its failed attempt and audit trail. No job is resubmitted.
            for row in db.execute(
                "SELECT * FROM jobs WHERE state='unknown' AND error IN "
                "('worker_exited_without_result','server_restarted_review_required') "
                "AND json_extract(payload,'$.kind')='managed-health' AND worker IS NOT NULL"
            ).fetchall():
                if exited_state(row) == "failed" and alive(json.loads(row["worker"])) is False:
                    self.jobs.transition(db, row, "failed", error=row["error"])
            for row in db.execute(
                "SELECT * FROM jobs WHERE state IN ('queued','running','cancel_requested')"
            ).fetchall():
                state = exited_state(row) if row["worker"] and alive(json.loads(row["worker"])) is False else "unknown"
                self.jobs.transition(
                    db, row, state, error="server_restarted_review_required"
                )

    def tick(self):
        with self.mutex:
            return self._tick()

    def _record_exit(self, db, ident, *, exited=True):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        if row["state"] in ACTIVE:
            self.jobs.transition(
                db, row, exited_state(row) if exited else "unknown",
                error="worker_exited_without_result" if exited else "shutdown_grace_exceeded",
            )

    def _tick(self):
        for ident, child in list(self.children.items()):
            if child.poll() is not None:
                with self.jobs.store.transaction() as db:
                    self._record_exit(db, ident)
                del self.children[ident]
        if not self.stopping and time.monotonic() >= self.cleanup_at:
            from .temporary_analysis import cleanup
            cleanup(self.jobs)
            from .evidence_imports import cleanup as cleanup_uploads
            cleanup_uploads(self.jobs)
            self.cleanup_at = time.monotonic() + 60
        if self.stopping or len(self.children) >= 2:
            return
        # The read is only a hint. Select the current head again under BEGIN IMMEDIATE.
        with self.jobs.store.read_snapshot() as db:
            if not db.execute("SELECT 1" + _QUEUED + " LIMIT 1").fetchone():
                return
        with self.jobs.store.transaction() as db:
            row = db.execute("SELECT *" + _QUEUED + " ORDER BY created,id LIMIT 1").fetchone()
            if not row:
                return
            require_capacity(self.jobs.store, additional_bytes=64 * 1024**2)
            if not self.jobs.eligible(db, row):
                self.jobs.transition(db, row, "failed", error="permission_changed")
                return
            claim = secrets.token_hex(32)
            db.execute(
                "UPDATE jobs SET claim_hash=?,manager=? WHERE id=?",
                (
                    hashlib.sha256(claim.encode()).hexdigest(),
                    json.dumps(self.owner),
                    row["id"],
                ),
            )
            self.jobs.transition(db, row, "running")
            ident = row["id"]
        if getattr(sys, "frozen", False):
            command = [sys.executable, "__webui-worker"]
        else:
            command = [
                sys.executable,
                "-c",
                "from alred.webui.job_worker import internal_main; import sys; sys.exit(internal_main(sys.argv[1:]))",
            ]
        environment = dict(os.environ)
        if getattr(sys, "frozen", False):
            environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        if not getattr(sys, "frozen", False):
            environment["PYTHONPATH"] = (
                str(Path(__file__).resolve().parents[2])
                + os.pathsep
                + environment.get("PYTHONPATH", "")
            )
        credentials = self.jobs.credentials.take(ident)
        worker_options = []
        if json.loads(row["payload"]).get("kind") == "overlay-auto":
            if self.jobs.runtime is not None:
                worker_options.extend(["--runtime-config", str(self.jobs.runtime.source)])
            if self.jobs.lab_route_profile is not None:
                worker_options.extend(["--lab-route-profile", str(self.jobs.lab_route_profile)])
        if json.loads(row['payload']).get('input_source') == 'device' and not credentials:
            with self.jobs.store.transaction() as db:
                current = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
                self.jobs.transition(db, current, 'failed', error='WEBUI_CREDENTIAL_EXPIRED')
            return
        try:
            child = subprocess.Popen(
                [
                    *command,
                    "--state-dir",
                    str(self.jobs.store.state.absolute()),
                    "--workspace",
                    str(self.jobs.iam.workspace),
                    "--job-id",
                    ident,
                    "--lock-root",
                    str(self.jobs.lock_path.absolute()),
                    *worker_options,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=None,
                env=environment,
                start_new_session=True,
            )
            self.children[ident] = child
            child.stdin.write((claim + "\n" + json.dumps(credentials) + "\n").encode())
            child.stdin.close()
        except OSError:
            with self.jobs.store.transaction() as db:
                current = db.execute(
                    "SELECT * FROM jobs WHERE id=?", (ident,)
                ).fetchone()
                if current["state"] in ACTIVE:
                    self.jobs.transition(
                        db, current, "unknown", error="worker_start_unconfirmed"
                    )

    def close(self):
        with self.mutex:
            return self._close()

    def _shutdown_write(self, update, deadline):
        # Only replay local state changes. Store closes the failed transaction
        # before retry, including when a reader blocked COMMIT.
        while True:
            remaining = max(0, deadline - time.monotonic())
            try:
                with self.jobs.store.transaction("shutdown", timeout=min(1, remaining)) as db:
                    update(db)
                return
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                remaining = deadline - time.monotonic()
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or remaining <= 0:
                    raise
                time.sleep(min(0.05, remaining))

    def _request_stop(self, db):
        for row in db.execute(
            "SELECT * FROM jobs WHERE state IN ('queued','running')"
        ).fetchall():
            self.jobs.transition(
                db, row, "cancelled" if row["state"] == "queued" else "cancel_requested",
                error="service_stopping",
            )

    def _close(self):
        self.stopping = True
        with self.jobs.credentials.mutex:
            self.jobs.credentials.items.clear()
        deadline = time.monotonic() + SHUTDOWN_STORAGE_SECONDS
        self._shutdown_write(self._request_stop, deadline)
        if not self.children:
            return
        started = time.monotonic()
        pending = set(self.children)
        while pending:
            pending = {ident for ident in pending if self.children[ident].poll() is None}
            if not pending or time.monotonic() - started >= WORKER_GRACE_SECONDS:
                break
            time.sleep(0.05)
        # Never signal a reused/unverified PID. Children beyond the grace period self-stop at checkpoints.
        def finish(db):
            for ident in self.children:
                self._record_exit(db, ident, exited=ident not in pending)

        self._shutdown_write(finish, deadline + (time.monotonic() - started))
        for ident in self.children.keys() - pending:
            del self.children[ident]
