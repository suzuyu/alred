"""Optional display labels. Never import a source Project's ownership rules."""

import json
import re
import yaml

from .constants import DEFAULT_ROLES
from .evidence_yaml import load_manifest
from .portable_evidence import EvidencePackageError

GROUP_PATH = "canonical/lab-groups.json"
GROUP_ID = "canonical_lab_groups"
MAX = 4 * 1024**2


def lab_role_rules(document):
    """Use the legacy built-in RR marker only as source evidence, never as a second device role."""
    rules = document.get("role_detection") or {}
    defaults = DEFAULT_ROLES["role_detection"]
    marker = "underlay-route-reflector"
    if document.get("schema_version", 1) == 1 and all(
        name in defaults and rules.get(name) == defaults[name]
        for name in ("spine", marker)
    ):
        return {name: rule for name, rule in rules.items() if name != marker}
    return rules


def grouping(rows, definitions):
    from .topology import get_role_priority
    from .render import get_site_priority

    roles = definitions["roles"].get("role_detection", {})
    sites = definitions["sites"].get("site_detection", {})
    return {
        r["hostname"]: dict(
            role=r["role"],
            site=r["site"],
            fabric_ids=r["fabric_ids"],
            role_priority=get_role_priority(r["role"], roles),
            site_priority=get_site_priority(r["site"], sites),
        )
        for r in rows
    }


def invalid():
    raise EvidencePackageError("EVIDENCE_INTEGRITY_FAILED: invalid Lab grouping")


def encode_groups(groups, hosts):
    if not isinstance(groups, dict) or not groups or groups.keys() != hosts.keys():
        invalid()
    for row in groups.values():
        if not isinstance(row, dict) or set(row) != {
            "role",
            "site",
            "fabric_ids",
            "role_priority",
            "site_priority",
        }:
            invalid()
        fabrics = row["fabric_ids"]
        if not isinstance(fabrics, list) or len(fabrics) > 256:
            invalid()
        for label in [row["role"], row["site"], *fabrics]:
            if not isinstance(label, str) or (
                label and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", label)
            ):
                invalid()
        if len(fabrics) != len(set(fabrics)) or "" in fabrics:
            invalid()
        for name in ("role_priority", "site_priority"):
            if type(row[name]) is not int or abs(row[name]) > 2**31 - 1:
                invalid()
    raw = json.dumps(groups, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX:
        invalid()
    return raw


def decode(data, hosts):
    try:
        groups = json.loads(data)
        if encode_groups(groups, hosts) != data:
            invalid()
        return groups
    except (RecursionError, UnicodeError, ValueError) as exc:
        raise EvidencePackageError(
            "EVIDENCE_INTEGRITY_FAILED: invalid Lab grouping"
        ) from exc


def check_archive(files, manifest):
    spec = manifest["spec"]
    resources = [r for r in spec.get("resources", []) if r["resource_id"] == GROUP_ID]
    path = "alred-evidence/" + GROUP_PATH
    if not resources and path not in files:
        return
    if (
        len(resources) != 1
        or resources[0]["path"] != GROUP_PATH
        or path not in files
        or spec["profile"] != "digital-twin"
        or spec["disclosure"]["preset"] != "protected-preserve"
    ):
        invalid()
    try:
        raw = files["alred-evidence/inventory/hosts.resolved.yaml"]
        if len(raw) > MAX:
            invalid()
        hosts = load_manifest(raw)["all"]["hosts"]
        if not isinstance(hosts, dict):
            invalid()
        decode(files[path], hosts)
    except (KeyError, TypeError, ValueError, RecursionError, yaml.YAMLError) as exc:
        raise EvidencePackageError(
            "EVIDENCE_INTEGRITY_FAILED: invalid Lab grouping"
        ) from exc


def read_groups(root):
    path = root / GROUP_PATH
    if not path.exists():
        return {}
    if path.stat().st_size > MAX:
        invalid()
    hosts = load_manifest((root / "inventory/hosts.resolved.yaml").read_bytes())["all"][
        "hosts"
    ]
    return decode(path.read_bytes(), hosts)
