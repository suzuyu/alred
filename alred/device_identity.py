"""Stable Project-local device identities, independent of Web account storage."""

from copy import deepcopy
import hashlib
import re


SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")


def identity_issues(plan, rows):
    """Only report hostnames in the caller's authorized inventory projection."""
    registry = (plan or {}).get("device_registry")
    issues = {}
    for row in rows:
        host = row["hostname"]
        if not registry:
            issues[host] = (
                "機器 ID 対応表がありません。台帳の構成案を作成し、公開してください。"
            )
            continue
        ident = registry["bindings"].get(host)
        if not registry["devices"].get(ident, {}).get("active"):
            issues[host] = registry["unresolved"].get(
                host, "公開済みの機器 ID を確認してください。"
            )
    return issues


def correct_binding(previous, original, hostname, new_id, environment):
    """Prepare the prior registry for a confirmed correction of one host."""
    from .project import fail

    registry = deepcopy(previous)
    devices, bindings = registry["devices"], registry["bindings"]
    ident = bindings.get(original)
    if hostname != original and any(
        hostname.casefold() == alias.casefold()
        for key, entry in devices.items()
        if key != ident
        for alias in [entry["hostname"], *entry.get("former_names", [])]
    ):
        fail(
            "変更先のホスト名は別の機器で使用されています。廃止履歴を確認してください。"
        )
    if ident is not None:
        if new_id or not devices[ident]["active"]:
            fail("確定済み機器の ID は変更できません。")
        if original != hostname:
            entry = devices[ident]
            entry["former_names"] = sorted(
                set(entry.get("former_names", [])) | {original}
            )
            entry["hostname"] = hostname
            del bindings[original]
            bindings[hostname] = ident
    else:
        if original not in registry["unresolved"] or not new_id:
            fail("機器 ID が未確定です。未使用の新しい機器 ID を指定してください。")
        if not SAFE_ID.fullmatch(new_id) or ".." in new_id or new_id.endswith("."):
            fail(
                "機器 ID は英数字で始まる英数字・.・_・- の 253 文字以内で指定し、連続する . と末尾の . は避けてください。"
            )
        if any(key.casefold() == new_id.casefold() for key in devices):
            fail("既存または廃止済みの機器 ID は再利用できません。")
        devices[new_id] = dict(
            id=new_id,
            hostname=hostname,
            naming_scope="explicit",
            initial_environment=environment,
            active=True,
        )
        bindings[hostname] = new_id
    return registry


def plan_identities(rows, environment, previous=None, *, clone_project=None):
    """Resolve unambiguous first registrations and preserve retired identities.

    Unresolved identities do not prevent inventory publication. They cannot be
    used for collection catalog lookup until explicitly reconciled.
    """
    registry = (
        deepcopy(previous)
        if previous
        else dict(schema_version=1, devices={}, bindings={}, unresolved={})
    )
    old_bindings = registry["bindings"]
    used_ids = {ident.casefold() for ident in registry["devices"]}
    used_names = {alias.casefold() for entry in registry["devices"].values()
                  for alias in [entry["hostname"], *entry.get("former_names", [])]}
    current_hosts = {row["hostname"] for row in rows}
    for host, ident in old_bindings.items():
        if host not in current_hosts:
            registry["devices"][ident]["active"] = False
    bindings, unresolved = {}, {}
    for row in rows:
        host = row["hostname"]
        ident = old_bindings.get(host)
        if ident:
            entry = registry["devices"][ident]
            if not entry["active"]:
                unresolved[host] = (
                    "廃止済み機器です。新しい機器 ID または既存機器との対応確認が必要です。"
                )
                continue
        else:
            if host.casefold() in used_names:
                unresolved[host] = (
                    "以前に登録された同名機器があります。再登録の対応確認が必要です。"
                )
                continue
            fabrics = row["fabric_ids"]
            if len(fabrics) == 1:
                naming_scope = fabrics[0]
            elif not fabrics and (row["role"] in {"rs", "route-server"} or row.get("dci_route_server") is True):
                naming_scope = "dci-shared"
            else:
                unresolved[host] = (
                    "機器 ID の命名元 Fabric が未確定です。所属または命名元を確認してください。"
                )
                continue
            ident = f"{environment}-{naming_scope}-{host}"
            if not SAFE_ID.fullmatch(ident) or ".." in ident:
                unresolved[host] = (
                    "機器 ID 候補の文字・長さが未対応です。明示 ID の指定が必要です。"
                )
                continue
            if clone_project is not None:
                suffix = hashlib.sha256(f"{clone_project}/{ident}".encode()).hexdigest()[:24]
                ident = f"{ident[:228]}-{suffix}"
            if ident.casefold() in used_ids:
                unresolved[host] = (
                    "機器 ID 候補が既存・廃止済み ID と競合しています。再利用できません。"
                )
                continue
            used_ids.add(ident.casefold())
            registry["devices"][ident] = dict(
                id=ident,
                hostname=host,
                naming_scope=naming_scope,
                initial_environment=environment,
                active=True,
            )
        registry["devices"][ident].update(
            fabric_ids=list(row["fabric_ids"]),
            ip=row["ip"],
            device_type=row["device_type"],
        )
        bindings[host] = ident
    registry["bindings"] = bindings
    registry["unresolved"] = unresolved
    return registry
