"""CLI adapter for the offline Project service."""

import argparse
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys

from .project import Project, ProjectError, MAX_INPUT, load_text
from .portable_evidence import EvidencePackageError
from .collection_catalog import CatalogError
from .lab_transform import LabTransformError
from .schema import DocumentValidationError, UnsupportedSchemaError


LAB_OPTIONS = ('lab_id', 'evidence_import', 'lab_parameters', 'clab_lab_profile',
               'containerlab_server', 'ssh_bastion_route')


def composition_plan(project, args, actor, *, preview=False):
    from .lab_composition_plan import prepare
    if not preview and (
        args.project_command != "plan" or not args.lab_composition or not args.accept_composition
        or not args.lab_id or args.containerlab_server != "local" or args.ssh_bastion_route != "direct"
        or any((args.generation_id, args.hosts, args.input_format, args.inventory_mode, args.roles,
                args.sites, args.device_groups, args.dci, args.from_reference, args.confirmation))
    ):
        raise ProjectError("PROJECT_INPUT_INVALID", "構成計画には確認済みの定義と確認値、Lab ID、local／direct を指定してください。")
    with redirect_stdout(sys.stderr):
        return prepare(
            project, args.lab_id, read_input(args.input if preview else args.lab_composition),
            actor=actor, directory=args.evidence_import, acknowledged=args.acknowledge_sensitive_config,
            lab_parameters=args.lab_parameters, clab_lab_profile=args.clab_lab_profile,
            fabric_definition=args.fabrics, design=load_text(read_input(args.lab_design)) if args.lab_design else None,
            template_origin=load_text(read_input(args.lab_template_origin)) if args.lab_template_origin else None,
            accept=None if preview else args.accept_composition,
        )


