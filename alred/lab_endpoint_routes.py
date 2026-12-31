"""Route checks shared by CSV rendering and execution copies."""

import ipaddress
import re


def validate_addresses(env, *, replace):
    """Require a usable peer for each family whose default will be replaced."""
    if not env.get("IP_CIDR") and not env.get("IPV6_CIDR"):
        raise ValueError("IPv4 または IPv6 のアドレスを指定してください。")
    for family, field, gw in ((4, "IP_CIDR", "DEF_GW"), (6, "IPV6_CIDR", "DEF_GW6")):
        value, gateway = env.get(field), env.get(gw)
        if not value and not gateway:
            continue
        try:
            if not value or "/" not in value or "%" in value:
                raise ValueError()
            address = ipaddress.ip_interface(value)
            if (
                address.version != family
                or address.ip.is_multicast
                or address.ip.is_unspecified
            ):
                raise ValueError()
            if not gateway and not replace:
                continue
            peer = ipaddress.ip_address(gateway)
            if (
                "%" in gateway
                or peer not in address.network
                or peer == address.ip
                or peer.is_multicast
                or peer.is_unspecified
                or peer.is_loopback
                or (
                    family == 4
                    and address.network.prefixlen < 31
                    and peer
                    in (
                        address.network.network_address,
                        address.network.broadcast_address,
                    )
                )
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError(
                f"IPv{family} の {field} と同じ subnet の Gateway（{gw}）を確認してください。"
            ) from None


# kind.sigs.k8s.io/docs/user/configuration/#pod-subnet (dual-stack defaults)
KIND_NETWORKS = tuple(
    (label, ipaddress.ip_network(cidr))
    for label, cidr in (
        ("Pod", "10.244.0.0/16"),
        ("Pod", "fd00:10:244::/56"),
        ("Service", "10.96.0.0/16"),
        ("Service", "fd00:10:96::/112"),
    )
)


def destinations(value, family, env, *, kind, management=None):
    """Parse only destination CIDRs. No via, options, shell or CSV fragments."""
    field = f"ROUTES{family}"
    if value == "":
        return []
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or not re.fullmatch(r"[a-fA-F0-9:./ ]+", value)
    ):
        raise ValueError(f"{field} は宛先 CIDR だけを空白区切りで指定してください。")
    items = value.split()
    if not 1 <= len(items) <= 32:
        raise ValueError(f"{field} は 32 件以内で指定してください。")
    address, gateway = (
        ("IP_CIDR", "DEF_GW") if family == 4 else ("IPV6_CIDR", "DEF_GW6")
    )
    if not env.get(address) or not env.get(gateway):
        raise ValueError(f"{field} には IPv{family} アドレスと Gateway が必要です。")
    connected = ipaddress.ip_interface(env[address]).network
    protected = list(KIND_NETWORKS) if kind else []
    if management is not None and not isinstance(management, dict):
        raise ValueError("管理ネットワークの設定を確認してください。")
    for key in ("ipv4-subnet", "ipv6-subnet", "ipv4-range", "ipv6-range"):
        subnet = (management or {}).get(key)
        if subnet:
            protected.append(("管理", ipaddress.ip_network(subnet, strict=False)))
    networks = []
    for item in items:
        try:
            if not re.fullmatch(r"[a-fA-F0-9:.]+/[0-9]{1,3}", item):
                raise ValueError()
            net = ipaddress.ip_network(item)
            if (
                net.version != family
                or not net.prefixlen
                or net.is_multicast
                or net.is_loopback
                or net.is_link_local
            ):
                raise ValueError()
        except ValueError:
            raise ValueError(
                f"{field} に既定経路以外の IPv{family} ネットワークを CIDR で指定してください。"
            ) from None
        if net.subnet_of(connected):
            raise ValueError(
                f"{field} の {net} が直接接続先 {connected} を置き換えます。"
            )
        for label, network in protected:
            if net.overlaps(network):
                raise ValueError(
                    f"{field} の {net} が {label} ネットワーク {network} と重複しています。"
                )
        if any(net.overlaps(prev) for prev in networks):
            raise ValueError(f"{field} の {net} がほかの宛先と重複しています。")
        networks.append(net)
    return [str(n) for n in networks]


def static_routes(row, *, kind, management=None):
    """Use the verified Gateway for this member, even with shared destinations."""
    result = {}
    for family, gateway in ((4, "DEF_GW"), (6, "DEF_GW6")):
        field = f"ROUTES{family}"
        networks = destinations(
            row.get(field, ""), family, row, kind=kind, management=management
        )
        if networks:
            result[field] = "\n".join(f"{net} via {row[gateway]}" for net in networks)
    return result
