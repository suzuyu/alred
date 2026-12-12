"""Identify saved NX-OS vPC pairs without assuming domain IDs are unique."""

import ipaddress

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
