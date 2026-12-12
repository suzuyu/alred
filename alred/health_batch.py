"""Portable sequential Fabric Health collection; no Web session or job database."""
import copy
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets

import yaml

from .fabric_collection import partition, policy, sequential
from .project import Project, ProjectError
from .inventory_export import write_export
from .operation import OperationError
from .collection_control import CollectionStopped


def register(subparsers):
    parser = subparsers.add_parser('batch', help='Collect independent Health results for explicitly selected Fabrics')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--project-dir', help='Published Project root')
    source.add_argument('--manifest', help='Fixed Health batch command manifest from Web preview')
    parser.add_argument('--fabric-id', action='append', default=[], help='Fabric ID (repeatable; required for before)')
    parser.add_argument('--target-hosts')
    parser.add_argument('--target-hosts-match', choices=['exact', 'contains'], default=None)
    parser.add_argument('--phase', choices=['before', 'after'], default='before')
    parser.add_argument('--purpose', choices=['inspection', 'change'], default='inspection')
    parser.add_argument('--before-id', help='Immutable CLI batch ID for after')
    parser.add_argument('--profile', action='append')
    parser.add_argument('--extra-show-command', action='append')
    parser.add_argument('--workers', type=int, default=5)
    parser.add_argument('--username')
    parser.add_argument('--ask-pass', action='store_true')
    parser.add_argument('--ask-become-pass', action='store_true')
    parser.add_argument('--ssh-port', type=int, default=22)
    parser.set_defaults(func=run)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_document(document):
    project = Project(document['project_dir'])
    state = project.inspect()
    project.capacity(8 * 1024**2)
    if state['pending'] or state['current'] != document['inventory_revision']:
        raise ProjectError('PROJECT_COLLECTION_CHANGED', '公開台帳が変更されています。新しい条件で確認してください。')
    if len(document['fabrics']) > 1:
        current = policy(project)
        if document.get('policy') is None:
            document['policy'] = current
        if not current['allow_multi_fabric_collection'] or current != document['policy']:
            raise ProjectError('PROJECT_EXECUTION_POLICY_CHANGED', '一括収集ポリシーが変更されています。再確認してください。')


def run_manifest(document, credentials, checkpoint=lambda: None):
    from .cli import build_parser
    if document.get('schema_version') != 1 or not document.get('fabrics'):
        raise ProjectError('PROJECT_COLLECTION_INPUT', '一括収集 manifest の形式を確認してください。')
    def check():
        check_document(document)
        checkpoint()
    def one(entry):
        words = entry['argv']
        if words[:2] not in [['health-check','before'], ['health-check','after']]:
            raise ProjectError('PROJECT_COLLECTION_INPUT', 'manifest には Health before／after のみ指定できます。')
        args = build_parser().parse_args(words)
        if not args.collect or args.transport != 'ssh' or not 1 <= (args.workers or 5) <= 32:
            raise ProjectError('PROJECT_COLLECTION_INPUT', 'SSH 収集と全体 workers 1〜32 を指定してください。')
        args.username = credentials['username']
        args.password = credentials['password']
        args.enable_secret = credentials.get('enable_secret', '')
        args.ask_pass = args.ask_become_pass = False
        args._runtime_credentials_only = True
        args._collection_checkpoint = check
        try:
            code = args.func(args) or 0
            return dict(id=entry['id'], state='succeeded' if code in (0, 1, 3, 4) else 'failed', exit_code=code)
        except SystemExit as exc:
            if exc.code == 130:
                raise
            if exc.code in (None, 0):
                return dict(id=entry['id'], state='succeeded', exit_code=0)
            return dict(id=entry['id'], state='failed', exit_code=exc.code, error='HEALTH_COLLECTION_FAILED')
    return sequential(document['fabrics'], one, check)


def batch_exit_code(results):
    if any(r["state"] != "succeeded" for r in results):
        return 2
    codes = {r.get("exit_code", 0) for r in results}
    return next((code for code in (2, 3, 4, 1) if code in codes), 0)


