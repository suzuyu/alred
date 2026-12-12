"""Offline resource transition checks; not health, save, or execution approval.

Consumes fixed before/after Config bodies. The caller must additionally verify
snapshot provenance, freshness, attempt identity and the full rollback diff.
"""

from copy import deepcopy

from .desired_observation import config_projection, differences, VERSION
from .desired_state import effective, identity, fail
from .health.overlay import parse_overlay_running_config
from .schema import canonical_sha256
from .config_body import extract_nxos_config, ConfigBodyError


def _index(projection):
    return {
        kind: {identity(kind, row): row for row in rows}
        for kind, rows in projection["resources"].items()
    }


def _merge(base, update):
    value = deepcopy(base)
    for field, item in update.items():
        if field in {"id", "device_id", "clear"}:
            continue
        if isinstance(item, dict):
            value[field] = _merge(value.get(field, {}), item)
        else:
            value[field] = deepcopy(item)
    for path in update.get("clear", []):
        parts = path.split(".")
        parent = value
        for part in parts[:-1]:
            parent = parent.get(part, {})
        parent.pop(parts[-1], None)
    return value


def _residual(kind, old, parsed):
    fields = []
    vni = str(old["vni"])
    if kind == "l2vnis":
        vlan = str(old["vlan"])
        for field, present in (
            ("vlan", vlan in parsed["vlans"]),
            ("svi", vlan in parsed["svis"]),
            ("nve_member", vni in parsed["nve"]["l2vnis"]),
            ("evpn_vni", vni in parsed.get("evpn_l2vnis", {})),
        ):
            if present:
                fields.append(dict(field=field, desired=None, observed="残存"))
    elif kind == "l3vnis":
        if old["vrf"] in parsed["vrfs"]:
            fields.append(dict(field="vrf", desired=None, observed="残存"))
        if any(old["vrf"] in p["vrfs"] for p in parsed["bgp_processes"].values()):
            fields.append(dict(field="bgp_vrf", desired=None, observed="残存"))
        if vni in parsed["nve"]["l3vnis"]:
            fields.append(dict(field="nve_member", desired=None, observed="残存"))
        if old.get("mode") == "traditional_vlan_svi":
            for field, key in (("vlan", "vlans"), ("svi", "svis")):
                if str(old["vlan"]) in parsed[key]:
                    fields.append(dict(field=field, desired=None, observed="残存"))
    return fields


def assess(
    candidate,
    before_bodies,
    current_bodies,
    *,
    phase="after",
    configuration_contract=None,
):
    """Check changed placements and preservation of other projected resources.

    PASS is limited to modeled Overlay fields. Unknown syntax and missing
    devices remain UNKNOWN; acceptance of a health FAIL cannot override this.
    """
    if phase not in {"after", "rollback"}:
        fail("照合 phase は after または rollback を指定してください。")
    if any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        from .route_leak_transition import assess as assess_route_leak

        return assess_route_leak(
            candidate,
            before_bodies,
            current_bodies,
            phase=phase,
            configuration_contract=configuration_contract,
        )
    changes = {}
    for change in candidate["changes"]:
        old, new = change["before"], change["after"]
        for host in set((old or {}).get("targets", {}).get("devices", {})) | set(
            (new or {}).get("targets", {}).get("devices", {})
        ):
            prior = (
                effective(old, host)
                if old and host in old["targets"]["devices"]
                else None
            )
            target = (
                effective(new, host)
                if new and host in new["targets"]["devices"]
                else None
            )
            if prior != target:
                changes.setdefault(host, []).append((change["kind"], prior, target))
    results = []
    for host, entries in sorted(changes.items()):
        try:
            before, actual = before_bodies[host], current_bodies[host]
            if (
                not isinstance(before, str)
                or not before.strip()
                or not isinstance(actual, str)
                or not actual.strip()
            ):
                raise ValueError("Config が空です。")
            before = extract_nxos_config(before.encode(), hostname=host).body.decode()
            actual = extract_nxos_config(actual.encode(), hostname=host).body.decode()
            projected_before, projected_after = (
                config_projection(before),
                config_projection(actual),
            )
            old_index, new_index = _index(projected_before), _index(projected_after)
            parsed = parse_overlay_running_config(actual)
        except (KeyError, ValueError, ConfigBodyError) as exc:
            results.append(
                dict(
                    hostname=host,
                    result="UNKNOWN",
                    reason=f"Config の取得・解析を確認してください。{exc}",
                    checks=[],
                )
            )
            continue
        issues = projected_before["issues"] + projected_after["issues"]
        checks, touched = [], set()
        for kind, old, new in entries:
            key = identity(kind, new or old)
            touched.add((kind, key))
            observed_before, observed_after = (
                old_index[kind].get(key),
                new_index[kind].get(key),
            )
            # The before must represent the managed base, not already changed
            # or partially collected configuration.
            if (old is None and observed_before is not None) or (
                old is not None
                and (observed_before is None or differences(old, observed_before))
            ):
                checks.append(
                    dict(
                        kind=kind,
                        key=key,
                        result="UNKNOWN",
                        reason="固定 Before と変更前の管理状態が一致しません。",
                        differences=[],
                    )
                )
                continue
            expected = (
                observed_before
                if phase == "rollback"
                else (_merge(observed_before or {}, new) if new else None)
            )
            delta = []
            if expected is None:
                if observed_after is not None:
                    delta.append(
                        dict(field="resource", desired=None, observed=observed_after)
                    )
                delta.extend(_residual(kind, old or new, parsed))
            elif observed_after is None:
                delta.append(dict(field="resource", desired=expected, observed=None))
            else:
                delta.extend(differences(expected, observed_after))
                if old is not None or phase == "rollback":
                    # Detect removal/alteration of previously unmanaged fields
                    # too. New resources may contain renderer baseline options.
                    delta.extend(differences(observed_after, expected))
            checks.append(
                dict(
                    kind=kind,
                    key=key,
                    result="FAIL" if delta else "PASS",
                    reason="変更対象の構成照合",
                    differences=delta,
                )
            )
        for kind in old_index:
            for key in sorted(set(old_index[kind]) | set(new_index[kind]), key=str):
                if (kind, key) in touched:
                    continue
                old, new = old_index[kind].get(key), new_index[kind].get(key)
                if old != new:
                    checks.append(
                        dict(
                            kind=kind,
                            key=key,
                            result="FAIL",
                            reason="変更対象外の Overlay 資源が変化しています。",
                            differences=[
                                dict(field="resource", desired=old, observed=new)
                            ],
                        )
                    )
        status = (
            "UNKNOWN"
            if issues or any(c["result"] == "UNKNOWN" for c in checks)
            else "FAIL"
            if any(c["result"] == "FAIL" for c in checks)
            else "PASS"
        )
        results.append(dict(hostname=host, result=status, issues=issues, checks=checks))
    status = (
        "UNKNOWN"
        if not results or any(r["result"] == "UNKNOWN" for r in results)
        else "FAIL"
        if any(r["result"] == "FAIL" for r in results)
        else "PASS"
    )
    result = dict(
        kind="OverlayDesiredTransitionReview",
        phase=phase,
        result=status,
        candidate_hash=candidate["candidate_hash"],
        parser_version=VERSION,
        scope="modeled_overlay_resources",
        health="NOT_EVALUATED",
        saved="NOT_EVALUATED",
        full_rollback_diff="NOT_EVALUATED",
        devices=results,
    )
    result["hash"] = canonical_sha256(result)
    return result
