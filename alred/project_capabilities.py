"""Project operation ceilings shared by CLI, Web and workers. Never grants IAM."""

from pathlib import Path

from .project import Project, digest, encoded, fail, require_operational


REFERENCE_PERMISSIONS = frozenset(
    {"iam_manage", "secret_read", "secret_export", "evidence_import"}
)
REFERENCE_JOBS = frozenset(
    {
        "evidence-import",
        "health-snapshot",
        "route-diff",
        "saved-logging",
        "overlay-diagnostics",
        "topology-generate",
    }
)


def reference_job_allowed(payload):
    """Only offline workflows may run in a source-only Project."""
    return (
        payload.get("kind") in REFERENCE_JOBS
        and payload.get("input_source") != "device"
        and not any(
            payload.get(flag) for flag in ("mutation", "access_key", "lab", "sensitive")
        )
    )


def reference_cli_allowed(args):
    if args.command == "project":
        return args.project_command in {
            "init",
            "inspect",
            "lab-estimate",
            "lab-material-diff",
            "source-add",
            "source-files",
            "source-list",
            "source-use",
        }
    if args.command == "health-check":
        return args.health_check_command in {"snapshot", "compare"}
    if args.command == "evidence-package":
        return args.evidence_package_command in {"inspect", "verify"}
    return args.command in {
        "completion",
        "__complete",
        "webui",
        "generate-sample-config",
        "route-diff-nxos",
        "normalize-links",
        "generate-mermaid",
        "generate-graphviz",
        "generate-network-diagram",
        "generate-drawio",
        "csv-to-md",
    }


def require_cli_access(args):
    """Check before password prompts or creating an operation workspace."""
    if reference_cli_allowed(args):
        return
    paths = [Path.cwd()]
    directory = getattr(args, "project_dir", None)
    if directory:
        paths.append(Path(directory).resolve())
    if args.command != "project":
        for key in ("hosts", "operations_root"):
            value = getattr(args, key, None)
            if isinstance(value, (str, Path)) and value:
                paths.append(Path(value).resolve())
    seen = set()
    projects = {}
    for location in paths:
        for root in (location, *location.parents):
            if root in seen:
                break
            seen.add(root)
            if (root / ".alred/project.sqlite3").exists():
                project = Project(root)
                with project.locked(readonly=True) as db:
                    meta = project.meta(db)
                    require_operational(meta)
                    projects[project.root] = meta
    if not any(m.get("backend") == "containerlab" for m in projects.values()):
        return
    if len(projects) > 1:
        fail(
            "別の Project の機器台帳・操作保存先は併用できません。",
            "PROJECT_LAB_RUNTIME_UNCONFIRMED",
        )
    args._lab_project_root = str(next(iter(projects)))
    args._cli_lab = True
    action = getattr(args, "overlay_change_command", None) or ""
    if action.startswith("qualify"):
        fail(
            "この機種適合性試験はラボの共通変更操作に対応していません。",
            "PROJECT_LAB_RUNTIME_UNCONFIRMED",
        )
    if action in {
        "approve",
        "approve-rollback",
        "verify-preparation",
        "apply",
        "save",
        "rollback",
        "save-rollback",
        "accept-rollback-state-warn",
    }:
        from .operation import open_operation_workspace

        check_before(
            args, open_operation_workspace(args.operations_root, args.change_id)
        )


def check_before(args, workspace, *, record=False, attempt=None):
    """Qualify follow-up CLI execution using a successful local Before only."""
    import json
    import time
    from .schema import source_sha256
    from .lab_runtime_bindings import checked, invalid

    project = Project(args._lab_project_root)
    binding, state = checked(
        project, expected_id=getattr(args, "_lab_runtime_binding_id", None)
    )
    root = workspace.operation_root / "health" / "before"
    pointer = root / "current.json"
    snapshot = root / "snapshot.json"
    try:
        if (
            pointer.is_symlink()
            or snapshot.is_symlink()
            or pointer.stat().st_size > 65536
        ):
            invalid("Before の保存先を確認してください。")
        raw = pointer.read_bytes()
        value = json.loads(raw)
        if (
            not isinstance(value, dict)
            or value.get("change_id") != workspace.change_id
            or value.get("phase") != "before"
            or not value.get("attempt_id")
            or (record and value.get("attempt_id") != attempt)
            or value.get("snapshot_sha256") != source_sha256(snapshot)
        ):
            invalid("Before の取得履歴と Snapshot が一致しません。")
    except (OSError, json.JSONDecodeError, UnicodeError):
        invalid("ラボで取得した Before を確認できません。再収集してください。")
    token = digest(
        encoded(
            [
                state["project"]["id"],
                state["current"],
                binding["id"],
                workspace.change_id,
                digest(raw),
            ]
        )
    )
    with project.locked(readonly=not record) as db:
        if record:
            db.execute(
                "INSERT INTO audit VALUES(?,?,?,?)",
                (time.time(), "cli", "lab.before", token),
            )
            db.commit()
        elif not db.execute(
            "SELECT 1 FROM audit WHERE action='lab.before' AND plan_id=?", (token,)
        ).fetchone():
            invalid(
                "Before と現在の稼働先を照合できません。再収集・再計画してください。"
            )
    args._lab_runtime_binding_id = binding["id"]


def prepare_collection(args, workspace):
    if not getattr(args, "_cli_lab", False) or not args.collect:
        return
    if args.health_check_command == "before":
        from .lab_runtime_bindings import checked

        args._lab_runtime_binding_id = checked(Project(args._lab_project_root))[0]["id"]
    elif not getattr(args, "_desired_staged", False):
        check_before(args, workspace)