def prepare(args):
    project = Project(args.project_dir)
    state = project.inspect()
    if not state['current'] or state['pending']:
        raise ProjectError('PROJECT_COLLECTION_INPUT', '公開済み台帳が必要です。')
    before = None
    if args.phase == 'after':
        if not args.before_id or not all(c in 'abcdef0123456789' for c in args.before_id) or len(args.before_id) != 32:
            raise ProjectError('PROJECT_COLLECTION_INPUT', 'CLI before の batch ID を指定してください。')
        before_root = project.path('operations/batches/' + args.before_id)
        before = json.loads((before_root / 'batch.json').read_text())
        if before['purpose'] != 'change' or before['inventory_revision'] != state['current'] or any(r['state'] != 'succeeded' for r in before['results']):
            raise ProjectError('PROJECT_COLLECTION_INPUT', '同じ台帳版の完了した変更前 batch を指定してください。')
        groups = before['groups']
        if args.fabric_id and set(args.fabric_id) != {g['id'] for g in groups}:
            raise ProjectError('PROJECT_COLLECTION_INPUT', 'after の Fabric は before を継承してください。')
        if args.target_hosts and set(args.target_hosts.split(',')) != {r['hostname'] for g in groups for r in g['rows']}:
            raise ProjectError('PROJECT_COLLECTION_INPUT', 'after の対象機器は before を継承してください。')
    else:
        if not args.fabric_id or not set(args.fabric_id) <= {f['id'] for f in state['fabrics']}:
            raise ProjectError('PROJECT_COLLECTION_INPUT', '--fabric-id で公開済み Fabric を明示してください。')
        selected = [r for r in state['rows'] if set(r['fabric_ids']) & set(args.fabric_id)]
        if args.target_hosts:
            names = args.target_hosts.split(',')
            if (args.target_hosts_match or 'exact') == 'exact' and not set(names) <= {r['hostname'] for r in selected}:
                raise ProjectError('PROJECT_COLLECTION_INPUT', '選択 Fabric 外のホストは指定できません。')
            selected = [r for r in selected if any(n == r['hostname'] if (args.target_hosts_match or 'exact') == 'exact' else n in r['hostname'] for n in names)]
        groups = partition(selected, state['fabrics'])
    if not groups or any(r['device_type'] != 'nxos' for g in groups for r in g['rows']):
        raise ProjectError('PROJECT_COLLECTION_INPUT', 'NX-OS の対象機器を選択してください。')
    current_policy = policy(project)
    if len(groups) > 1 and not current_policy['allow_multi_fabric_collection']:
        raise ProjectError('PROJECT_EXECUTION_POLICY', 'Project の複数 Fabric 収集が許可されていません。')
    if not 1 <= args.workers <= 32 or not 1 <= args.ssh_port <= 65535:
        raise ProjectError('PROJECT_COLLECTION_INPUT', 'workers 1〜32、SSH port 1〜65535 を指定してください。')
    ident = secrets.token_hex(16)
    folder = project.path('operations/batches/' + ident)
    project.capacity(64 * 1024**2)
    folder.mkdir(parents=True, mode=0o700)
    commands = []
    for group in groups:
        child = folder / group['id']
        child.mkdir(mode=0o700)
        if before:
            old = next(e for e in before['fabrics'] if e['id'] == group['id'])
            for name, expected in before['hashes'].items():
                relative = Path(name)
                if relative.is_absolute() or '..' in relative.parts:
                    raise ProjectError('PROJECT_COLLECTION_INPUT', 'before の保存先が不正です。')
                source = project.path('operations/batches/' + args.before_id + '/' + name)
                if digest(source) != expected:
                    raise ProjectError('PROJECT_COLLECTION_CHANGED', 'before 成果物が変更されています。')
                if name.startswith(group['id'] + '/operations/'):
                    target = folder / name
                    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                    import shutil
                    with source.open('rb') as src, target.open('xb') as dst:
                        os.chmod(target, 0o600)
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                        dst.flush()
                        os.fsync(dst.fileno())
                    if digest(target) != expected:
                        raise ProjectError('PROJECT_COLLECTION_CHANGED', 'before がコピー中に変更されました。')
            for metadata in (child / 'operations').glob('live/*/*/*/*/metadata.yaml'):
                value = yaml.safe_load(metadata.read_text())
                value['spec']['output_root'] = str(metadata.parent)
                project.write(metadata.relative_to(project.root).as_posix(), yaml.safe_dump(value, sort_keys=False))
            argv = copy.copy(old['argv'])
            if getattr(args, 'extra_show_command', None) is not None:
                from .health.role_commands import extra_show_commands
                inherited = [argv[i + 1] for i, word in enumerate(argv) if word == '--extra-show-command']
                if extra_show_commands(args.extra_show_command) != extra_show_commands(inherited):
                    raise ProjectError('PROJECT_COLLECTION_INPUT', 'after の追加コマンドは before から継承します。')
            argv[1] = 'after'
            if '--purpose' in argv:
                at = argv.index('--purpose'); del argv[at:at+2]
            argv = [v.replace(str(before_root), str(folder)) for v in argv]
            # Inputs fixed by before remain available at their original immutable paths.
            argv = [v.replace(str(folder / group['id'] / 'hosts.yaml'), str(before_root / group['id'] / 'hosts.yaml')) for v in argv]
        else:
            hosts = project.path('fabrics/' + group['id'] + '/hosts.yaml')
            write_export(child / 'hosts.yaml', hosts.read_bytes())
            argv = ['health-check', 'before', '--collect', '--transport', 'ssh', '--purpose', args.purpose,
                    '--change-id', 'BATCH-' + ident + '-' + hashlib.sha256(group['id'].encode()).hexdigest()[:8],
                    '--hosts', str(child / 'hosts.yaml'), '--operations-root', str(child / 'operations'),
                    '--workers', str(args.workers), '--ssh-port', str(args.ssh_port),
                    '--target-hosts', ','.join(r['hostname'] for r in group['rows']), '--target-hosts-match', 'exact']
            for command in getattr(args, 'extra_show_command', None) or []:
                argv += ['--extra-show-command', command]
            for profile in args.profile or ['network-baseline-nxos']:
                argv += ['--profile', profile]
            for name in ['roles', 'sites', 'description-rules', 'mappings']:
                candidates = [project.path('fabrics/' + group['id'] + '/' + name + '.yaml'), project.path('settings/' + name + '.yaml')]
                selected = next((p for p in candidates if p.is_file()), None)
                if selected:
                    argv += ['--' + name, str(selected)]
        commands.append(dict(id=group['id'], argv=argv))
    document = dict(schema_version=1, id=ident, project_dir=str(project.root), inventory_revision=state['current'], policy=current_policy,
                        purpose='after' if before else args.purpose, groups=groups, fabrics=commands)
    write_export(folder / 'request.json', json.dumps(document, ensure_ascii=False).encode())
    return folder, document


