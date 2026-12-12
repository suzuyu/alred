"""CLI adapter for the offline Project service."""

import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys

from .project import Project, ProjectError, MAX_INPUT, load_text
from .portable_evidence import EvidencePackageError
from .lab_transform import LabTransformError
from .schema import DocumentValidationError, UnsupportedSchemaError


LAB_OPTIONS = ('lab_id', 'evidence_import', 'lab_parameters', 'clab_lab_profile',
               'containerlab_server', 'ssh_bastion_route')


def lab_plan(project, args, actor):
    if args.generation_id:
        if (not args.lab_id or args.containerlab_server != 'local' or args.ssh_bastion_route != 'direct'
                or any((args.evidence_import, args.lab_parameters, args.clab_lab_profile, args.fabrics,
                        args.hosts, args.input_format, args.inventory_mode, args.roles, args.sites, args.device_groups, args.dci,
                        args.from_reference, args.confirmation, args.acknowledge_sensitive_config, args.lab_template_origin))):
            raise ProjectError('PROJECT_INPUT_INVALID', '固定世代の計画は --lab-id、--generation-id、--containerlab-server local、--ssh-bastion-route direct のみで指定してください。')
        state = project.inspect()
        if state.get('lab') and state['lab']['lab_id'] != args.lab_id:
            raise ProjectError('PROJECT_LAB_GENERATION', '公開済み Lab ID と一致させてください。')
        return project.plan_lab(args.lab_id, args.generation_id, server_id=args.containerlab_server,
                                route_id=args.ssh_bastion_route, actor=actor, expected_base=state['current'])
    if (not all(getattr(args, name) for name in LAB_OPTIONS) or not args.fabrics
            or any((args.hosts, args.input_format, args.inventory_mode, args.roles, args.sites, args.device_groups, args.dci,
                    args.from_reference, args.confirmation))):
        raise ProjectError('PROJECT_INPUT_INVALID', 'Lab 計画には --lab-id、--evidence-import、--lab-parameters、--clab-lab-profile、--fabrics、--containerlab-server local、--ssh-bastion-route direct を指定し、通常台帳の入力とは分けてください。')
    from .lab_project_sources import freeze_source
    from .lab_project_generation import render_configs, render_topology
    from .lab_project_diff import read_generation
    from .lab_project_sources import verify_source
    import csv
    baseline = project.inspect()
    previous = baseline.get('lab')
    mapping = []
    if previous:
        if previous['lab_id'] != args.lab_id:
            raise ProjectError('PROJECT_LAB_GENERATION', '公開済み Lab ID と一致させてください。')
        read_generation(project, args.lab_id, previous['generation_id'])
        root, _ = verify_source(project, args.lab_id, previous['generation_id'])
        with (root / 'generated/node-map.csv').open(newline='') as stream:
            mapping = list(csv.DictReader(stream))
    record = freeze_source(project, args.lab_id, args.evidence_import,
                           lab_parameters=args.lab_parameters, clab_lab_profile=args.clab_lab_profile,
                           fabric_definition=args.fabrics, acknowledge_sensitive_config=args.acknowledge_sensitive_config,
                           actor=actor, template_origin=load_text(read_input(args.lab_template_origin)) if args.lab_template_origin else None)
    ident = record['generation_id']
    # CLI process only: keep Project stdout machine-readable JSON while the
    # existing handlers retain their file logs and progress on stderr.
    with redirect_stdout(sys.stderr):
        render_configs(project, args.lab_id, ident, previous_mapping=mapping)
        render_topology(project, args.lab_id, ident)
    return project.plan_lab(args.lab_id, ident, server_id=args.containerlab_server,
                            route_id=args.ssh_bastion_route, actor=actor, expected_base=baseline['current'])


def read_input(path):
    path = Path(path)
    if path.stat().st_size > MAX_INPUT:
        raise ProjectError(
            "PROJECT_INPUT_INVALID", "入力は各 2 MiB 以下にしてください。"
        )
    return path.read_text(encoding="utf-8")