def lab_plan(project, args, actor):
    if args.lab_composition or args.accept_composition:
        return composition_plan(project, args, actor)
    if args.generation_id:
        if (not args.lab_id or args.containerlab_server != 'local' or args.ssh_bastion_route != 'direct'
                or any((args.lab_design, args.evidence_import, args.lab_parameters, args.clab_lab_profile, args.fabrics,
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
    from .virtual_lab import generate
    with redirect_stdout(sys.stderr):
        return generate(project, args.lab_id, args.evidence_import, actor=actor,
                        lab_parameters=args.lab_parameters, clab_lab_profile=args.clab_lab_profile,
                        fabric_definition=args.fabrics, acknowledge_sensitive_config=args.acknowledge_sensitive_config,
                        server_id=args.containerlab_server, route_id=args.ssh_bastion_route,
                        design=load_text(read_input(args.lab_design)) if args.lab_design else None,
                        template_origin=load_text(read_input(args.lab_template_origin)) if args.lab_template_origin else None)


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
        if args.project_command == "lab-estimate":
            from .lab_sizing import estimate
            result = estimate(load_text(sys.stdin.read(MAX_INPUT + 1) if args.lab_design == "-" else read_input(args.lab_design)))
        elif args.project_command == "init":
            root = Path(args.directory)
            if not root.exists():
                root.mkdir(mode=0o700)  # Parent must already exist; never guess a base.
            result = Project(root).init(args.name, args.environment, actor=actor, backend=args.backend,
                                        reference_only=args.reference_only)
        else:
            project = Project(args.project_dir)
            if args.project_command == "inspect":
                result = project.inspect()
                result.pop("plan", None)
            elif args.project_command == "lab-composition":
                from . import lab_composition
                from . import lab_composition_transfer as transfer
                if args.composition_action == "export":
                    draft=lab_composition.show(project,args.lab_id,args.draft_id)
                    result=transfer.write_archive(transfer.export(draft,disclose=args.confirm_disclosure,revision=args.expected_revision),args.output)
                elif args.composition_action == "import":
                    result=transfer.restore(project,args.lab_id,transfer.read(args.archive,transfer.LIMIT),transfer.read(args.checksum_file,128),
                        directory=args.evidence_import,actor=actor,acknowledged=args.acknowledge_sensitive_config)
                elif args.composition_action == "show":
                    result = lab_composition.show(project, args.lab_id, args.draft_id)
                elif args.composition_action == "check":
                    result = composition_plan(project, args, actor, preview=True)
                else:
                    result = lab_composition.save(
                        project, args.lab_id, read_input(args.input), actor=actor,
                        directory=args.evidence_import, acknowledged=args.acknowledge_sensitive_config,
                        draft_id=args.draft_id, expected_revision=args.expected_revision,
                    )
            elif args.project_command == "lab-material-diff":
                from .lab_material_diff import compare
                result=compare(project,args.base,other=Project(args.other_lab_dir) if args.other_lab_dir else None,
                    candidate=args.candidate,archive=args.archive,sha256=args.sha256,
                    source=Project(args.source_project_dir) if args.source_project_dir else None,material_id=args.material_id)
            elif args.project_command == "lab-policy":
                from .lab_policy import policy
                result=policy(project,actor=actor,base=args.base,revision=args.revision,purpose=args.purpose,
                              pinned=args.pinned,observed_from=args.observed_from,observed_until=args.observed_until)
            elif args.project_command == "source-files":
                from .source_files import read_files, review
                result = review(project, read_files(args.input), actor=actor,
                    inventory=load_text(read_input(args.mapping)) if args.mapping else None,
                    acquired_at=args.acquired_at,include_from=args.include_from,
                    accept=args.accept,confirm_source=args.confirm_source)
            elif args.project_command in {"source-add", "source-list", "source-use"}:
                from . import source_material
                if args.project_command == "source-list":
                    result = {"items": source_material.history(project)}
                elif args.project_command == "source-add":
                    result = source_material.add(project, args.archive, args.checksum_file,
                        actor=actor, confirm_source=args.confirm_source)
                else:
                    result = source_material.use(project, Project(args.source_project_dir),
                        args.material_id, confirm_disclosure=args.confirm_disclosure)
            elif args.project_command == 'lab-compare':
                from .lab_comparison import compare
                result = compare(project, args.inspection_id)
                if args.probe_plan is not None:
                    from .lab_communication import preview
                    result = preview(result,load_text(args.probe_plan,max_bytes=4096))
                if args.report_format:
                    from .lab_report import render
                    result = render(result, args.report_format)
            elif args.project_command == 'lab-history':
                from .virtual_lab import history
                result = history(project, offset=args.offset, limit=args.limit)
            elif args.project_command == 'lab-clone':
                from .virtual_lab import clone
                with redirect_stdout(sys.stderr):
                    plan = clone(Project(args.source_project_dir), project, args.source_lab_id,
                                 args.generation_id, args.lab_id, args.management_subnet, actor=actor, target_hosts=args.target_hosts, target_hosts_match=args.target_hosts_match)
                result = {k: plan[k] for k in ('id', 'project_id', 'base', 'lab', 'rows', 'warnings')}
            elif args.project_command == 'cable-plan':
                from .cable_plan_drafts import read, save
                from .cable_plan import read as read_csv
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
                from .virtual_lab import detail
                planned = project.saved_plan(args.plan_id)
                lab = planned.get('lab')
                if not lab:
                    raise ProjectError('PROJECT_LAB_GENERATION_REQUIRED', '固定済み Lab 計画の plan ID を指定してください。')
                saved = detail(project, planned)
                result = dict(saved['diff'], build=saved['build'], source_management=saved['source_management'], package_sha256=saved['package_sha256'])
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
                    args.lab_design, args.lab_template_origin,
                    args.lab_composition, args.accept_composition,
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
                    if args.lab_composition or args.accept_composition or args.generation_id or args.lab_design or args.lab_template_origin or any(getattr(args, name) for name in LAB_OPTIONS) or args.acknowledge_sensitive_config:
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
    except (ProjectError, CatalogError) as exc:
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
    purpose = init.add_mutually_exclusive_group()
    purpose.add_argument("--backend", choices=["containerlab"], help="Initialize an isolated lab backend; omit for a regular Project")
    purpose.add_argument("--reference-only", action="store_true", help="Store source material only. No device access or inventory publication.")
    init.set_defaults(func=run)
    for action, help_text in (
        ("lab-material-diff", "Compare fixed evidence with an adopted generation offline"),
        ("lab-policy", "Review or change adopted lab purpose and generation pin"),
        ("source-files", "Review or register offline NX-OS files in a reference Project"),
        ("source-add", "Verify and register a sanitized package in a reference Project"),
        ("source-list", "List material generations in a reference Project"),
        ("source-use", "Import a fixed reference generation into an independent lab Project"),
    ):
        sub = commands.add_parser(action, help=help_text)
        sub.add_argument("--project-dir", required=True)
        if action == "lab-material-diff":
            sub.add_argument("--base",required=True)
            for option in ("other-lab-dir","candidate","archive","sha256","source-project-dir","material-id"):
                sub.add_argument("--"+option)
        elif action == "lab-policy":
            from .lab_policy import PURPOSES
            sub.add_argument("--base")
            sub.add_argument("--revision",type=int)
            sub.add_argument("--purpose",choices=PURPOSES)
            sub.add_argument("--observed-from")
            sub.add_argument("--observed-until")
            sub.add_argument("--pinned",action=argparse.BooleanOptionalAction)
        elif action == "source-files":
            sub.add_argument("--input", action="append", required=True)
            sub.add_argument("--mapping", help="Optional hostname mapping YAML")
            sub.add_argument("--acquired-at", help="Operator-supplied observation timestamp including time zone")
            sub.add_argument("--include-from", help="Explicit generation for omitted hosts")
            sub.add_argument("--accept", help="SHA-256 of the reviewed selection")
            sub.add_argument("--confirm-source", action="store_true")
        elif action == "source-add":
            sub.add_argument("--archive", required=True)
            sub.add_argument("--checksum-file", required=True)
            sub.add_argument("--confirm-source", action="store_true", required=True)
        elif action == "source-use":
            sub.add_argument("--source-project-dir", required=True)
            sub.add_argument("--material-id", required=True)
            sub.add_argument("--confirm-disclosure", action="store_true", required=True)
        sub.set_defaults(func=run)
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
    comparison = commands.add_parser('lab-compare', help='Compare one fixed Lab inspection with the published generation offline')
    comparison.add_argument('--project-dir', required=True)
    comparison.add_argument('--inspection-id', required=True, help='SHA-256 from a completed Lab inspection')
    extra = comparison.add_mutually_exclusive_group()
    extra.add_argument('--probe-plan', help='Preview a bounded Lab probe from a JSON path selection without transmission')
    extra.add_argument('--report-format', choices=('html','csv'), help='Return sanitized report content and SHA-256 for this inspection')
    comparison.set_defaults(func=run)
    history = commands.add_parser('lab-history', help='List saved Lab plans and publication history without contacting devices')
    history.add_argument('--project-dir', required=True)
    history.add_argument('--limit', type=int, default=50, help='Plans per page (1-100)')
    history.add_argument('--offset', type=int, default=0)
    history.set_defaults(func=run)
    clone = commands.add_parser('lab-clone', help='Rebuild a sanitized Lab generation as a candidate in an empty Lab Project')
    clone.add_argument('--project-dir', required=True, help='Destination Project')
    clone.add_argument('--source-project-dir', required=True)
    clone.add_argument('--source-lab-id', required=True)
    clone.add_argument('--generation-id', required=True, help='Fixed source generation')
    clone.add_argument('--lab-id', required=True, help='New Lab ID')
    clone.add_argument('--management-subnet', required=True, help='New, non-overlapping management IPv4 subnet')
    clone.add_argument('--target-hosts', nargs='+', help='Subset of network devices in the source generation')
    clone.add_argument("--target-hosts-match", choices=["exact", "contains"], default=None,
                       help="Match names in the source generation (default: exact)")
    clone.set_defaults(func=run)
    estimate = commands.add_parser('lab-estimate', help='Estimate offline CPU, memory and disk requirements')
    estimate.add_argument('--lab-design', required=True, help='Planning JSON or YAML file (or - for stdin) with count or hosts, optional resources and Lite preset (minimum or recommended)')
    estimate.set_defaults(func=run)
    bundle = commands.add_parser('lab-bundle', help='Package a fixed Lab generation and relative startup configs; never deploy')
    bundle.add_argument('--project-dir', required=True)
    bundle.add_argument('--lab-id', required=True)
    bundle.add_argument('--generation-id', required=True)
    bundle.add_argument('--output', required=True, help='New tar.gz archive; never overwrite')
    bundle.add_argument('--execution-directory', help='Absolute POSIX directory on execution server; required to bind kind hostPath, does not deploy')
    bundle.set_defaults(func=run)
    composition = commands.add_parser("lab-composition", help="Edit an offline Lab composition draft")
    actions = composition.add_subparsers(dest="composition_action", required=True)
    for action in ("save", "show", "check","export","import"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--project-dir", required=True)
        cmd.add_argument("--lab-id", required=True)
        if action in ("save","show","export"):
            cmd.add_argument("--draft-id", required=action != "save")
        if action=="export":
            cmd.add_argument("--expected-revision",type=int,required=True)
            cmd.add_argument("--output",required=True)
            cmd.add_argument("--confirm-disclosure",action="store_true",required=True)
        elif action=="import":
            cmd.add_argument("--archive",required=True)
            cmd.add_argument("--checksum-file",required=True)
            cmd.add_argument("--evidence-import",required=True)
            cmd.add_argument("--acknowledge-sensitive-config",action="store_true")
        elif action != "show":
            cmd.add_argument("--input", required=True)
            cmd.add_argument("--evidence-import", help="Verified digital-twin import for a new lab")
            cmd.add_argument("--acknowledge-sensitive-config", action="store_true")
            if action == "save":
                cmd.add_argument("--expected-revision", type=int)
            else:
                for name in ("lab-parameters", "clab-lab-profile", "fabrics", "lab-design", "lab-template-origin"):
                    cmd.add_argument("--" + name)
        cmd.set_defaults(func=run)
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
        p.add_argument('--lab-design', help='Optional JSON or YAML file with hosts, QEMU allocations, resources and Lite preset (minimum or recommended)')
        p.add_argument('--lab-template-origin', help='Optional fixed template origin JSON exported with the parameter snapshot')
        if name == "plan":
            p.add_argument("--lab-composition", help="LabComposition YAML validated by project lab-composition check")
            p.add_argument("--accept-composition", help="Confirmation hash from project lab-composition check")
        else:
            p.set_defaults(lab_composition=None, accept_composition=None)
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
