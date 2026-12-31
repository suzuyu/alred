"""N9Kv configuration delivery for fixed Project generations and their execution copies."""

import hashlib
import json
import re

from .project import ProjectError, encoded, fail, load_text

KIND = "cisco_n9kv"
TEMPLATE = "startup-config/__clabNodeName___run.txt"
FIELD = "startup-config"
# Public bootstrap identity of the stock vrnetlab image. No operator credentials.
BOOTSTRAP = {KIND: ("admin", "admin")}


def policy(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"mode", "include_admin", "change_login"}
        or value["mode"] not in ("post_boot", "startup")
        or type(value["include_admin"]) is not bool
        or type(value["change_login"]) is not bool
        or (value["mode"] == "post_boot" and value["include_admin"])
    ):
        fail(
            "N9Kv の投入方式と初期ユーザーの設定を確認してください。",
            "PROJECT_LAB_PROFILE",
        )
    return dict(value)


def fixed_policy(root, source):
    if "lab-design.json" in source["files"]:
        design = load_text((root / "inputs/lab-design.json").read_text())
        if "delivery" in design:
            return policy(design["delivery"])
    return None


def mode(layout):
    """Reject unresolved inheritance and partial, mixed or arbitrary file references."""
    if layout.get("defaults") or layout.get("groups"):
        return "invalid"
    kind = layout.get("kinds", {}).get(KIND, {})
    choices = set()
    for name, node in layout["nodes"].items():
        if node.get("kind") != KIND:
            continue
        if FIELD in kind:
            if kind[FIELD] != TEMPLATE or FIELD in node:
                return "invalid"
            choices.add("startup")
        elif FIELD not in node:
            choices.add("post_boot")
        elif node[FIELD] == f"startup-config/{name}_run.txt":
            choices.add("legacy")
        else:
            return "invalid"
    return choices.pop() if len(choices) == 1 else "invalid"


def verify(layout, settings):
    if mode(layout) != (settings["mode"] if settings else "legacy"):
        fail(
            "起動時 Config の参照と固定した投入方式が一致しません。",
            "PROJECT_LAB_GENERATION",
        )


def _startup_routes(text, profile):
    """Replace the wrapper's initial management route after adding the upstream one."""
    from ipaddress import IPv4Address

    bridge = IPv4Address(profile["address"])
    upstream = IPv4Address(profile["gateway"])
    route = f"  ip route 0.0.0.0/0 {upstream}"
    lines = text.splitlines(keepends=True)
    sections = [
        i for i, line in enumerate(lines)
        if not line[0].isspace() and " ".join(line.lower().split()) == "vrf context management"
    ]
    if (len(sections) != 1 or bridge == upstream
            or lines[sections[0]+1:sections[0]+2] != [route + "\n"]):
        fail("管理 VRF の上流 Gateway を確認してください。", "PROJECT_LAB_PROFILE")
    lines.insert(sections[0] + 2, f"  no ip route 0.0.0.0/0 {bridge}\n")
    return "".join(lines)


