"""Pure desired-state input resolution. No database, device, or Web dependency."""

from copy import deepcopy
import ipaddress
import secrets
import time
import uuid

from .device_groups import (
    DeviceGroupError,
    resolve_device_groups,
    resolve_resource_targets,
)
from .project import ProjectError, load_text
from .schema import DocumentValidationError, canonical_sha256, validate_document

KINDS = ("l2vnis", "l3vnis", "route_leaks")
MAX_INPUT = 32 * 1024**2


class DesiredError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def fail(message, code="DESIRED_INVALID"):
    raise DesiredError(code, message)


def uuid7():
    """RFC 9562 layout, random payload; revisions, not UUID ordering, provide CAS."""
    value = (int(time.time_ns() // 1_000_000) << 80) | (7 << 76)
    value |= secrets.randbits(12) << 64 | 2 << 62 | secrets.randbits(62)
    return str(uuid.UUID(int=value))


def validate(value, *, export=False):
    kind = (
        "OverlayDesiredStateExport"
        if export
        else value.get("kind")
        if isinstance(value, dict)
        else None
    )
    if kind not in {
        "OverlayDesiredState",
        "OverlayDesiredStatePatch",
        "OverlayDesiredStateExport",
    }:
        fail("OverlayDesiredState または OverlayDesiredStatePatch を指定してください。")

    def clean(node, depth=0):
        if depth > 32:
            fail("YAML の階層が深すぎます。")
        if isinstance(node, dict):
            for key, item in node.items():
                clean(key, depth + 1)
                clean(item, depth + 1)
        elif isinstance(node, list):
            for item in node:
                clean(item, depth + 1)
        elif isinstance(node, str) and any(ord(c) < 32 or ord(c) == 127 for c in node):
            fail("設定値に改行・制御文字は使用できません。")

    clean(value)
    try:
        validate_document(value, kind=kind)
    except DocumentValidationError:
        # Do not echo arbitrary YAML values into HTTP/error logs.
        fail("YAML の必須項目・未知の項目・値の形式を確認してください。")
    bindings = value.get("metadata", {}).get("device_bindings", {})
    for name in KINDS:
        for row in value.get("spec", {}).get(name, []):
            for host, placement in row.get("targets", {}).get("devices", {}).items():
                inline = placement.get("device_id")
                if inline and host in bindings and inline != bindings[host]:
                    fail(
                        "機器対応表と配置の機器 ID が一致しません。", "DESIRED_CONFLICT"
                    )
                if export and not inline and host not in bindings:
                    fail("出力 YAML の機器対応表が不足しています。")
    return value


def load(text):
    try:
        return validate(load_text(text, max_bytes=MAX_INPUT))
    except ProjectError as exc:
        raise DesiredError("DESIRED_INVALID", str(exc)) from exc


def empty(project, fabric):
    return dict(
        api_version="alred/v1",
        kind="OverlayDesiredState",
        metadata=dict(project=project, fabric=fabric, revision=0),
        spec={name: [] for name in KINDS},
    )


def identity(kind, row):
    if kind == "l2vnis":
        return row.get("vni")
    if kind == "l3vnis":
        return row.get("vrf")
    return (
        row.get("vrf", {}).get("name"),
        row.get("peer_vrf", {}).get("name"),
        row.get("address_family"),
        row.get("policy", {}).get("type"),
    )


def merge(before, patch):
    """Optional omission retains managed values; arrays replace as a field."""
    result = deepcopy(before)
    for key, value in patch.items():
        if key == "clear":
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    clear = set(before.get("clear", []))
    for path in patch.get("clear", []):
        node = patch
        parts = path.split(".")
        for part in parts:
            if not isinstance(node, dict) or part not in node:
                break
            node = node[part]
        else:
            fail("同じ field の値と clear は同時に指定できません。")
        node = result
        for part in parts[:-1]:
            node = node.get(part, {}) if isinstance(node, dict) else {}
        if isinstance(node, dict):
            node.pop(parts[-1], None)
        clear.add(path)
    # A subsequently specified value cancels a previous clear on that field.
    for path in list(clear - set(patch.get("clear", []))):
        node = patch
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                break
            node = node[part]
        else:
            clear.remove(path)
    if clear:
        result["clear"] = sorted(clear)
    else:
        result.pop("clear", None)
    return result


def targets(value, groups, devices, bindings=None):
    try:
        resolved, _ = resolve_resource_targets({"targets": value}, groups)
    except DeviceGroupError as exc:
        raise DesiredError("DESIRED_INVALID", str(exc)) from exc
    for host, override in resolved.items():
        if host not in devices:
            fail(
                "対象機器は選択した Fabric の公開台帳から指定してください。",
                "DESIRED_CONFLICT",
            )
        if override.get("device_id", devices[host]) != devices[host]:
            fail("hostname と機器 ID が公開台帳に一致しません。", "DESIRED_STALE")
        if host in (bindings or {}) and bindings[host] != devices[host]:
            fail("機器対応表と公開台帳が一致しません。", "DESIRED_STALE")
        override["device_id"] = devices[host]
    return resolved


def public_document(document):
    """Lossless public YAML view; immutable internal artifacts retain inline IDs."""
    result = deepcopy(document)
    bindings = dict(result["metadata"].get("device_bindings", {}))
    for kind in KINDS:
        for row in result["spec"].get(kind, []):
            for host, placement in row.get("targets", {}).get("devices", {}).items():
                device_id = placement.pop("device_id", bindings.get(host))
                if device_id is None or bindings.get(host, device_id) != device_id:
                    fail("機器 ID 対応表を一意に生成できません。", "DESIRED_CONFLICT")
                bindings[host] = device_id
    result["metadata"]["device_bindings"] = dict(sorted(bindings.items()))
    return result


def _present(value, path):
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return False
        value = value[part]
    return True


def _exclude(value, path):
    parts = path.split(".")
    for part in parts[:-1]:
        value = value.get(part, {}) if isinstance(value, dict) else {}
    if isinstance(value, dict):
        value.pop(parts[-1], None)


def _check_exclusions(override):
    paths = override.get("inherit_exclusions", [])
    for path in paths:
        if any(other != path and other.startswith(path + ".") for other in paths):
            fail("継承除外の親項目と子項目を同時に指定できません。")
        if _present(override, path) or any(
            c == path or c.startswith(path + ".") or path.startswith(c + ".")
            for c in override.get("clear", [])
        ):
            fail("継承除外と同じ項目の値・clear は同時に指定できません。")


def effective(row, host):
    value = {k: deepcopy(v) for k, v in row.items() if k not in {"targets", "id", "intent_prefixes"}}
    override = row["targets"]["devices"][host]
    for path in override.get("inherit_exclusions", []):
        _exclude(value, path)
    result = merge(
        value,
        {
            k: v
            for k, v in override.items()
            if k not in {"device_id", "inherit_exclusions"}
        },
    )
    if "vlan" not in result and "default_vlan" in result:
        result["vlan"] = result["default_vlan"]
    result.pop("default_vlan", None)
    return result


def omit_rendered_defaults(row):
    """Translate explicit renderer defaults on an effective resource to OverlayChangeSet."""
    svi = row.get("svi", {})
    if "description" in svi and svi["description"] == row.get("vlan_name"):
        del svi["description"]
    if row.get("rd") == "auto":
        row.pop("rd")
    auto = dict.fromkeys(("import", "export", "import_evpn", "export_evpn"), "auto")
    for family in row.get("address_families", {}).values():
        if family.get("route_targets") == auto:
            family.pop("route_targets")


def compact_placements(row, *, kind=None):
    """Factor observed values, preserving exact per-device effective settings."""
    result = deepcopy(row)
    devices = result["targets"]["devices"]
    if (
        not devices
        or any("clear" in d or "inherit_exclusions" in d for d in devices.values())
        or "clear" in row
    ):
        return result
    before = {h: effective(row, h) for h in devices}
    l2 = (kind or ("l3vnis" if "mode" in row else "l2vnis")) == "l2vnis"
    exclusions = {h: [] for h in devices}

    def common_fields(nodes, prefix=""):
        shared = {}
        for key in sorted(set.union(*(set(n) for n in nodes.values()))):
            if key == "device_id" or (l2 and key == "vlan"):
                continue
            path = f"{prefix}.{key}" if prefix else key
            present = {h: n for h, n in nodes.items() if key in n}
            values = [n[key] for n in present.values()]
            partial = len(present) != len(nodes)
            can_exclude = l2 and (
                path in {"svi", "vrf", "l3vni"} or path.startswith("svi.")
            )
            if partial and (not can_exclude or len(present) < 2):
                continue
            if key == "svi" and any(v is False for v in values):
                continue
            if all(v == values[0] for v in values):
                shared[key] = deepcopy(values[0])
                for n in present.values():
                    del n[key]
            elif (
                not l2
                and not partial
                and prefix in {
                    "address_families.ipv4.route_targets",
                    "address_families.ipv6.route_targets",
                }
                and key in {"import", "export", "import_evpn", "export_evpn"}
                and all(
                    v == "auto" or (isinstance(v, list) and "auto" in v)
                    for v in values
                )
            ):
                # RT overrides replace the whole value; explicit lists must
                # retain auto as well. Never infer the purpose of explicit RTs.
                shared[key] = "auto"
                for n in present.values():
                    if n[key] == "auto":
                        del n[key]
            elif all(isinstance(v, dict) for v in values):
                nested = common_fields({h: n[key] for h, n in present.items()}, path)
                if not nested:
                    continue
                shared[key] = nested
                for n in present.values():
                    if not n[key]:
                        del n[key]
            else:
                continue
            if partial:
                for h in nodes.keys() - present.keys():
                    exclusions[h].append(path)
        return shared

    if l2 and all("vlan" in d for d in devices.values()):
        vlans = [d["vlan"] for d in devices.values()]
        default = min(set(vlans), key=lambda v: (-vlans.count(v), v))
        result["default_vlan"] = default
        for d in devices.values():
            if d["vlan"] == default:
                del d["vlan"]
    shared = common_fields(devices)
    if "vlan" in shared:
        shared["default_vlan"] = shared.pop("vlan")
    if shared.get("svi") is False:
        for device in devices.values():
            device["svi"] = False
        shared.pop("svi")
    result = merge(result, shared)
    for host, paths in exclusions.items():
        if paths:
            result["targets"]["devices"][host]["inherit_exclusions"] = sorted(paths)
    if any(effective(result, host) != value for host, value in before.items()):
        fail("共通化後の機器別設定が一致しません。", "DESIRED_CONFLICT")
    return result


def _semantics(kind, row):
    if kind == "route_leaks":
        from .desired_leaks import normalize

        return normalize(row)
    for host in row["targets"]["devices"]:
        _check_exclusions(row["targets"]["devices"][host])
        value = effective(row, host)
        if kind == "l2vnis" and "vlan" not in value:
            fail("L2VNI の各配置には VLAN が必要です。")
        if kind == "l3vnis":
            mode = value.get("mode", "new_l3vni")
            if mode == "new_l3vni" and ("vlan" in value or "svi" in value):
                fail("new_l3vni は VLAN／SVI を指定できません。")
            if mode == "traditional_vlan_svi" and "vlan" not in value:
                fail("traditional_vlan_svi は VLAN が必要です。")
        svi = value.get("svi")
        if not isinstance(svi, dict):
            continue
        for field, version in (("ipv4_addresses", 4), ("ipv6_addresses", 6)):
            seen = set()
            for address in svi.get(field, []):
                try:
                    parsed = ipaddress.ip_interface(address)
                except ValueError:
                    fail("SVI アドレスは CIDR 形式で指定してください。")
                if parsed.version != version or str(parsed) in seen:
                    fail("SVI アドレスの AF または重複を確認してください。")
                seen.add(str(parsed))
        if "ipv6_link_local" in svi:
            try:
                address = ipaddress.ip_address(svi["ipv6_link_local"])
            except ValueError:
                fail("IPv6 link-local アドレスの形式を確認してください。")
            if address.version != 6 or not address.is_link_local:
                fail("IPv6 link-local 範囲のアドレスを指定してください。")
    return row


def _sets(value):
    """Canonicalize only unordered schema fields; preserve policy ordering."""
    if isinstance(value, dict):
        for field, child in value.items():
            _sets(child)
            if field in {
                "ipv4_addresses",
                "ipv6_addresses",
                "import",
                "export",
                "import_evpn",
                "export_evpn",
            } and isinstance(child, list):
                normalized = (
                    [str(ipaddress.ip_interface(v)) for v in child]
                    if field.endswith("_addresses")
                    else child
                )
                if len(set(normalized)) != len(normalized):
                    fail("アドレス／RT 集合が重複しています。")
                value[field] = (
                    "auto"
                    if field in {"import", "export", "import_evpn", "export_evpn"}
                    and normalized == ["auto"]
                    else sorted(normalized)
                )
    elif isinstance(value, list):
        for child in value:
            _sets(child)


def resolve(
    current,
    document,
    *,
    devices,
    group_definitions=None,
    new_id=None,
    leak_defaults=None,
    leak_context=None,
):
    """Resolve a full file or Patch against exactly one accepted revision.

    new_id=None makes a non-persistent preview using deterministic temporary UUIDs.
    The store supplies uuid7 only when saving the immutable candidate.
    """
    validate(document)
    full = document["kind"] == "OverlayDesiredState"
    meta = document["metadata"]
    base = meta["revision" if full else "base_revision"]
    if any(meta[name] != current["metadata"][name] for name in ("project", "fabric")):
        fail("入力の Project／Fabric と実行範囲が一致しません。", "DESIRED_CONFLICT")
    if base != current["metadata"]["revision"]:
        fail(
            "管理状態が更新されています。現在版から変更候補を作成してください。",
            "DESIRED_STALE",
        )
    bindings = meta.get("device_bindings", {})
    for host, device_id in bindings.items():
        if devices.get(host) != device_id:
            fail("機器対応表と公開台帳が一致しません。", "DESIRED_STALE")
    spec = document["spec"]
    if "device_groups_ref" in spec:
        fail("外部 group file は入力 adapter で固定してから解決してください。")
    try:
        groups = resolve_device_groups(
            spec.get("device_groups", group_definitions or {})
        )
    except DeviceGroupError as exc:
        raise DesiredError("DESIRED_INVALID", str(exc)) from exc
    result = deepcopy(current)
    changes = []
    used_ids = {r["id"] for k in KINDS for r in current["spec"][k]}
    serial = 0
    for kind in KINDS:
        original = current["spec"][kind]
        by_id = {r["id"]: r for r in original}
        by_key = {identity(kind, r): r for r in original}
        final = {} if full else deepcopy(by_id)
        touched = set()
        for entry in spec.get(kind, []):
            patch = deepcopy(entry)
            action = "full" if full else patch.pop("action")
            ident = patch.get("id")
            old = by_id.get(ident) if ident else by_key.get(identity(kind, patch))
            if ident and old is None and identity(kind, patch) in by_key:
                fail("同じ資源に異なる ID が指定されています。", "DESIRED_CONFLICT")
            if action in {"update", "remove"} and old is None:
                fail(
                    "更新・削除する管理資源を一意に確認できません。", "DESIRED_CONFLICT"
                )
            if action in {"add", "adopt"} and old is not None:
                fail("追加対象は既に管理されています。", "DESIRED_CONFLICT")
            if old is not None:
                ident = old["id"]
                probe = merge(old, patch)
                if identity(kind, probe) != identity(kind, old) or probe.get(
                    "vni"
                ) != old.get("vni"):
                    fail(
                        "資源の識別項目を変更できません。移行計画を使用してください。",
                        "DESIRED_CONFLICT",
                    )
            else:
                serial += 1
                ident = ident or (
                    new_id()
                    if new_id
                    else str(uuid.UUID(int=(7 << 76) | (2 << 62) | serial))
                )
                if ident in used_ids:
                    fail("資源 ID が重複しています。", "DESIRED_CONFLICT")
                used_ids.add(ident)
            if ident in touched:
                fail(
                    "同じ資源の操作は一つの entry にまとめてください。",
                    "DESIRED_CONFLICT",
                )
            touched.add(ident)
            if action == "remove":
                final.pop(ident)
                continue
            patch.pop("evidence_ref", None)
            selected = patch.pop("targets", None)
            added = patch.pop("add_targets", None)
            removed = patch.pop("remove_targets", [])
            row = merge(old or {}, patch)
            row["id"] = ident
            prior_targets = (old or {}).get("targets", {}).get("devices", {})
            placement = {} if full or old is None else deepcopy(prior_targets)
            if selected:
                selected = targets(selected, groups, devices, bindings)
                if action == "update" and not set(selected) <= set(prior_targets):
                    fail("新しい配置には add_targets を使用してください。")
                placement.update(
                    {
                        host: merge(prior_targets.get(host, {}), value)
                        for host, value in selected.items()
                    }
                )
            if added:
                additions = targets(added, groups, devices, bindings)
                if set(additions) & (set(prior_targets) | set(removed)):
                    fail(
                        "追加する配置が既存配置・削除対象と重複しています。",
                        "DESIRED_CONFLICT",
                    )
                placement.update(additions)
            if set(removed) & set(selected or {}):
                fail("同じ配置の更新と削除を同時には指定できません。")
            if not set(removed) <= set(prior_targets):
                fail("削除する配置を管理状態で確認できません。", "DESIRED_CONFLICT")
            for host in removed:
                placement.pop(host, None)
            if not placement:
                fail("最後の配置は資源の remove で削除してください。")
            row["targets"] = {"devices": dict(sorted(placement.items()))}
            # Recheck retained placements too; a stale inventory cannot retarget an ID.
            targets(row["targets"], groups, devices)
            if kind == "route_leaks":
                from .desired_leaks import resolve_leak

                row = resolve_leak(
                    old,
                    row,
                    patch,
                    defaults=leak_defaults or {},
                    context=leak_context or {},
                )
            _semantics(kind, row)
            if old:
                for host in set(prior_targets) & set(placement):
                    for path in placement[host].get("inherit_exclusions", []):
                        if _present(effective(old, host), path) and not _present(
                            effective(row, host), path
                        ):
                            fail(
                                "管理済み設定の解除には継承除外ではなく clear を使用してください。",
                                "DESIRED_CONFLICT",
                            )
            _sets(row)
            final[ident] = row
        final_rows = sorted(final.values(), key=lambda r: str(identity(kind, r)))
        keys = [identity(kind, r) for r in final_rows]
        if len(set(keys)) != len(keys):
            fail("資源の自然キーが重複しています。", "DESIRED_CONFLICT")
        result["spec"][kind] = final_rows
        for ident in sorted(set(by_id) | set(final)):
            before, after = by_id.get(ident), final.get(ident)
            if before != after:
                changes.append(
                    dict(
                        kind=kind,
                        id=ident,
                        action="add"
                        if before is None
                        else "remove"
                        if after is None
                        else "update",
                        before=before,
                        after=after,
                    )
                )
    vnis = [r["vni"] for kind in KINDS[:2] for r in result["spec"][kind]]
    if len(vnis) != len(set(vnis)):
        fail("L2VNI／L3VNI の番号が重複しています。", "DESIRED_CONFLICT")
    occupied = {}
    for kind in KINDS[:2]:
        for row in result["spec"][kind]:
            for host in row["targets"]["devices"]:
                vlan = effective(row, host).get("vlan")
                if vlan is not None:
                    key = host, vlan
                    if key in occupied:
                        fail(
                            "同じ機器の VLAN を複数の VNI で使用できません。",
                            "DESIRED_CONFLICT",
                        )
                    occupied[key] = row["id"]
    validate(result, export=True)
    from .desired_consistency import document_warnings

    return dict(
        document=result,
        changes=changes,
        changed=bool(changes),
        candidate_hash=canonical_sha256(result),
        persistent=False,
        consistency_warnings=document_warnings(result),
    )
