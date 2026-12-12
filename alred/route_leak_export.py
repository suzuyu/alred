"""Compile overlapping export prefix rules into disjoint first-match regions."""

from collections import defaultdict
from ipaddress import ip_network, ip_address, summarize_address_range

from .desired_leaks import prefix_map
from .desired_state import fail

MAX_REGIONS = 4096


def regions(relations, af):
    """No route enumeration: sweep bounded integer ranges at each prefix length.

    A region is a CIDR plus ge/le and the union of destination RTs. Regions
    never overlap in (network, prefix length); route-map order is immaterial.
    """
    bits = 32 if af == "ipv4" else 128
    rules = []
    for relation in relations:
        for (raw, low, high), value in prefix_map(relation["prefixes"], af).items():
            if value.get("expectation", "allowed") not in {"allowed", "required"}:
                fail("prefix の期待値を確認してください。")
            rules.append(
                (
                    ip_network(raw),
                    low,
                    high,
                    tuple(sorted(relation["policy"]["export_rts"])),
                )
            )
    grouped = defaultdict(set)
    for length in range(bits + 1):
        events = defaultdict(list)
        for index, (network, low, high, targets) in enumerate(rules):
            if low <= length <= high:
                first = int(network.network_address) >> (bits - length)
                end = (int(network.broadcast_address) >> (bits - length)) + 1
                events[first].append((index, True))
                events[end].append((index, False))
        active = set()
        last = None
        for point, changes in sorted(events.items()):
            if active and last is not None and last < point:
                targets = tuple(sorted({rt for i in active for rt in rules[i][3]}))
                first = last << (bits - length)
                end = (point << (bits - length)) - 1
                cls = type(
                    ip_network("0.0.0.0/0" if bits == 32 else "::/0").network_address
                )
                for network in summarize_address_range(cls(first), cls(end)):
                    grouped[(str(network), targets)].add(length)
                    if len(grouped) > MAX_REGIONS:
                        fail(
                            "export の重複 prefix 分割が上限を超えています。範囲を分けてください。"
                        )
            for index, add in changes:
                if add:
                    active.add(index)
                else:
                    active.remove(index)
            last = point
    output = []
    for (raw, targets), lengths in sorted(grouped.items()):
        start = previous = None
        for length in sorted(lengths) + [bits + 2]:
            if previous is not None and length != previous + 1:
                rule = dict(prefix=raw)
                net = ip_network(raw)
                if start > net.prefixlen:
                    rule["ge"] = start
                if previous > net.prefixlen:
                    rule["le"] = previous
                output.append(dict(rule=rule, rts=list(targets)))
                start = None
            if start is None:
                start = length
            previous = length
    if len(output) > MAX_REGIONS:
        fail("export の生成条件数が上限を超えています。")
    return output
