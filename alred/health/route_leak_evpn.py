"""Address-scoped type-5 EVPN detail, distinct from receiver VRF BGP/RIB."""

import hashlib
import ipaddress
import re

from .route_leak_bgp import BgpEvidenceError, parse as parse_bgp
from ..schema import validate_document

VERSION = "1.0"


def command_scope(command):
    match = re.fullmatch(r"show bgp l2vpn evpn ([0-9a-fA-F:.]+)", command.strip(), re.I)
    if not match:
        return None
    try:
        address = ipaddress.ip_address(match[1])
    except ValueError:
        return None
    return dict(
        identifier="bgp_evpn_detail_"
        + hashlib.sha256(str(address).encode()).hexdigest()[:16],
        address=str(address),
        af=f"ipv{address.version}",
    )


def supported(identifier):
    return bool(re.fullmatch(r"bgp_evpn_detail_[0-9a-f]{16}", identifier))


def parse(text):
    document = parse_bgp(text)
    lines = text.splitlines()
    keys = set()
    for scope in document["scopes"]:
        if scope != dict(vrf="default", af="evpn"):
            raise BgpEvidenceError("unexpected EVPN detail scope")
    for entry in document["entries"]:
        key = (entry["rd"], entry["prefix"])
        if (
            not entry["detail"]
            or not entry["rd"]
            or not re.fullmatch(r"[0-9.]+:\d+", entry["rd"])
            or key in keys
        ):
            raise BgpEvidenceError("missing or ambiguous EVPN RD/prefix")
        keys.add(key)
        # parse_bgp already rejects non-type-5 NLRI. Preserve that distinction.
        entry["route_type"] = 5
        for path in entry["paths"]:
            count = destinations = None
            for line in lines[path["line_start"] - 1 : path["line_end"]]:
                line = line.strip()
                if line.startswith("Imported to "):
                    match = re.fullmatch(r"Imported to (\d+) destination\(s\)", line)
                    if not match or count is not None:
                        raise BgpEvidenceError(
                            "ambiguous EVPN imported destination count"
                        )
                    count = int(match[1])
                if line.startswith("Imported paths list:"):
                    if destinations is not None:
                        raise BgpEvidenceError("duplicate EVPN imported paths list")
                    destinations = line.removeprefix("Imported paths list:").split()
            if count is not None or destinations is not None:
                if (
                    count is None
                    or destinations is None
                    or count != len(destinations)
                    or len(set(destinations)) != len(destinations)
                ):
                    raise BgpEvidenceError("incomplete EVPN imported paths list")
                path["imported_destinations"] = destinations
    document["parser_version"] = VERSION
    validate_document(document, kind="RouteLeakBgpEvidence")
    return document


def validate_scope(document, scope):
    """An IP-specific response is not evidence for arbitrary other prefixes."""
    address = ipaddress.ip_address(scope["address"])
    if any(
        address.version != ipaddress.ip_network(e["prefix"]).version
        or address not in ipaddress.ip_network(e["prefix"])
        for e in document["entries"]
    ):
        raise BgpEvidenceError("EVPN detail address and output disagree")
