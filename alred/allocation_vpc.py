"""Identify saved NX-OS vPC pairs without assuming domain IDs are unique."""

import ipaddress
import re

from .schema import canonical_sha256
from .transform import split_config_sections


def keepalive(text):
    lines = [
        line.strip()
        for section in split_config_sections(text)
        if section and section[0].strip().startswith("vpc domain ")
        for line in section[1:]
        if line.strip().startswith("peer-keepalive")
    ]
    if not lines:
        return None
    if len(lines) != 1:
        return {"invalid": True}
    tokens = lines[0].split()
    try:
        values = {}
        for key in ("source", "destination", "vrf"):
            if tokens.count(key) > 1:
                raise ValueError()
            values[key] = tokens[tokens.index(key) + 1] if key in tokens else None
        source = ipaddress.ip_address(values["source"])
        destination = ipaddress.ip_address(values["destination"])
        if (
            source == destination
            or source.version != destination.version
            or source.is_unspecified
            or destination.is_unspecified
            or source.is_multicast
            or destination.is_multicast
        ):
            raise ValueError()
        return dict(source=str(source), destination=str(destination), vrf=values["vrf"])
    except (ValueError, IndexError, TypeError):
        return {"invalid": True}


def virtual_peer_endpoint(body):
    """Read a config-only fabric peer endpoint, independent of operational state."""
    sections = [
        [line.strip() for line in block if line.strip()]
        for block in split_config_sections(body)
    ]
    sections = [section for section in sections if section]
    domains = [s for s in sections if s[0].startswith("vpc domain ")]
    links = [s for s in sections if "vpc peer-link" in s[1:]]
    if len(domains) != 1 or len(links) != 1:
        return None
    domain, link = domains[0], links[0]
    port = re.fullmatch(r"interface (port-channel([1-9][0-9]{0,4}))", link[0])
    domain_id = re.fullmatch(r"vpc domain ([1-9][0-9]{0,3})", domain[0])
    virtual = [line for line in domain[1:] if line.startswith("virtual peer-link")]
    ka = keepalive(body)
    if not port or not domain_id or not ka or ka.get("invalid") or len(virtual) != 1:
        return None
    addresses = re.fullmatch(
        r"virtual peer-link destination ([0-9.]+) source ([0-9.]+)(?: dscp [0-9]+)?",
        virtual[0],
    )
    if not addresses:
        return None
    destination, source = addresses.groups()
    try:
        endpoints = [ipaddress.IPv4Address(ip) for ip in (source, destination)]
    except ValueError:
        return None
    if source == destination or any(
        ip.is_unspecified or ip.is_multicast for ip in endpoints
    ):
        return None
    loopbacks = [s for s in sections if f"ip address {source}/32" in s[1:]]
    if (
        len(loopbacks) != 1
        or not re.fullmatch(r"interface loopback[0-9]+", loopbacks[0][0], re.I)
        or any(line.startswith("vrf member ") for line in loopbacks[0][1:])
    ):
        return None
    if any(
        re.match(rf"channel-group {port[2]}(?:\s|$)", line)
        for s in sections
        for line in s[1:]
    ):
        return None
    allowed = {
        "switchport",
        "switchport mode trunk",
        "switchport trunk allowed vlan all",
        "spanning-tree port type network",
        "vpc peer-link",
        "no shutdown",
    }
    if (
        link.count("vpc peer-link") != 1
        or link.count("switchport mode trunk") != 1
        or any(
            line not in allowed
            and not re.fullmatch(
                r"description .+|storm-control (?:broadcast|multicast|unicast) level [0-9.]+|storm-control action (?:shutdown|trap)",
                line,
            )
            for line in link[1:]
        )
    ):
        return None
    return dict(
        domain=int(domain_id[1]),
        port=port[1],
        source=source,
        destination=destination,
        keepalive=ka,
        config_sha256=canonical_sha256([domain, link, loopbacks[0]]),
    )


def virtual_peers_match(a, b):
    """Check both directions of the tunnel and keepalive, including VRF."""
    return bool(
        a and b
        and a["domain"] == b["domain"]
        and a["source"] == b["destination"]
        and b["source"] == a["destination"]
        and a["keepalive"]["vrf"] == b["keepalive"]["vrf"]
        and a["keepalive"]["source"] == b["keepalive"]["destination"]
        and b["keepalive"]["source"] == a["keepalive"]["destination"]
    )


def groups(records):
    domains = {}
    for host, record in records.items():
        if record["domain"] is not None:
            domains.setdefault(record["domain"], {})[host] = record["keepalive"]
    result = {}
    for domain, members in sorted(domains.items()):
        hosts = sorted(members)
        if len(hosts) == 2 and all(value is None for value in members.values()):
            result[str(domain)] = hosts
            continue
        unresolved = {str(domain) + ":unresolved": hosts}
        if any(not value or value.get("invalid") for value in members.values()):
            result.update(unresolved)
            continue
        sources = {(v["vrf"], v["source"]): h for h, v in members.items()}
        if len(sources) != len(members):
            result.update(unresolved)
            continue
        pairs = {}
        for host, value in members.items():
            peer = sources.get((value["vrf"], value["destination"]))
            if not peer or members[peer]["destination"] != value["source"]:
                break
            pair = sorted([host, peer])
            pairs[str(domain) + ":pair:" + ":".join(pair)] = pair
        else:
            result.update(pairs)
            continue
        result.update(unresolved)
    return result
