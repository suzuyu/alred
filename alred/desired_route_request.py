"""Resolve explicitly reviewed forwarding intent from fixed Before evidence.

No transport, approval, mutation or freely supplied modules/paths. A source
VRF observation is a proposed After expectation, never proof of future success.
"""

from copy import deepcopy
from ipaddress import ip_address, ip_network

from .desired_route_forwarding import freeze
from .desired_route_target_resolver import target_reader
from .desired_state import effective, fail
from .schema import DocumentValidationError, canonical_sha256, validate_document


def before_commands(request):
    """Collect forwarding evidence only on the NX-OS hosts named in the request."""
    validate_document(request, kind="RouteLeakForwardingRequest")
    result = {}
    for destination in request["destinations"]:
        address = ip_address(destination["address"])
        if address.is_unspecified or address.is_multicast or getattr(address, "scope_id", None):
            raise ValueError("FIB 確認先には scope なしの unicast IP を指定してください。")
        commands = result.setdefault(destination["host"], set())
        if address.version == 4:
            commands.update(("show forwarding route vrf all", "show ip arp vrf all"))
        else:
            commands.update(("show forwarding ipv6 route vrf all", "show ipv6 neighbor vrf all"))
    return {host: sorted(commands) for host, commands in sorted(result.items())}


def _references(candidate, host, vrf, address):
    values = set()
    for change in candidate["changes"]:
        if change["kind"] != "route_leaks":
            continue
        for side in ("before", "after"):
            row = change[side]
            if row is None or host not in row["targets"]["devices"]:
                continue
            relation = effective(row, host)
            names = {relation["vrf"]["name"], relation["peer_vrf"]["name"]}
            if vrf in names and relation["address_family"] == f"ipv{address.version}" and any(
                address in ip_network(rule["prefix"]) for rule in relation["prefixes"]
            ):
                values.update(names)
    return values


def resolve(candidate, snapshot, snapshot_path, request, *, communication_plan=None):
    try:
        validate_document(request, kind="RouteLeakForwardingRequest")
    except DocumentValidationError:
        fail("FIB 確認用の宛先・変更後の転送意図を確認してください。", "DESIRED_INVALID")
    if snapshot.get("phase") != "before":
        fail("FIB 条件の解決には作業 Before が必要です。", "DESIRED_INCOMPLETE")
    phases = dict(after=[], rollback=[])
    cache, keys = {}, set()
    read_target = target_reader(snapshot, snapshot_path)

    def observe(host, vrf, address):
        key = host, vrf, address
        if key not in cache:
            cache[key] = read_target(host, vrf, address)
        return deepcopy(cache[key]["target"])

    for row in request["destinations"]:
        try:
            address = ip_address(row["address"])
            if address.is_unspecified or address.is_multicast or getattr(address, "scope_id", None):
                raise ValueError("not a unicast destination")
        except ValueError:
            fail("FIB 確認先は scope なしの unicast IP アドレスで指定してください。", "DESIRED_INVALID")
        host, vrf, text = row["host"], row["vrf"], str(address)
        key = host, vrf, text
        if key in keys:
            fail("同じ機器・VRF・宛先が重複しています。", "DESIRED_INVALID")
        keys.add(key)
        references = _references(candidate, host, vrf, address)
        if not references:
            fail("FIB 確認先が変更関係の範囲外です。", "DESIRED_INVALID")
        rollback = observe(host, vrf, text)
        phases["rollback"].append(rollback)
        intent = row["after"]
        if intent["mode"] == "no_route":
            after = dict(rollback, expectation="no_route", paths=[])
        else:
            source = intent["source_vrf"]
            if source not in references:
                fail("転送先の参照元 VRF は同じ変更関係の範囲内にしてください。", "DESIRED_INVALID")
            after = observe(host, source, text)
            after["vrf"] = vrf
            # Receive belongs to a local address of the observed VRF; moving it
            # to another VRF does not establish a valid host delivery path.
            if source != vrf and after["expectation"] != "forward":
                fail("別 VRF の転送候補には、隣接まで確認できた転送 path が必要です。", "DESIRED_INCOMPLETE")
        phases["after"].append(after)
    fixed = freeze(candidate, phases, communication_required=request["communication_required"],
        communication_plan=communication_plan)
    result = dict(version=1, candidate_hash=candidate["candidate_hash"],
        snapshot_sha256=canonical_sha256(snapshot), request=deepcopy(request),
        forwarding_verification=fixed,
        observations=[dict(host=key[0], vrf=key[1], address=key[2], **value)
            for key, value in sorted(cache.items())])
    return dict(result, hash=canonical_sha256(result))


def requirements(candidate):
    """Display scope only; no guessed host address or deletion expectation."""
    rows = {}
    for change in candidate["changes"]:
        if change["kind"] != "route_leaks":
            continue
        for side in ("before", "after"):
            row = change[side]
            if row is None:
                continue
            for host in row["targets"]["devices"]:
                relation = effective(row, host)
                names = {relation["vrf"]["name"], relation["peer_vrf"]["name"]}
                source = relation["peer_vrf"]["name"] if relation["policy"]["type"] == "import" else relation["vrf"]["name"]
                for vrf in names:
                    for rule in relation["prefixes"]:
                        key = host, vrf, relation["address_family"], rule["prefix"]
                        item = rows.setdefault(key, dict(host=host, vrf=vrf, af=relation["address_family"],
                            prefix=rule["prefix"], source_vrfs=set(), suggested=set()))
                        item["source_vrfs"].update(names)
                        if side == "after" and rule.get("expectation", "allowed") != "forbidden":
                            item["suggested"].add(source)
    output = []
    for _, item in sorted(rows.items()):
        suggested = item.pop("suggested")
        output.append(dict(item, source_vrfs=sorted(item["source_vrfs"]),
            suggested_source_vrf=next(iter(suggested)) if len(suggested) == 1 else None))
    return output
