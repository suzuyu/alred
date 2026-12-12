"""CLI prompts and lifetime for explicitly selected SSH routes."""

from contextlib import contextmanager
from getpass import getpass
from pathlib import Path

from .ssh_bastion import Credentials, Session, load, fail
from .project import Project


def add_arguments(parser):
    parser.add_argument(
        "--ssh-bastion-profiles",
        help="SSH profile/route definition YAML; no inline passwords",
    )
    parser.add_argument(
        "--ssh-bastion-route",
        help="Explicit single-hop SSH route ID; no direct fallback",
    )
    parser.add_argument(
        "--bastion-auth",
        choices=["stored-key", "runtime-password"],
        help="Bastion authentication method (default: selected profile)",
    )
    parser.add_argument(
        "--bastion-username",
        help="Bastion login username for runtime-password; separate from device username",
    )
    parser.add_argument(
        "--ask-bastion-user", action="store_true", help="Prompt for bastion username"
    )
    parser.add_argument(
        "--ask-bastion-pass",
        action="store_true",
        help="Prompt for bastion password without echo",
    )
    parser.add_argument(
        "--ask-bastion-key-passphrase",
        action="store_true",
        help="Prompt for encrypted bastion private-key passphrase",
    )


def project_id():
    cwd = Path.cwd()
    for directory in (cwd, *cwd.parents):
        if (directory / "project.yaml").exists() or (
            directory / "project.yaml"
        ).is_symlink():
            project = Project(directory)
            with project.locked(readonly=True) as db:
                return project.meta(db)["id"]
    return None


@contextmanager
def configured(args, *, purpose="bastion", project_identity=None):
    if purpose not in {'bastion', 'server'}:
        fail('SSH session の用途が不正です。')
    # Private in-process worker handoff; never accepted as a CLI option or API field.
    trusted = getattr(args, "_trusted_bastion", None)
    if trusted is not None:
        session, record = trusted
        if purpose == 'server' and getattr(session, 'purpose', None) != 'server':
            fail('server 用途の SSH session が必要です。')
        args._ssh_bastion_session, args._ssh_bastion_record = session, record
        try:
            yield session
        finally:
            del args._ssh_bastion_session
            del args._ssh_bastion_record
        return
    path, route = (
        getattr(args, "ssh_bastion_profiles", None),
        getattr(args, "ssh_bastion_route", None),
    )
    extra = any(
        getattr(args, k, None)
        for k in (
            "bastion_auth",
            "bastion_username",
            "ask_bastion_user",
            "ask_bastion_pass",
            "ask_bastion_key_passphrase",
        )
    )
    if not path and not route and not extra:
        yield None
        return
    if getattr(args, "no_collect_raw_check", False):
        fail("保存済みログだけの確認では SSH 踏み台 option は指定できません。")
    if not path or not route:
        fail("--ssh-bastion-profiles と --ssh-bastion-route を両方指定してください。")
    if getattr(args, "transport", "ssh") not in {"ssh", "auto"}:
        fail("SSH 踏み台では --transport ssh または auto を指定してください。")
    if getattr(args, "bastion_username", None) and getattr(
        args, "ask_bastion_user", False
    ):
        fail("--bastion-username と --ask-bastion-user は併用できません。")
    path = Path(path).absolute()
    document, digest = load(path)
    if route not in document["ssh_routes"]:
        fail("SSH 踏み台 route が登録されていません。")
    profile = document["ssh_profiles"][document["ssh_routes"][route]["hops"][0]]
    if purpose not in profile['purposes']:
        fail('選択した SSH profile では ' + purpose + ' 用途が許可されていません。')
    method = getattr(args, "bastion_auth", None) or profile["default_auth_method"]
    if method not in profile["allowed_auth_methods"]:
        fail("選択した認証方式は踏み台で許可されていません。")
    username, password, passphrase = None, None, None
    try:
        if method == "runtime-password":
            if not getattr(args, "ask_bastion_pass", False) or getattr(
                args, "ask_bastion_key_passphrase", False
            ):
                fail(
                    "runtime-password は --ask-bastion-pass が必要です。鍵 passphrase とは併用できません。"
                )
            username = (
                input("Bastion username: ")
                if getattr(args, "ask_bastion_user", False)
                else getattr(args, "bastion_username", None)
            )
            if not username:
                fail(
                    "--bastion-username または --ask-bastion-user で踏み台ユーザーを指定してください。"
                )
            password = getpass("Bastion password: ")
        else:
            if any(
                getattr(args, k, None)
                for k in ("bastion_username", "ask_bastion_user", "ask_bastion_pass")
            ):
                fail(
                    "stored-key は profile の username を使います。password 用 option と併用できません。"
                )
            if getattr(args, "ask_bastion_key_passphrase", False):
                passphrase = getpass("Bastion key passphrase: ")
        credentials = Credentials(method, username, password, passphrase)
        session = Session(
            document,
            route,
            path.parent,
            credentials,
            project=project_identity if project_identity is not None else project_id(),
            origin="cli",
            purpose=purpose,
        )
    except EOFError:
        fail("踏み台認証の対話入力を完了できませんでした。")
    finally:
        password, passphrase = None, None
    try:
        args._ssh_bastion_session = session
        args._ssh_bastion_record = dict(
            session.description(), source_path=str(path), source_sha256=digest
        )
        yield session
    finally:
        try:
            session.close()
        finally:
            del args._ssh_bastion_session
            del args._ssh_bastion_record