def run(args):
    try:
        if args.manifest:
            document = json.loads(Path(args.manifest).read_text())
            folder = None
        else:
            folder, document = prepare(args)
        check_document(document)
        first = document['fabrics'][0]['argv']
        fixed_username = first[first.index('--username') + 1] if '--username' in first else None
        credentials = dict(username=args.username or fixed_username or os.environ.get('ALRED_USERNAME') or input('Device username: '), password=getattr(args, 'password', None) or getpass.getpass('Device password: '))
        if args.ask_become_pass:
            credentials['enable_secret'] = getattr(args, 'enable_secret', None) or getpass.getpass('Enable secret: ')
        results = run_manifest(document, credentials)
        if folder:
            document['results'] = results
            document['hashes'] = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*') if p.is_file() and not p.is_symlink()}
            write_export(folder / 'batch.json', json.dumps(document, ensure_ascii=False).encode())
            print(json.dumps(dict(batch_id=document['id'], results=results, directory=str(folder)), ensure_ascii=False))
        return batch_exit_code(results)
    except (ProjectError, OperationError, CollectionStopped, OSError, ValueError, KeyError) as exc:
        print(f"[{getattr(exc, 'code', 'PROJECT_COLLECTION_INPUT')}] {exc}")
        raise SystemExit(2) from None
