"""Stable Project-local device identities, independent of Web account storage."""

from copy import deepcopy
import re


SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")


def plan_identities(rows, environment, previous=None):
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
            if any(entry["hostname"] == host for entry in registry["devices"].values()):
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
            if ident in registry["devices"]:
                unresolved[host] = (
                    "機器 ID 候補が既存・廃止済み ID と競合しています。再利用できません。"
                )
                continue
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
