"""Fixed direct-push input preparation shared by Web adapters and CLI filters."""

from pathlib import Path
import tempfile

from .collection_catalog import encoded, sha, name
from .constants import PUSH_CONFIG_EXCLUDE_LINE_PREFIXES_MAP
from .managed_config import load_cli_error_allowlist, redact_config_command


class DirectConfigPlanError(ValueError):
    code = "DIRECT_CONFIG_PLAN_INPUT"


def prepare(
    hosts,
    configs,
    *,
    username,
    force=False,
    include_line_vty_config=False,
    ignore_all_cli_errors=False,
    allow_cli_error_patterns=None,
):
    """No connection, save, evaluator or automatic rollback is performed here."""
    from .cli import prepare_push_config_dir_lines

    if (
        not isinstance(username, str)
        or not username.strip()
        or any(ord(c) < 32 for c in username)
    ):
        raise DirectConfigPlanError("機器ユーザー名を確認してください。")
    if (
        not hosts
        or len({h["hostname"] for h in hosts}) != len(hosts)
        or any(h.get("device_type") != "nxos" for h in hosts)
    ):
        raise DirectConfigPlanError("重複のない NX-OS 対象を指定してください。")
    if set(configs) != {h["hostname"] for h in hosts}:
        raise DirectConfigPlanError(
            "Config は対象ホストと完全一致させてください。余分・不足のファイルは投入しません。"
        )
    if any(
        type(v) is not bool
        for v in (force, include_line_vty_config, ignore_all_cli_errors)
    ):
        raise DirectConfigPlanError("投入 option の型が不正です。")
    if force and include_line_vty_config:
        raise DirectConfigPlanError(
            "--force と --include-line-vty-config は同時指定できません。"
        )
    if any(
        not isinstance(v, str) or len(v.encode()) > 2 * 1024**2 or "\x00" in v
        for v in configs.values()
    ):
        raise DirectConfigPlanError(
            "Config は各 2 MiB 以下の UTF-8 text にしてください。"
        )
    if sum(len(v.encode()) for v in configs.values()) > 64 * 1024**2:
        raise DirectConfigPlanError("Config の合計が 64 MiB を超えています。")
    if ignore_all_cli_errors and allow_cli_error_patterns is not None:
        raise DirectConfigPlanError(
            "CLI error 許可ルールと全エラー無視は同時指定できません。"
        )
    options = dict(
        force=force,
        include_line_vty_config=include_line_vty_config,
        ignore_all_cli_errors=ignore_all_cli_errors,
    )
    result = {}
    with tempfile.TemporaryDirectory(prefix="alred-direct-plan-") as directory:
        root = Path(directory)
        allowlist = []
        if allow_cli_error_patterns is not None:
            if (
                not isinstance(allow_cli_error_patterns, str)
                or len(allow_cli_error_patterns.encode()) > 2 * 1024**2
            ):
                raise DirectConfigPlanError(
                    "CLI error 定義は 2 MiB 以下の YAML にしてください。"
                )
            from .evidence_yaml import load_manifest

            # Reject ambiguous YAML before invoking the existing rule compiler.
            load_manifest(allow_cli_error_patterns.encode())
            path = root / "allow-errors.yaml"
            path.write_text(allow_cli_error_patterns, encoding="utf-8")
            path.chmod(0o600)
            allowlist = load_cli_error_allowlist(path)
        for host in sorted(hosts, key=lambda h: h["hostname"]):
            hostname = name(host["hostname"])
            path = root / (hostname + ".cfg")
            path.write_text(configs[hostname], encoding="utf-8")
            path.chmod(0o600)
            prepared, findings = prepare_push_config_dir_lines(
                path,
                device_type="nxos",
                login_username=username,
                force=force,
                include_line_vty_config=include_line_vty_config,
            )
            prefixes = PUSH_CONFIG_EXCLUDE_LINE_PREFIXES_MAP["nxos"]
            commands = [
                line
                for line in prepared
                if not any(line.lstrip().startswith(prefix) for prefix in prefixes)
            ]
            result[hostname] = dict(
                address=host["ip"],
                source_sha256=sha(configs[hostname].encode()),
                commands=commands,
                commands_sha256=sha(encoded(commands)),
                count=len(commands),
                status="READY" if commands else "NO_CHANGE",
                connection_protection=findings,
                excluded_prefix_lines=len(prepared) - len(commands),
                display_commands=[redact_config_command(line)[0] for line in commands],
            )
    document = dict(
        schema_version=1,
        kind="DirectConfigPlan",
        username=username,
        options=options,
        allow_cli_error_patterns_sha256=sha(allow_cli_error_patterns.encode())
        if allow_cli_error_patterns is not None
        else None,
        allow_rule_ids=[rule["id"] for rule in allowlist],
        hosts=result,
    )
    return dict(document, id=sha(encoded(document)))


def validate(plan, hosts, configs, *, username, **options):
    current = prepare(hosts, configs, username=username, **options)
    if current != plan:
        raise DirectConfigPlanError(
            "対象・機器ユーザー名・Config・保護 option が確認後に変わりました。再確認してください。"
        )
    return current
