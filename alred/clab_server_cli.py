"""Containerlab environment CLI; shares the bounded read-only probe with Web."""
import json
import sys

from .clab_environment import LocalProbeRunner, ProbeError, probe
from .ssh_bastion import BastionError


def run(args):
    try:
        from .ssh_bastion_cli import configured
        from .clab_ssh_probe import SSHProbeRunner
        with configured(args, purpose='server') as session:
            runner = SSHProbeRunner(session, endpoint=args.docker_endpoint) if session else LocalProbeRunner(endpoint=args.docker_endpoint)
            result = probe(runner, server_id=args.server_id,
                           revision=args.server_revision, endpoint=args.docker_endpoint)
            if session:
                result['ssh_server'] = session.description()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['state'] == 'CONFIRMED' else 2
    except (ProbeError, BastionError) as exc:
        print(json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2


def inspect_image(args):
    from .clab_image_archive import inspect_archive
    from .clab_servers import ServerError
    try:
        result = inspect_archive(args.archive, maximum_archive_bytes=args.max_archive_bytes,
                                 maximum_content_bytes=args.max_content_bytes)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ServerError as exc:
        print(json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    except OSError:
        print(json.dumps(dict(code='CLAB_IMAGE_STORAGE', message='Image archive の file と読取権限を確認してください。'), ensure_ascii=False), file=sys.stderr)
        return 2


def add_parser(subparsers):
    parser = subparsers.add_parser('clab-server', help='Inspect Containerlab execution server environment')
    commands = parser.add_subparsers(dest='clab_server_command', required=True)
    from .lab_template_cli import add_parser as templates
    templates(commands)
    from .lab_management_cli import add_parser as management
    management(commands)
    from .clab_setup import add_parser as setup
    setup(commands)
    from .clab_registry_cli import add_parser as registry
    registry(commands)
    from .clab_image_cli import add_parser as images
    images(commands)
    from .clab_image_import import add_parser as imports
    imports(commands)
    from .clab_image_load_cli import add_parser as image_preview
    image_preview(commands)
    from .clab_image_install_cli import add_parser as image_install
    image_install(commands)
    from .lab_transfer_cli import add_parser as transfers
    transfers(commands)
    inspect = commands.add_parser('image-inspect', help='Inspect one Docker-save image archive without Docker, extraction, load or execution')
    inspect.add_argument('--archive', required=True, help='Local .tar or .tar.gz from docker image save')
    inspect.add_argument('--max-archive-bytes', type=int, default=64 * 1024**3)
    inspect.add_argument('--max-content-bytes', type=int, default=128 * 1024**3)
    inspect.set_defaults(func=inspect_image)
    check = commands.add_parser('probe', help='Read Containerlab/Docker versions and images locally or on a shared SSH route server (requires server purpose); never deploy or pull')
    check.add_argument('--server-id', default='local')
    check.add_argument('--server-revision', type=int, default=1)
    check.add_argument('--docker-endpoint', default='unix:///var/run/docker.sock')
    from .ssh_bastion_cli import add_arguments
    add_arguments(check)
    check.set_defaults(func=run)