def run(args):
    try:
        actor = f"cli:uid:{os.getuid()}" if hasattr(os, "getuid") else "cli:local"
        if args.project_command == "init":
            root = Path(args.directory)
            if not root.exists():
                root.mkdir(mode=0o700)  # Parent must already exist; never guess a base.
            result = Project(root).init(args.name, args.environment, actor=actor, backend=args.backend)
        else:
            project = Project(args.project_dir)
            if args.project_command == "inspect":
                result = project.inspect()
                result.pop("plan", None)
            elif args.project_command == 'cable-plan':
                from .cable_plan_drafts import read, save
                from .cable_plan import read as read_csv
                from .collection_catalog import CatalogError
                path = Path(args.source_report).absolute()
                if path.is_symlink() or path.resolve() != path or not path.is_file() or path.stat().st_size > 64 * 1024**2:
                    raise ProjectError('CABLE_PLAN_INVALID', '観測帳票は実 path の 64 MiB 以下の通常 JSON file を指定してください。')
                with path.open('rb') as stream:
                    source = stream.read(64 * 1024**2 + 1)
                try:
                    if args.csv:
                        if args.expected_revision is None:
                            raise ProjectError('CABLE_PLAN_INVALID', '保存には --expected-revision を指定してください。')
                        from .cable_plan import COLUMNS
                        import csv, io
                        text = io.StringIO(newline='')
                        writer = csv.DictWriter(text, fieldnames=COLUMNS); writer.writeheader(); writer.writerows(read_csv(args.csv))
                        result = save(project, args.draft_id, args.expected_revision, source, text.getvalue(), actor=actor)
                    else:
                        if args.expected_revision is not None:
                            raise ProjectError('CABLE_PLAN_INVALID', '--expected-revision は保存時のみ指定してください。')
                        result = read(project, args.draft_id, source)
                except CatalogError as exc:
                    raise ProjectError(exc.code, str(exc)) from exc
            elif args.project_command == "changes":
                result = project.reference_changes(args.source)
            elif args.project_command == 'diff':
                from .lab_project_diff import compare
                planned = project.saved_plan(args.plan_id)
                lab = planned.get('lab')
                if not lab:
                    raise ProjectError('PROJECT_LAB_GENERATION_REQUIRED', '固定済み Lab 計画の plan ID を指定してください。')
                prior = project.saved_plan(planned['base']).get('lab') if planned['base'] else None
                result = compare(project, lab['lab_id'], prior['generation_id'] if prior else None, lab['generation_id'])
                result.update(plan_id=planned['id'], base_inventory_revision=planned['base'], inventory_changes=planned['changes'])
            elif args.project_command == 'lab-bundle':
                from .lab_project_bundle import create_bundle
                result = create_bundle(project, args.lab_id, args.generation_id, args.output, execution_directory=args.execution_directory)
            elif args.project_command == 'lab-endpoints':
                from .lab_endpoint_candidates import catalog, pair_candidates, public_catalog
                selection = [args.leaf1, args.leaf1_if, args.leaf2, args.leaf2_if]
                if args.clab_lab_profile and (any(selection) or args.load_draft or not (args.linux_csv or args.kind_cluster_csv or args.save_draft)):
                    raise ProjectError('PROJECT_INPUT_INVALID', '--clab-lab-profile は CSV 検証・下書き保存・世代生成で指定してください。')
                if args.replace_endpoints and not args.create_generation:
                    raise ProjectError('PROJECT_INPUT_INVALID', '--replace-endpoints は --create-generation と合わせて指定してください。')
                if any(selection) and not all(selection):
                    raise ProjectError('PROJECT_INPUT_INVALID', '--leaf1／--leaf1-if／--leaf2／--leaf2-if をまとめて指定してください。')
                if (args.diagram_hosts is not None or args.diagram_neighbors) and not args.diagram:
                    raise ProjectError("PROJECT_INPUT_INVALID", "描画範囲 option は --diagram と合わせて指定してください。")
                if args.diagram:
                    if any(selection) or any((args.create_generation, args.replace_endpoints, args.load_draft, args.save_draft, args.linux_csv, args.kind_cluster_csv, args.clab_lab_profile, args.expected_revision is not None)):
                        raise ProjectError('PROJECT_INPUT_INVALID', '--diagram は他の追加・編集 option と分けてください。')
                    from .lab_endpoint_diagram import diagram
                    result = diagram(project, args.lab_id, args.generation_id,
                                     hosts=args.diagram_hosts.split(",") if args.diagram_hosts is not None else None,
                                     neighbors=args.diagram_neighbors)
                elif args.create_generation:
                    if any(selection) or args.load_draft or args.save_draft or args.expected_revision is not None:
                        raise ProjectError('PROJECT_INPUT_INVALID', '新しい世代の作成と候補選択・下書き操作を分けてください。')
                    from .lab_endpoint_generation import create
                    result = create(project, args.lab_id, args.generation_id,
                                    read_input(args.linux_csv) if args.linux_csv else '',
                                    read_input(args.kind_cluster_csv) if args.kind_cluster_csv else '',
                                    image_profile=read_input(args.clab_lab_profile) if args.clab_lab_profile else '',
                                    replace_endpoints=args.replace_endpoints, actor=actor)
                elif args.load_draft:
                    if any(selection) or args.save_draft or args.linux_csv or args.kind_cluster_csv or args.expected_revision is not None:
                        raise ProjectError('PROJECT_INPUT_INVALID', '下書き読込と他の操作を分けてください。')
                    from .lab_endpoint_drafts import read
                    result = read(project, args.lab_id, args.load_draft)
                    if result.get('generation_id', args.generation_id) != args.generation_id:
                        raise ProjectError('PROJECT_CONFLICT', '下書きの固定元世代と指定した世代が異なります。')
                elif args.save_draft:
                    if any(selection) or args.expected_revision is None:
                        raise ProjectError('PROJECT_INPUT_INVALID', '下書き保存には --expected-revision を指定し、個別候補の指定と分けてください。')
                    from .lab_endpoint_drafts import save
                    result = save(project, args.lab_id, args.generation_id, args.save_draft, args.expected_revision,
                                  read_input(args.linux_csv) if args.linux_csv else '',
                                  read_input(args.kind_cluster_csv) if args.kind_cluster_csv else '',
                                  image_profile=read_input(args.clab_lab_profile) if args.clab_lab_profile else '', actor=actor)
                else:
                    if args.expected_revision is not None:
                        raise ProjectError('PROJECT_INPUT_INVALID', '--expected-revision は下書き保存で指定してください。')
                    context = catalog(project, args.lab_id, args.generation_id)
                    if args.linux_csv or args.kind_cluster_csv:
                        if any(selection):
                            raise ProjectError('PROJECT_INPUT_INVALID', 'CSV 検証と個別候補の指定は分けてください。')
                        from .lab_endpoint_csv import prepare, read_csv
                        linux = read_csv(read_input(args.linux_csv)) if args.linux_csv else []
                        kind = read_csv(read_input(args.kind_cluster_csv), kind=True) if args.kind_cluster_csv else []
                        result = prepare(context, linux, kind)
                        from .lab_images import profile
                        result['image_profile'] = profile(read_input(args.clab_lab_profile) if args.clab_lab_profile else '',
                                                          [r['hostname'] for r in linux], {r['cluster'] for r in kind})
                    else:
                        result = pair_candidates(context, *selection) if all(selection) else public_catalog(context)
            elif args.project_command == "export":
                from .inventory_export import export_project, write_export

                result, content = export_project(
                    project,
                    args.format,
                    args.infrastructure,
                    args.fabric,
                    args.target_hosts,
                    args.expected_revision,
                    match_mode=args.target_hosts_match,
                )
                write_export(args.output, content)
                result["output"] = str(Path(args.output).absolute())
            else:
                options = [
                    args.hosts,
                    args.input_format,
                    args.inventory_mode,
                    args.roles,
                    args.sites,
                    args.fabrics,
                    args.device_groups,
                    args.dci,
                    args.from_reference,
                    args.confirmation,
                    *(getattr(args, name) for name in LAB_OPTIONS),
                    args.generation_id,
                    args.lab_template_origin,
                    True if args.acknowledge_sensitive_config else None,
                ]
                if args.plan_id:
                    if any(v is not None for v in options):
                        raise ProjectError(
                            "PROJECT_INPUT_INVALID",
                            "--plan-id と入力 option は同時指定できません。",
                        )
                    result = project.publish(args.plan_id, actor)
                else:
                    if args.generation_id or args.lab_template_origin or any(getattr(args, name) for name in LAB_OPTIONS) or args.acknowledge_sensitive_config:
                        plan = lab_plan(project, args, actor)
                    elif args.from_reference:
                        if (
                            any(v is not None for v in options[:8])
                            or not args.confirmation
                        ):
                            raise ProjectError(
                                "PROJECT_INPUT_INVALID",
                                "--from-reference は --confirmation と使用し、通常の入力 option は指定しないでください。",
                            )
                        plan = project.plan(
                            None,
                            "hosts-yaml",
                            "merge",
                            actor=actor,
                            from_reference=args.from_reference,
                            confirmation=args.confirmation,
                        )
                    else:
                        if args.confirmation:
                            raise ProjectError(
                                "PROJECT_INPUT_INVALID",
                                "--confirmation には --from-reference が必要です。",
                            )
                        if (
                            not args.hosts
                            or not args.input_format
                            or not args.inventory_mode
                        ):
                            raise ProjectError(
                                "PROJECT_INPUT_INVALID",
                                "--hosts、--input-format、--inventory-mode を指定してください。",
                            )
                        status = project.inspect()
                        definitions = {}
                        for name in ("roles", "sites", "fabrics", "device-groups", "dci"):
                            path = getattr(args, name.replace("-", "_"))
                            if (
                                path is None
                                and status["current"] is None
                                and Path(name + ".yaml").is_file()
                            ):
                                path = name + ".yaml"
                            if path:
                                definitions[name] = read_input(path)
                        plan = project.plan(
                            read_input(args.hosts),
                            args.input_format,
                            args.inventory_mode,
                            definitions,
                            actor,
                        )
                    result = {
                        k: v
                        for k, v in plan.items()
                        if k not in {"source", "hosts", "definitions"}
                    }
                    if args.project_command == "publish":
                        if not args.yes:
                            print(json.dumps(result, ensure_ascii=False, indent=2))
                            print(
                                "この構成案を公開しますか [y/N]: ",
                                end="",
                                file=sys.stderr,
                                flush=True,
                            )
                            if input().strip().lower() not in {"y", "yes"}:
                                print(
                                    "公開を中止しました。保存済み plan は維持します。",
                                    file=sys.stderr,
                                )
                                return 2
                        result = project.publish(plan["id"], actor)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ProjectError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (EvidencePackageError, LabTransformError, DocumentValidationError, UnsupportedSchemaError) as exc:
        print(f"{getattr(exc, 'code', 'PROJECT_LAB_GENERATION')}: {exc}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError):
        print(
            "PROJECT_STORAGE: 入出力の形式・権限・容量を確認してください。",
            file=sys.stderr,
        )
        return 2
    except EOFError:
        print(
            "PROJECT_CANCELLED: 同意を確認できなかったため公開しません。",
            file=sys.stderr,
        )
        return 2


def add_parser(subparsers):
    parser = subparsers.add_parser(
        "project",
        help="Initialize, plan, publish and inspect offline Project inventory",
    )
    commands = parser.add_subparsers(dest="project_command", required=True)
    from .resource_allocation_cli import add_parser as add_allocation_parser
    add_allocation_parser(commands)
    from .desired_cli import add_parser as add_desired_parser
    add_desired_parser(commands)
    init = commands.add_parser(
        "init", help="Initialize a new or empty Project directory"
    )
    init.add_argument("--directory", required=True)
    init.add_argument("--name", required=True)
    init.add_argument("--environment", required=True)
    init.add_argument("--backend", choices=["containerlab"], help="Initialize an isolated lab backend; omit for a regular Project")
    init.set_defaults(func=run)
    inspect = commands.add_parser(
        "inspect", help="Show current inventory and pending publication"
    )
    inspect.add_argument("--project-dir", required=True)
    inspect.set_defaults(func=run)
    cable = commands.add_parser('cable-plan', help='Read or save a cable intent draft bound to a fixed physical report; never apply')
    cable.add_argument('--project-dir', required=True)
    cable.add_argument('--source-report', required=True, help='Generated physical-cables.json')
    cable.add_argument('--draft-id', required=True)
    cable.add_argument('--csv', help='Plan CSV to save; omit to read')
    cable.add_argument('--expected-revision', type=int)
    cable.set_defaults(func=run)
    changes = commands.add_parser(
        "changes", help="Inspect local hosts.yaml edits without publishing"
    )
    changes.add_argument("--project-dir", required=True)
    changes.add_argument(
        "--source", help="project, fabric:ID, or definitions; omit to list unresolved edits"
    )
    changes.set_defaults(func=run)
    diff = commands.add_parser('diff', help='Show the fixed Lab plan Config and link differences; never connect or regenerate')
    diff.add_argument('--project-dir', required=True)
    diff.add_argument('--plan-id', required=True)
    diff.set_defaults(func=run)
    bundle = commands.add_parser('lab-bundle', help='Package a fixed Lab generation and relative startup configs; never deploy')
    bundle.add_argument('--project-dir', required=True)
    bundle.add_argument('--lab-id', required=True)
    bundle.add_argument('--generation-id', required=True)
    bundle.add_argument('--output', required=True, help='New tar.gz archive; never overwrite')
    bundle.add_argument('--execution-directory', help='Absolute POSIX directory on execution server; required to bind kind hostPath, does not deploy')
    bundle.set_defaults(func=run)
    endpoints = commands.add_parser('lab-endpoints', help='Inspect Lab attachment candidates or create a new offline generation; never deploy')
    endpoints.add_argument('--diagram-hosts', help='Comma-separated fixed host names to draw (1-500)')
    endpoints.add_argument('--diagram-neighbors', action='store_true', help='Include direct neighbors of the selected hosts, one hop only')
    endpoints.add_argument('--diagram', action='store_true', help='Read the fixed generated Lab graph as JSON using the shared draw.io placement')
    endpoints.add_argument('--project-dir', required=True)
    endpoints.add_argument('--lab-id', required=True)
    endpoints.add_argument('--generation-id', required=True)
    for option in ('leaf1', 'leaf1-if', 'leaf2', 'leaf2-if'):
        endpoints.add_argument('--' + option)
    endpoints.add_argument('--linux-csv', help='Validate Linux CSV and return normalized CSV in JSON; no topology change')
    endpoints.add_argument('--kind-cluster-csv', help='Validate kind CSV against fixed Lab ports')
    endpoints.add_argument('--save-draft', help='Save unfinished CSV with revision checking; never publish')
    endpoints.add_argument('--load-draft', help='Read a saved CSV draft')
    endpoints.add_argument('--expected-revision', type=int)
    endpoints.add_argument('--clab-lab-profile', help='Image-only kind/node overrides for new endpoint generation; existing NX-OS nodes cannot be changed')
    endpoints.add_argument('--replace-endpoints', action='store_true', help='Acknowledge complete endpoint replacement, including omitted rows as removal; never mutate live Lab')
    endpoints.add_argument('--create-generation', action='store_true', help='Append validated CSV into a new immutable generation; keep the original, published inventory and runtime unchanged')
    endpoints.set_defaults(func=run)
    export = commands.add_parser(
        "export", help="Export published inventory without credentials"
    )
    export.add_argument("--project-dir", required=True)
    export.add_argument("--format", choices=["txt", "yaml", "tf", "zip"], default="zip")
    export.add_argument(
        "--output", required=True, help="New output file; never overwrite"
    )
    export.add_argument("--infrastructure")
    export.add_argument("--fabric")
    export.add_argument(
        "--target-hosts", nargs="+", help="Exact hostnames within the selected range"
    )
    export.add_argument(
        "--target-hosts-match",
        choices=["exact", "contains"],
        default=None,
        help="Hostname matching within the selected range (default: exact)",
    )
    export.add_argument(
        "--expected-revision", help="Require the confirmed published revision"
    )
    export.set_defaults(func=run)
    for name in ("plan", "publish"):
        p = commands.add_parser(
            name,
            help="Freeze input and preview"
            if name == "plan"
            else "Publish a frozen plan; repeating input options creates a new plan",
        )
        p.add_argument("--project-dir", required=True)
        p.add_argument("--hosts")
        p.add_argument(
            "--from-reference", help="Import confirmed edits: project, fabric:ID, or definitions (saved roles/sites/fabrics)"
        )
        p.add_argument("--confirmation", help="Hash returned by project changes")
        p.add_argument("--input-format", choices=["hosts-txt", "hosts-yaml"])
        p.add_argument("--inventory-mode", choices=["merge", "replace"])
        p.add_argument('--lab-template-origin', help='Optional fixed template origin JSON exported with the parameter snapshot')
        p.add_argument('--generation-id', help='Plan an existing immutable Lab generation instead of importing Evidence')
        p.add_argument('--lab-id', help='Explicit Lab ID for an isolated Containerlab Project')
        p.add_argument('--evidence-import', help='Verified imported digital-twin directory; no device connection')
        p.add_argument('--lab-parameters', help='LabTransformParameters to freeze for generation')
        p.add_argument('--clab-lab-profile', help='Explicit Containerlab image and runtime profile')
        p.add_argument('--containerlab-server', choices=['local'], help='Initial Lab publication supports local only; does not deploy')
        p.add_argument('--ssh-bastion-route', choices=['direct'], help='Initial Lab publication supports direct only')
        p.add_argument('--acknowledge-sensitive-config', action='store_true', help='Explicitly acknowledge verbatim source Config')
        for kind in ("roles", "sites", "fabrics", "device-groups", "dci"):
            p.add_argument(
                "--" + kind,
                help="Definition file; initially cwd default, thereafter retain published version",
            )
        if name == "publish":
            p.add_argument(
                "--plan-id",
                help="Explicitly publish/resume a saved plan without re-reading inputs",
            )
            p.add_argument(
                "--yes",
                action="store_true",
                help="Confirm publication of newly planned input",
            )
        else:
            p.set_defaults(plan_id=None, yes=False)
        p.set_defaults(func=run)
