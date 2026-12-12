"""Frozen per-phase FIB targets and same-generation operational verification."""

from copy import deepcopy
from ipaddress import ip_address, ip_network

from .config_body import ConfigBodyError
from .desired_state import DesiredError, effective, fail
from .health.route_leak_forwarding import assess, validate_target
from .health.route_leak_sources import load, load_config
from .health.snapshot import SnapshotBuildError
from .schema import DocumentValidationError, canonical_sha256


def _prefix_scopes(candidate):
    for change in candidate["changes"]:
        if change["kind"] != "route_leaks":
            continue
        for side in ("before", "after"):
            row = change[side]
            if row is None:
                continue
            for host in row["targets"]["devices"]:
                relation = effective(row, host)
                for vrf in (relation["vrf"]["name"], relation["peer_vrf"]["name"]):
                    for rule in relation["prefixes"]:
                        yield host, vrf, relation["address_family"], rule


def freeze(candidate, phases, *, communication_required=False, communication_plan=None):
    """Validate the resolved Operation inputs, not a user's desired-state YAML.

    The planner must independently resolve modules/paths and include the result
    in approval artifacts. This hash is an integrity check, not authorization.
    Both phases cover representative addresses in every changed prefix range,
    in both source and receiving VRFs. Packet probes have a separate contract.
    """
    if not isinstance(phases, dict) or set(phases) != {"after", "rollback"}:
        fail("After と切り戻し後の FIB 確認条件が必要です。", "DESIRED_INCOMPLETE")
    if type(communication_required) is not bool:
        fail("通信試験の必須条件を確認してください。", "DESIRED_INVALID")
    required = {(host, vrf, af, rule["prefix"]) for host, vrf, af, rule in _prefix_scopes(candidate)}
    if not required:
        fail("FIB 確認対象のルートリーク変更がありません。", "DESIRED_INVALID")
    output = {}
    for phase, targets in phases.items():
        if not isinstance(targets, list) or not targets:
            fail(f"{phase}: FIB 確認用の宛先 IP が必要です。", "DESIRED_INCOMPLETE")
        keys, modules = set(), {}
        for target in targets:
            try:
                validate_target(target)
            except (ValueError, DocumentValidationError):
                fail(
                    f"{phase}: FIB の宛先・module・許容転送先を確認してください。",
                    "DESIRED_INVALID",
                )
            key = (target["host"], target["vrf"], target["af"], target["address"])
            if key in keys:
                fail("FIB 確認先が重複しています。", "DESIRED_INVALID")
            keys.add(key)
            module_set = sorted(target["modules"])
            if modules.setdefault(target["host"], module_set) != module_set:
                fail("同じ機器の必要 module 範囲が一致しません。", "DESIRED_INVALID")
            if not any(
                key[:3] == r[:3] and ip_address(key[3]) in ip_network(r[3])
                for r in required
            ):
                fail(
                    "FIB 確認先が変更対象の機器・VRF・prefix 範囲外です。",
                    "DESIRED_INVALID",
                )
            # A caller must not turn missing forwarding into success by fixing
            # no_route/drop for a destination that this phase explicitly allows.
            for change in candidate["changes"]:
                if change["kind"] != "route_leaks":
                    continue
                active = change["after" if phase == "after" else "before"]
                if not active or target["host"] not in active["targets"]["devices"]:
                    continue
                relation = effective(active, target["host"])
                if (
                    target["vrf"]
                    in {relation["vrf"]["name"], relation["peer_vrf"]["name"]}
                    and target["af"] == relation["address_family"]
                    and any(
                        rule.get("expectation", "allowed") != "forbidden"
                        and ip_address(target["address"]) in ip_network(rule["prefix"])
                        for rule in relation["prefixes"]
                    )
                    and target["expectation"] not in {"forward", "receive"}
                ):
                    fail(
                        "許可対象の宛先 IP を不在・廃棄の正常条件にはできません。",
                        "DESIRED_INVALID",
                    )
        missing = [
            r
            for r in sorted(required)
            if not any(
                k[:3] == r[:3] and ip_address(k[3]) in ip_network(r[3]) for k in keys
            )
        ]
        if missing:
            host, vrf, af, prefix = missing[0]
            fail(
                f"{phase}: {host} / {vrf} / {af} / {prefix} の FIB 確認用 IP が必要です。",
                "DESIRED_INCOMPLETE",
            )
        output[phase] = sorted(
            deepcopy(targets),
            key=lambda t: (t["host"], t["vrf"], t["af"], t["address"]),
        )
    result = dict(
        version=1,
        candidate_hash=candidate["candidate_hash"],
        phases=output,
        communication_required=communication_required,
    )
    if communication_plan is not None:
        from .desired_route_communication import validate_plan
        validate_plan(communication_plan)
        # Active probes are explicit plan inputs. Their destinations must cover
        # the changed prefix families, independently of FIB-only verification.
        endpoints = communication_plan["endpoints"]
        for phase, probes in communication_plan["phases"].items():
            for _, vrf, af, prefix in required:
                if not any(
                    endpoints[p["source_endpoint"]]["vrf"] == vrf
                    and f"ipv{ip_address(p['destination_ip']).version}" == af
                    and ip_address(p["destination_ip"]) in ip_network(prefix)
                    for p in probes
                ):
                    fail(f"{phase}: {vrf} / {prefix} の通信試験が不足しています。", "DESIRED_INCOMPLETE")
        result["communication_plan"] = deepcopy(communication_plan)
    return dict(result, hash=canonical_sha256(result))


