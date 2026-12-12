"""Normalize explicit trunk boundaries for lab review, not active VLAN display."""

import re

from .lab_ports import INTERFACE, vlan_set
from .transform import split_config_sections

VERSION = "lab-scope-trunks-v1"


def trunk_projection(body, names, trial_vlans):
    """Never infer isolation from VLANs that have not been created yet."""
    sections = {}
    for block in split_config_sections(body):
        if block and (match := re.fullmatch(r"interface (\S+)", block[0])):
            sections.setdefault(match[1], []).append(block)
    result = {}
    for name in names:
        if not INTERFACE.fullmatch(name) or len(sections.get(name, [])) != 1:
            raise ValueError("missing or ambiguous boundary interface")
        values = {}
        for raw in sections[name][0][1:]:
            line = raw.strip()
            if line == "switchport mode trunk":
                if "mode" in values:
                    raise ValueError("duplicate trunk mode")
                values["mode"] = "trunk"
            elif line.startswith("switchport trunk allowed vlan "):
                token = line.removeprefix("switchport trunk allowed vlan ")
                if token in {"all", "none"}:
                    allowed = set(range(1, 4095)) if token == "all" else set()
                elif match := re.fullmatch(r"(add|remove|except) (.+)", token):
                    action, selected = match[1], vlan_set(match[2])
                    if action == "except":
                        allowed = set(range(1, 4095)) - selected
                    elif "allowed_vlans" not in values:
                        raise ValueError("relative allowed VLAN without explicit base")
                    elif action == "add":
                        allowed = set(values["allowed_vlans"]) | selected
                    else:
                        allowed = set(values["allowed_vlans"]) - selected
                else:
                    allowed = vlan_set(token)
                values["allowed_vlans"] = sorted(allowed)
            elif match := re.fullmatch(r"channel-group (\d+) mode (active|passive|on)", line):
                if "port_channel" in values:
                    raise ValueError("duplicate channel-group")
                values.update(port_channel="port-channel" + match[1], lacp_mode=match[2])
            elif match := re.fullmatch(r"switchport trunk native vlan (\d+)", line):
                if "native_vlan" in values:
                    raise ValueError("duplicate native VLAN")
                values["native_vlan"] = next(iter(vlan_set(match[1])))
            elif line == "vpc orphan-port suspend":
                values["orphan_suspend"] = True
            elif line in {"switchport", "shutdown", "no shutdown"}:
                continue
            elif re.match(r"(?:no )?(?:switchport|channel-group|vpc)\b", line):
                raise ValueError("unsupported boundary interface setting")
        if values.get("mode") != "trunk" or "allowed_vlans" not in values:
            raise ValueError("explicit trunk mode and allowed VLAN are required")
        # Default native VLAN is not a substitute for an allowed VLAN list.
        values.setdefault("native_vlan", 1)
        if (set(values["allowed_vlans"]) & set(trial_vlans)
                or values["native_vlan"] in trial_vlans):
            raise ValueError("trial VLAN is allowed on boundary trunk")
        result[name] = values
    for name, values in result.items():
        if parent := values.get("port_channel"):
            if parent not in result or result[parent].get("port_channel"):
                raise ValueError("boundary Port-channel must be reviewed with members")
            for key in ("mode", "allowed_vlans", "native_vlan"):
                if values[key] != result[parent][key]:
                    raise ValueError("member and Port-channel disagree")
    return dict(parser_version=VERSION, interfaces=result)