@contextmanager
def health_configured(args, workspace):
    """Keep the before route fixed without persisting temporary credentials."""
    from .health.execution_context import (
        HealthExecutionContextError,
        load_health_execution_context,
        verify_source_file,
    )

    context = load_health_execution_context(workspace.operation_root)
    collection = (context["spec"].get("collection") or {}) if context else {}
    fixed = collection.get("ssh_bastion")
    supplied = any(
        getattr(args, name, None)
        for name in (
            "ssh_bastion_profiles",
            "ssh_bastion_route",
            "bastion_auth",
            "bastion_username",
            "ask_bastion_user",
            "ask_bastion_pass",
            "ask_bastion_key_passphrase",
        )
    )
    if not args.collect and supplied:
        fail("SSH 踏み台 option は --collect の機器収集で指定してください。")
    if fixed:
        if not args.collect:
            raise HealthExecutionContextError(
                "固定された踏み台経路をログ入力へ変更できません。"
            )
        route = getattr(args, "ssh_bastion_route", None)
        if route is not None and route != fixed["route_id"]:
            raise HealthExecutionContextError(
                "SSH 踏み台 route が before と一致しません。"
            )
        args.ssh_bastion_profiles = verify_source_file(
            {
                "path": fixed["source_path"],
                "sha256": "sha256:" + fixed["source_sha256"].removeprefix("sha256:"),
            },
            getattr(args, "ssh_bastion_profiles", None),
            label="SSH bastion profiles",
        )
        args.ssh_bastion_route = fixed["route_id"]
    elif context and supplied:
        raise HealthExecutionContextError(
            "before にない SSH 踏み台経路は追加できません。"
        )
    with configured(args) as session:
        if fixed:
            current = args._ssh_bastion_record
            # A relocated, identical definition is allowed only if the effective
            # route, trust file, project, and origin all remain identical.
            if any(current.get(k) != v for k, v in fixed.items() if k != "source_path"):
                raise HealthExecutionContextError(
                    "SSH 踏み台の定義・ホスト鍵・実行範囲が before と一致しません。"
                )
        yield session


def mutation_route(function):
    """CLI lifetime only; existing executor/confirmation/locks remain unchanged."""
    from functools import wraps

    @wraps(function)
    def wrapped(args):
        with configured(args):
            return function(args)

    return wrapped


def validate_targets(args, hosts, ssh_options, logger):
    route = getattr(args, "_ssh_bastion_session", None)
    if route is None:
        return
    import json

    for host in hosts:
        options = host.get("_ssh_options") or ssh_options()
        if options.get("sock") is not None or options.get("ssh_config_file"):
            fail("SSH route は既存 socket／SSH config と併用できません。")
        route.authorize(host["ip"], int(options.get("port", 22)))
    logger.info("SSH ROUTE %s", json.dumps(args._ssh_bastion_record, sort_keys=True))


@contextmanager
def managed_configured(args, workspace, inventory, connect, ssh_options):
    """Inherit before for approved mutation; authenticate again for each phase."""
    from .managed_route import RouteConnections
    from .health.execution_context import load_health_execution_context, verify_source_file

    context = load_health_execution_context(workspace.operation_root)
    collection = ((context or {}).get("spec", {}).get("collection") or {})
    direct_options = {}
    if collection.get("ssh_known_hosts"):
        keys = verify_source_file(collection["ssh_known_hosts"], None, label="ssh_known_hosts")
        direct_options.update(ssh_strict=True, system_host_keys=False, alt_host_keys=True, alt_key_file=keys)
    if collection.get("ssh_port") is not None:
        direct_options["port"] = collection["ssh_port"]
    if direct_options:
        for host in inventory.values():
            host["_ssh_options"] = {**(host.get("_ssh_options") or ssh_options()), **direct_options}
    had_collect = hasattr(args, 'collect')
    prior = getattr(args, 'collect', None)
    args.collect = True
    try:
        with health_configured(args, workspace) as session:
            if session is None:
                yield None
            else:
                with RouteConnections(session, args._ssh_bastion_record, inventory, connect, ssh_options) as routed:
                    routed.verify(workspace)
                    yield routed
    finally:
        if had_collect:
            args.collect = prior
        else:
            del args.collect