def validate(candidate, verification):
    if not isinstance(verification, dict) or verification != freeze(
        candidate,
        verification.get("phases"),
        communication_required=verification.get("communication_required"),
        communication_plan=verification.get("communication_plan"),
    ):
        fail("固定候補と FIB 確認条件が一致しません。", "DESIRED_CONFLICT")
    return verification


def collection_commands(candidate, verification, phase):
    """Deterministic supplements for approved FIB targets, never arbitrary CLI."""
    validate(candidate, verification)
    if phase not in {"after", "rollback"}:
        fail("転送確認の収集工程が不正です。", "DESIRED_INVALID")
    from .desired_leaks import prefix_map

    scopes = {}
    for host, vrf, af, rule in _prefix_scopes(candidate):
        (prefix, low, high), = prefix_map([rule], af)
        network = ip_network(prefix)
        scopes.setdefault((host, vrf, af), set()).add((network, low == high == network.prefixlen))

    commands = {}
    for target in verification["phases"][phase]:
        selected = commands.setdefault(target["host"], set())
        families = {target["af"]}
        neighbors = set()
        address = ip_address(target["address"])
        for network, exact in scopes[(target["host"], target["vrf"], target["af"])]:
            if address in network:
                lookup = network.network_address if exact else address
                selected.add(f"show bgp l2vpn evpn {lookup}")
        for path in target["paths"]:
            if path["interface"].casefold().startswith("nve"):
                selected.update(
                    {"show nve interface", "show nve peers", "show nve vni"}
                )
                family = f"ipv{ip_address(path['next_hop']).version}"
                families.add(family)
                neighbors.add(family)
            elif path["action"] in {"attached", "next_hop"}:
                neighbors.add(target["af"])
        for family in families:
            if family == "ipv4":
                selected.add("show forwarding route vrf all")
            else:
                selected.add("show forwarding ipv6 route vrf all")
        for family in neighbors:
            selected.add("show ip arp vrf all" if family == "ipv4" else "show ipv6 neighbor vrf all")
    return {host: sorted(values) for host, values in sorted(commands.items())}


