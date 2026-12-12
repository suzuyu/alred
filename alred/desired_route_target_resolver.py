"""Read-only forwarding proposals. Observed paths are not desired After intent."""

from copy import deepcopy
from functools import lru_cache
from ipaddress import ip_address

from .desired_state import DesiredError, fail
from .health.forwarding_lookup import lookup
from .health.route_leak_forwarding import _interface, _key, assess, validate_target
from .health.route_leak_modules import load as load_modules
from .health.route_leak_nve import load as load_nve
from .health.route_leak_sources import load, load_config
from .health.snapshot import SnapshotBuildError
from .schema import canonical_sha256


def _proposal(host, vrf, address, modules, bundle, interfaces, nve, *, physical_only=False):
    observations = lookup(bundle["forwarding"], vrf=vrf, address=address, modules=modules)
    if any(row["status"] == "UNKNOWN" for row in observations):
        fail("必要 module の FIB が欠測・曖昧です。", "DESIRED_INCOMPLETE")
    no_route = all(row["status"] == "NO_MATCH" for row in observations)
    paths = []
    expectation = "no_route"
    if not no_route:
        if any(row["status"] != "OBSERVED" for row in observations):
            fail("module 間で宛先の転送状態が一致しません。", "DESIRED_CONFLICT")
        entries = [row["entries"][0] for row in observations]
        if any(entry["partial_install"] is True for entry in entries):
            fail("FIB の部分登録を正常な転送先候補にはできません。", "DESIRED_INCOMPLETE")
        keys = [{_key(path) for path in entry["paths"]} for entry in entries]
        if any(keys[0] != value for value in keys[1:]) or any(len(keys[i]) != len(entry["paths"]) for i, entry in enumerate(entries)):
            fail("module 間の ECMP 相違・重複を一意に候補化できません。", "DESIRED_CONFLICT")
        actions = {path["action"] for path in entries[0]["paths"]}
        if actions <= {"attached", "next_hop"}:
            expectation = "forward"
        elif actions == {"drop"} or actions == {"receive"}:
            expectation = next(iter(actions))
        else:
            fail("異なる転送 action が混在しています。", "DESIRED_CONFLICT")
        for observed in entries[0]["paths"]:
            path = {key: observed[key] for key in ("action", "interface", "next_hop", "vni")}
            path["resolution_vrf"] = None
            name = _interface(path["interface"])
            if name.startswith("nve"):
                if physical_only or not nve or path["next_hop"] is None:
                    fail("NVE または再帰転送の根拠が不足しています。", "DESIRED_INCOMPLETE")
                row = nve["nve_vnis"]["vnis"].get(str(path["vni"]))
                if not row or row["type"] != "L3":
                    fail("NVE の L3VNI を一意に確認できません。", "DESIRED_INCOMPLETE")
                source = _interface(nve["nve_interface"]["source_interface"])
                path["resolution_vrf"] = _vrf(interfaces, source)
                path["nve_vrf"] = row["context"]
                underlay, _ = _proposal(host, path["resolution_vrf"], path["next_hop"], modules,
                    bundle, interfaces, None, physical_only=True)
                if underlay["expectation"] != "forward":
                    fail("NVE peer への underlay 転送が未確認です。", "DESIRED_INCOMPLETE")
                path["underlay_paths"] = [{key: p[key] for key in ("action", "interface", "next_hop")} for p in underlay["paths"]]
            elif path["action"] in {"attached", "next_hop"}:
                if not name.startswith(("vlan", "ethernet", "port-channel")):
                    fail("未対応の再帰転送 interface です。", "DESIRED_INCOMPLETE")
                path["resolution_vrf"] = _vrf(interfaces, name)
            paths.append(path)
    target = dict(schema_version=1, host=host, vrf=vrf, af=f"ipv{ip_address(address).version}",
        address=address, modules=modules, expectation=expectation, paths=paths)
    validate_target(target)
    result = assess(target, forwarding=bundle["forwarding"], adjacency=bundle["adjacency"],
        interface_vrfs=interfaces, nve=nve)
    if result["result"] != "PASS":
        fail("観測した転送先・隣接の完全性を確認できません。", "DESIRED_INCOMPLETE")
    return target, result


def _vrf(interfaces, name):
    values = [vrf for interface, vrf in interfaces.items() if _interface(interface) == name]
    if len(values) != 1 or not values[0]:
        fail("interface の所属 VRF を一意に解決できません。", "DESIRED_INCOMPLETE")
    return values[0]


def target_reader(snapshot, snapshot_path):
    """Share verified sources within one review; a new review always rereads disk."""
    snapshot_hash = canonical_sha256(snapshot)

    @lru_cache(maxsize=2)
    def host_evidence(host):
        modules, module_source = load_modules(snapshot, snapshot_path, host)
        _, config_source = load_config(snapshot, snapshot_path, host)
        data = load(snapshot, snapshot_path, host)
        if any(f["plane"] in {"FIB", "ADJACENCY"} for f in data["failures"]):
            raise ValueError("forwarding evidence is incomplete")
        config = snapshot["hosts"][host]["profiles"]["nxos-overlay"]["config"]
        interfaces = {name: row["vrf"] for name, row in config["interfaces"].items()}
        sources = [module_source, config_source, *data["forwarding_sources"], *data["adjacency_sources"]]
        return modules, {k: data[k] for k in ("forwarding", "adjacency")}, interfaces, sources

    @lru_cache(maxsize=2)
    def nve_evidence(host):
        return load_nve(snapshot, snapshot_path, host)

    def observe(host, vrf, address):
        try:
            modules, bundle, interfaces, sources = host_evidence(host)
            destinations = lookup(bundle["forwarding"], vrf=vrf, address=address, modules=modules)
            needs_nve = any(
                _interface(path["interface"]).startswith("nve")
                for row in destinations for entry in row["entries"] for path in entry["paths"]
            )
            nve = nve_evidence(host) if needs_nve else None
            target, result = _proposal(host, vrf, address, modules, bundle, interfaces, nve)
        except DesiredError:
            raise
        except (SnapshotBuildError, KeyError, ValueError, OSError):
            fail("転送先候補の取得・解析根拠が不足しています。module・Config・FIB・隣接の収集結果を確認してください。", "DESIRED_INCOMPLETE")
        return dict(target=target, assessment=result, snapshot_sha256=snapshot_hash,
                    sources=deepcopy([*sources, *(nve["sources"] if nve else [])]))

    return observe


def observed_target(snapshot, snapshot_path, *, host, vrf, address):
    return target_reader(snapshot, snapshot_path)(host, vrf, address)
