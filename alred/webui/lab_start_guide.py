"""Ephemeral terminal instructions. Never run a command or store a login here."""

from pathlib import Path
import shlex

from .lab_projects import fail


def login_step(payload):
    from ..ssh_bastion import BastionError, load, name, valid_host

    if payload["server"]["transport"] == "local":
        return dict(login="local")
    connection = payload["server_connection"]
    if not connection["cli_allowed"]:
        return dict(login="web")
    record = connection["record"]
    try:
        document, digest = load(Path(record["source_path"]))
    except (OSError, BastionError):
        fail("SSH 経路を再確認してください。")
    if digest != record["source_sha256"]:
        fail("SSH 経路が変わりました。起動前確認を再実施してください。")
    profile = document["ssh_profiles"][record["profile_id"]]
    if "server_via" in profile:
        return dict(login="jump")
    user = connection["username"]
    if not name(user) or not valid_host(profile["host"]):
        fail("SSH のユーザーと接続先を再確認してください。")
    return dict(
        login="ssh",
        login_cli=shlex.join(
            [
                "ssh",
                "-o",
                "StrictHostKeyChecking=yes",
                "-p",
                str(profile["port"]),
                "-l",
                user,
                "--",
                profile["host"],
            ]
        ),
    )


def require_kind_handoff(data, payload, admin, confirmed):
    """Require the same preflight as managed launch, plus an explicit external handoff."""
    from ..lab_kind_options import permitted
    from ..lab_kind_runtime import approval
    from ..lab_lifecycle import startup_hash
    from ..lab_start_resources import readiness

    if not admin or not confirmed:
        fail("kind の手動起動にはシステム管理者による手動管理の確認が必要です。", 403)
    access = data.get("kind_access") or {}
    profile = next(
        (
            p
            for p in payload["server"].get("kind_profiles", [])
            if p["id"] == access.get("profile") and permitted(p, payload["project"])
        ),
        None,
    )
    if (
        not profile
        or profile["mode"] != "direct"
        or access.get("mode") != "direct"
        or readiness(data)["state"] != "CHECKS_PASSED"
        or data["startup_hash"] != startup_hash(data)
        or approval(data, profile)
        or data["runtime"].get("state") != "NOT_STARTED"
    ):
        fail("kind の起動条件と専用サーバーの直接取得設定を確認してください。")


def kind_command(report):
    """Use the inspected execution copy. Fail closed on a changed daemon, topology or tag."""
    from ..lab_kind_runtime import LABEL

    quote = shlex.quote
    context = report["context"]
    images = report["images"]
    steps = [
        "unset DOCKER_CONTEXT KIND_EXPERIMENTAL_DOCKER_NETWORK HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy",
        "export DOCKER_HOST=unix:///var/run/docker.sock",
        "printf '%s\\n' "
        + quote(context["topology_sha256"] + "  topology.clab.yaml")
        + " | sha256sum -c -",
        "test \"$(docker info --format '{{.ID}}')\" = " + quote(images["daemon_id"]),
        "nets=$(docker network ls --format '{{.Name}}' --filter 'name=^kind$')",
        'test -z "$nets"',
        f"clusters=$(docker ps -aq --filter label={LABEL})",
        'test -z "$clusters"',
    ]
    for ref, item in sorted(images["images"].items()):
        steps.append(
            "test \"$(docker image inspect --format '{{.Id}}' -- "
            + quote(ref)
            + ')" = '
            + quote(item["id"])
        )
    steps.append("containerlab deploy -t topology.clab.yaml")
    return (
        "cd "
        + quote(context["execution_directory"])
        + " && (\n  "
        + " &&\n  ".join(steps)
        + "\n)"
    )
