"""Deterministic Health Check command groups derived from role policy."""

from __future__ import annotations

from typing import Any, Mapping
import re

from .commands import OVERLAY_COMMAND_IDS
from .roles import RoleResolutionError


VTEP_COMMAND_IDS = OVERLAY_COMMAND_IDS
EVPN_RR_COMMAND_IDS = {
    "bgp_l2vpn_evpn_summary",
    "bgp_l2vpn_evpn",
}
BASE_COLLECT_COMMAND_IDS = {
    "running_config",
}
RUNNING_CONFIG_PLAN_COMMENTS = (
    "# Base collection: executed once; "
    "output: raw/config/<hostname>_run.txt|json",
    "# show running-config",
)


def _ordered_command_ids(
    command_ids: set[str] | list[str],
) -> list[str]:
    """Keep base LLDP first, then retain deterministic command ordering."""
    selected = set(command_ids)
    return [
        *(["lldp_neighbors_detail"] if "lldp_neighbors_detail" in selected else []),
        *(
            identifier
            for identifier in sorted(selected)
            if identifier != "lldp_neighbors_detail"
        ),
    ]


def _nxos_role_command_groups(
    effective_profile: Mapping[str, Any],
    role_config: Mapping[str, Any] | None,
) -> dict[str, list[str]]:
    """Build collect groups while preserving v1/all-host compatibility."""
    commands = effective_profile["spec"].get("collectors", {}).get("nxos", {}).get(
        "commands", []
    )
    by_id = {
        str(item["id"]): str(item["command"])
        for item in commands
        if item["id"] not in BASE_COLLECT_COMMAND_IDS
    }
    if role_config is None or int(role_config.get("schema_version", 1)) == 1:
        return {
            "device_type:nxos": [
                by_id[key] for key in _ordered_command_ids(list(by_id))
            ]
        }

    base_ids = {
        key for key in by_id if key not in OVERLAY_COMMAND_IDS
        or any(item["id"] == key and item.get("required") for item in commands)
    }
    groups: dict[str, list[str]] = {
        "device_type:nxos": [
            by_id[key]
            for key in _ordered_command_ids(base_ids)
        ]
    }
    for role, rule in role_config.get("role_detection", {}).items():
        functions = rule.get("functions", {})
        selected: set[str] = set(rule.get("collect_overlay_commands", []))
        if "vtep" in functions:
            selected.update(VTEP_COMMAND_IDS)
        if "evpn-route-reflector" in functions:
            selected.update(EVPN_RR_COMMAND_IDS)
        groups[f"device_type:nxos:role:{role}"] = [
            by_id[key] for key in sorted(selected) if key in by_id
        ]
    return groups


def build_role_command_groups(effective_profile, role_config):
    groups = _nxos_role_command_groups(effective_profile, role_config)
    for platform, collector in effective_profile["spec"].get("collectors", {}).items():
        if platform == "nxos":
            continue
        by_id = {item["id"]: item["command"] for item in collector.get("commands", []) if item["id"] not in BASE_COLLECT_COMMAND_IDS}
        groups[f"device_type:{platform}"] = [by_id[k] for k in _ordered_command_ids(list(by_id))]
    return groups


def render_role_command_groups(groups: Mapping[str, list[str]]) -> str:
    """Render a grouped show-commands file accepted by the shared collector."""
    lines: list[str] = []
    for group, commands in groups.items():
        lines.append(f"[{group}]")
        if group == "device_type:nxos":
            lines.extend(RUNNING_CONFIG_PLAN_COMMENTS)
        lines.extend(commands)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


_EXTRA_SHOW = re.compile(r"(?:\[nxos:(?P<role>[A-Za-z0-9_][A-Za-z0-9_.-]*)\] )?(?P<command>show [A-Za-z0-9_./: =,*()+-]+)")


def extra_show_commands(values) -> list[str]:
    """Validate additive, non-interactive one-line show commands."""
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > 50:
        raise RoleResolutionError("追加 show コマンドは 50 件以内で指定してください。")
    result = []
    for value in values:
        if (not isinstance(value, str) or len(value) > 256
                or not _EXTRA_SHOW.fullmatch(value)
                or value != value.strip()):
            raise RoleResolutionError("追加コマンドは show から始まる一行で指定してください。パイプ・リダイレクト・連結・制御文字は使用できません。")
        if value not in result:
            result.append(value)
    return result


def add_extra_commands(groups, values):
    """Preserve standard commands; base running config is already collected."""
    result = {key: list(commands) for key, commands in groups.items()}
    bases = [v for k, v in result.items() if k.startswith("device_type:") and k.count(":") == 1]
    for item in extra_show_commands(values):
        match = _EXTRA_SHOW.fullmatch(item)
        role, command = match.group("role", "command")
        targets = bases
        if role is not None:
            group = f"device_type:nxos:role:{role}"
            if group not in result:
                raise RoleResolutionError(f"追加 show の対象 role {role} を公開済みの NX-OS roles v2 定義で確認してください。")
            targets = [result[group]]
        for base in targets:
            if command != "show running-config" and command not in base:
                base.append(command)
    return result