def finalize(project, root, source, topology, management):
    settings = fixed_policy(root, source)
    if not settings:
        return
    layout = topology["topology"]
    kind = layout["kinds"][KIND]
    if mode(layout) != "legacy":
        fail(
            "起動時 Config が profile から継承されています。指定を解除してください。",
            "PROJECT_LAB_PROFILE",
        )
    output = root / "generated"

    def write(path, value):
        project.write(path.relative_to(project.root).as_posix(), value)

    import yaml
    from .project import yml

    for name, node in layout["nodes"].items():
        if node.get("kind") != KIND:
            continue
        path = output / node.pop(FIELD)
        text = path.read_text()
        if settings["mode"] == "startup" and "external" in management:
            text = _startup_routes(text, management["external"]["profile"])
        if settings["include_admin"]:
            image = node.get("image", kind["image"])
            if image.split("@")[0].split("/")[-1].split(":")[0] not in (
                "cisco_n9kv",
                "n9kv",
            ):
                fail(
                    "この Image の初期認証は未確認です。初期ユーザーの明示を解除してください。",
                    "PROJECT_LAB_IMAGE",
                )
            if re.search(r"(?im)^\s*(?:no\s+)?username\s+", text):
                fail("既存のユーザー設定が競合しています。", "PROJECT_LAB_PROFILE")
            user, password = BOOTSTRAP[KIND]
            line = f"username {user} password 0 {password} role network-admin\n"
            # Insert before any terminating 'end' and outside interface sections.
            text = line + text
        if settings["mode"] == "startup":
            write(path, text)
    if settings["mode"] == "startup":
        kind[FIELD] = TEMPLATE
    verify(layout, settings)
    write(output / "topology.clab.yaml", yaml.safe_dump(topology, sort_keys=False))
    # Composition may also have changed the original transformed files.
    manifest = output / "lab-transform-manifest.yaml"
    document = load_text(manifest.read_text())
    for device in document["spec"]["devices"]:
        path = output / FIELD / (device["hostname"] + "_run.txt")
        device["output_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    write(manifest, yml(document))


def fingerprint(topology, hosts_hash, hashes, change_login, binding):
    """Only the runtime name is substituted when an execution copy is created."""
    identity = {k: binding[k] for k in ("project_id", "lab_id", "generation_id")}
    return hashlib.sha256(
        encoded(
            dict(
                identity=identity,
                topology=dict(topology, name=identity["lab_id"]),
                configs=hashes,
                hosts=hosts_hash,
                change_login=change_login,
            )
        ).encode()
    ).hexdigest()


def check_execution(args, hosts, targets):
    """Authenticate the selected operations against the values from the review screen."""
    from pathlib import Path
    from .lab_bundle_inspect import manifest, unique
    from .clab_runtime import ClabApplyError

    def read(path):
        resolved = path.absolute()
        if (
            resolved.resolve() != resolved
            or not resolved.is_file()
            or resolved.stat().st_size > 2 * 1024**2
        ):
            raise ValueError()
        return resolved.read_bytes()

    try:
        directory = Path(args.topology).absolute().parent
        if (
            not targets
            or args.lab_transform_manifest
            or args.file_hostname_include
            or args.file_suffix != "_run.txt"
            or args.target_hosts_match != "exact"
            or args.ignore_all_cli_errors
            or args.allow_cli_error_pattern
            or args.write_memory
            or getattr(args, "allow_hostname_mismatch", False)
            or args.skip_connect_check
            or args.workers != 1
            or not args.fail_fast
            or Path(args.hosts).absolute() != directory / "hosts.lab.yaml"
            or Path(args.input_dir).absolute() != directory / FIELD
            or Path(args.topology).name != "topology.clab.yaml"
        ):
            raise ValueError()
        binding = json.loads(
            read(directory / "transfer-manifest.json"), object_pairs_hook=unique
        )
        runtime = binding.get("runtime_name")
        entries = manifest(
            binding,
            binding["project_id"],
            binding["lab_id"],
            binding["generation_id"],
            str(directory),
            runtime,
        )

        def checked(name):
            raw = read(directory / name)
            entry = entries[name]
            if entry["sha256"] != hashlib.sha256(raw).hexdigest() or entry[
                "size"
            ] != len(raw):
                raise ValueError()
            return raw

        topology = load_text(checked("topology.clab.yaml").decode())
        if topology["name"] != (runtime or binding["lab_id"]):
            raise ValueError()
        delivery = mode(topology["topology"])
        if delivery == "invalid":
            raise ValueError()
        hashes = {}
        for name in targets:
            node = topology["topology"]["nodes"][name]
            if (
                node["kind"] != KIND
                or hosts[name]["device_type"] != "nxos"
                or hosts[name]["ip"] != node["mgmt-ipv4"]
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", name)
            ):
                raise ValueError()
            hashes[name] = hashlib.sha256(
                checked(f"{FIELD}/{name}_run.txt")
            ).hexdigest()
        actual = fingerprint(
            topology,
            hashlib.sha256(checked("hosts.lab.yaml")).hexdigest(),
            hashes,
            args.change_lab_login,
            binding,
        )
        if actual != args.generated_lab_sha256:
            raise ValueError()
        return delivery
    except (
        ProjectError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        raise ClabApplyError(
            "生成時の対象・投入方式・Config と実行先が一致しません。④ の CLI と転送結果を確認してください。"
        ) from exc


def change_login(targets, hosts, credentials, check):
    """Never persist a replacement, echo, transport transcript or raw exception."""
    import getpass
    import logging
    import warnings
    from paramiko import SSHException
    from . import cli
    from .clab_runtime import ClabApplyError

    user = input("ラボ管理ユーザー名（admin を変更する場合は admin）: ").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,27}", user):
        raise ClabApplyError("ラボ管理ユーザー名を確認してください。")
    # Never fall back to echoed input when there is no protected terminal.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("ラボ専用の新しいパスワード: ")
            confirmation = getpass.getpass("もう一度入力: ")
    except (OSError, getpass.GetPassWarning):
        raise ClabApplyError("非表示で入力できる端末が必要です。") from None
    if (
        not re.fullmatch(r"[A-Za-z0-9_@.%+=-]{10,64}", password)
        or password != confirmation
    ):
        raise ClabApplyError(
            "パスワードを確認してください。英数字と _@.%+=- の 10～64 文字を使用できます。"
        )
    if (
        input(
            f"{len(targets)} 台の {user} に network-admin を設定し再接続します。実行しますか [yes/no]: "
        )
        != "yes"
    ):
        raise ClabApplyError("ユーザー設定を中止しました。")
    quiet = logging.Logger("lab-login")
    quiet.addHandler(logging.NullHandler())
    results = dict.fromkeys(targets, "NOT_STARTED")
    for name in sorted(targets):
        check()
        host = hosts[name]
        results[name] = "UNKNOWN"
        try:
            cli.push_config_to_host(
                host,
                *credentials(host),
                [f"username {user} password 0 {password} role network-admin"],
                quiet,
            )
            probe = cli.probe_transport_connectivity(
                host, user, password, "", quiet, "ssh", 30.0
            )
            if not probe.ok:
                break
            connection = cli.connect_to_host(host, user, password, "", quiet)
            try:
                value = connection.send_command(
                    "show user-account " + user, read_timeout=30
                )
                if not re.search(
                    r"(?im)^\s*roles?:[ \t]*(?:\S+[ \t]+)*network-admin(?:[ \t,]|$)",
                    str(value),
                ):
                    break
            finally:
                connection.disconnect()
        except (OSError, RuntimeError, ValueError, EOFError, SSHException):
            break
        results[name] = "RECONNECTED"
    return results