def operation_collection_commands(workspace, phase, *, origin=None):
    """Resolve fixed commands through the original journal, including After retry."""
    if phase not in {"after", "rollback"}:
        return {}
    from .desired_result import (
        _document,
        pinned_forwarding_verification,
        staged_configuration_contract,
    )

    path = workspace.operation_root / "plan/desired_candidate.json"
    if not path.exists():
        return {}
    candidate = _document(workspace.operation_root.resolve(), path)
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        return {}
    if origin is not None:
        staged_configuration_contract(origin[0], workspace, candidate, lock=origin[1])
    fixed = pinned_forwarding_verification(
        origin[0] if origin else workspace, candidate
    )
    return collection_commands(candidate, fixed, phase)


def checks(candidate, snapshot, snapshot_path, verification, *, bundles=None):
    output = []

    def emit(host, resource, result, message, evidence):
        output.append(
            dict(
                check_id="desired_route_leak_forwarding",
                section="operational",
                host=host,
                resource=resource,
                result=result,
                message=message,
                evidence=evidence,
                retryable=False,
            )
        )

    try:
        validate(candidate, verification)
    except DesiredError:
        emit(
            "fabric",
            "route-leak",
            "UNKNOWN",
            "承認対象に固定した FIB 確認用 IP・観測範囲が必要です。",
            [],
        )
        return output
    phase = snapshot.get("phase")
    if phase not in {"after", "rollback"}:
        emit("fabric", "route-leak", "UNKNOWN", "FIB 確認の工程を特定できません。", [])
        return output
    output.append(
        dict(
            check_id="desired_route_leak_communication",
            section="operational",
            host="fabric",
            resource="route-leak",
            result="UNKNOWN"
            if verification["communication_required"]
            else "NOT_APPLICABLE",
            message="必須の通信試験結果が未確認です。"
            if verification["communication_required"]
            else "能動通信試験は任意です。通信未試験。",
            evidence=[
                dict(verification_hash=verification["hash"], communication="NOT_TESTED")
            ],
            retryable=False,
        )
    )
    cache, nve_cache = {}, {}
    for target in verification["phases"][phase]:
        host = target["host"]
        resource = f"{target['vrf']} / {target['af']} / {target['address']}"
        if host not in cache:
            try:
                _, source = load_config(snapshot, snapshot_path, host)
                config = snapshot["hosts"][host]["profiles"]["nxos-overlay"]["config"]
                interface_vrfs = {
                    name: row["vrf"] for name, row in config["interfaces"].items()
                }
                bundle = (
                    bundles[host]
                    if bundles is not None and host in bundles
                    else load(snapshot, snapshot_path, host)
                )
                cache[host] = (bundle, source, interface_vrfs)
            except (SnapshotBuildError, ConfigBodyError, OSError, ValueError, KeyError):
                cache[host] = None
        if cache[host] is None:
            emit(
                host,
                resource,
                "UNKNOWN",
                "同じ収集世代の Config・interface 所属を検証できません。",
                [],
            )
            continue
        bundle, source, mapping = cache[host]
        nve = None
        if any(p["interface"].casefold().startswith("nve") for p in target["paths"]):
            if host not in nve_cache:
                try:
                    from .health.route_leak_nve import load as load_nve
                    nve_cache[host] = load_nve(snapshot, snapshot_path, host)
                except (SnapshotBuildError, OSError, ValueError, KeyError):
                    nve_cache[host] = None
            nve = nve_cache[host]
        failures = [f for f in bundle["failures"] if f["plane"] in {"FIB", "ADJACENCY"}]
        if failures:
            emit(
                host,
                resource,
                "UNKNOWN",
                "FIB／隣接情報の固定原本を検証できません。",
                failures,
            )
            continue
        result = assess(
            target,
            forwarding=bundle["forwarding"],
            adjacency=bundle["adjacency"],
            interface_vrfs=mapping,
            nve=nve,
        )
        emit(
            host,
            resource,
            result["result"],
            "宛先 IP の FIB・隣接情報の照合（通信試験は別判定）",
            [
                result,
                dict(
                    config_source=source,
                    forwarding_sources=bundle["forwarding_sources"],
                    adjacency_sources=bundle["adjacency_sources"],
                    verification_hash=verification["hash"],
                ),
            ],
        )
    return output
