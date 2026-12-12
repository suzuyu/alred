"""Conservative Config-backed applicability for empty unicast BGP collection."""

import re


def parse_unicast_config(text):
    if not re.search(r"^version\s+\S+", text, re.M) or not re.search(
        r"^hostname\s+\S+", text, re.M
    ):
        return None
    afs = set()
    for line in text.splitlines():
        value = line.strip()
        if not value.startswith("address-family "):
            continue
        if value in {"address-family ipv4 unicast", "address-family ipv6 unicast"}:
            afs.add(value.split()[1])
        elif value != "address-family l2vpn evpn":
            return None  # Unknown AF syntax cannot prove absence.
    return {af: af in afs for af in ("ipv4", "ipv6")}


def optional_unicast_absence(host, identifier):
    if host.get("platform") != "nxos" or identifier not in {
        "bgp_ipv4_all_vrfs", "bgp_ipv6_all_vrfs"
    }:
        return None
    af = identifier.split("_")[1]
    sources = host.get("sources", {})
    config = sources.get("running_config", {})
    output = sources.get(identifier, {})
    if (config.get("status") == "success" and config.get("parse_status") == "parsed"
        and output.get("status") == "success" and output.get("output_empty") is True
        and output.get("source") == "alred_collect" and output.get("confidence") == "high"
        and host.get("common", {}).get("bgp_unicast_config", {}).get(af) is False):
        return f"{af} unicast AF は同じ収集の Config に未設定です（対象外）。"
    return None
