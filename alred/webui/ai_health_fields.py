"""Typed, bounded fields for Web Chat only. No message, arbitrary resource or raw evidence."""

import re
import ipaddress
from .saved_insights import number

LABELS = {
    "ospf_neighbor_health": "OSPF 隣接",
    "interface_utilization": "インターフェース帯域使用率",
    "cpu_utilization": "CPU 使用率",
    "eos_cpu_utilization": "CPU 使用率",
    "memory_utilization": "メモリ使用率",
    "eos_memory_utilization": "メモリ使用率",
    "interface_error_health": "インターフェースエラー",
    "interface_status": "インターフェース状態",
    "border_evpn_bgp_health": "境界 EVPN BGP ピア",
    "evpn_bgp_health": "EVPN BGP ピア",
    "bgp_health": "BGP ピア",
    "ntp_health": "NTP 同期",
    "environment_health": "環境センサー",
    "vpc_health": "vPC 状態",
    "port_channel_health": "ポートチャネル状態",
    "logging_health": "ログ検査",
}
REASONS = {
    "target_not_ready": "対象が正常条件を満たしていない",
    "pre_existing": "既存の異常・警告",
    "normal": "正常条件",
    "unavailable": "情報を取得できない",
    "not_applicable": "対象外",
}
IFACE = re.compile(
    r"(?:Ethernet|Eth|Po|port-channel)[0-9]{1,6}(?:/[0-9]{1,6}){0,3}", re.I
)


def describe(row):
    """Read only fields with known meaning and units, never parse a log message."""
    check = row["check_id"]
    host = row.get("host") or row.get("device")
    detail = {}
    if (
        isinstance(host, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", host)
        and not re.search(
            r"(?i)secret|password|token|api[_-]?key|^sk-|[a-z0-9]{28}", host
        )
    ):
        detail["host"] = host
    if check not in LABELS:
        return detail
    detail.update(name=check, category=LABELS[check])
    reason = row.get("classification")
    if isinstance(reason, str) and reason in REASONS:
        detail["reason"] = REASONS[reason]
    after = row.get("after")
    if not isinstance(after, dict):
        return detail
    values = {}

    def add(name, obj, field):
        if isinstance(obj, dict):
            n = number(obj.get(field), 100)
            if n is not None:
                values[name] = n

    if check == "ospf_neighbor_health" and row.get("result") == "FAIL":
        ports = after.get("missing_p2p_interfaces")
        if (isinstance(ports, list) and len(ports) == 1 and isinstance(ports[0], str)
                and ports[0].startswith("Ethernet") and IFACE.fullmatch(ports[0])):
            detail["interface"] = ports[0]
    elif check == "interface_utilization":
        add("percent", after, "peak_percent")
        for key in ("warn_percent", "fail_percent"):
            add(key, after.get("thresholds"), key)
        interface = after.get("peak_interface")
        direction = after.get("peak_direction")
        if direction in ("input", "output"):
            values["direction"] = direction
        if isinstance(interface, str) and IFACE.fullmatch(interface):
            detail["interface"] = interface
            ports = after.get("interfaces")
            port = ports.get(interface) if isinstance(ports, dict) else None
            if isinstance(port, dict) and "direction" in values:
                seconds = port.get(
                    direction + "_load_interval_seconds",
                    port.get("load_interval_seconds"),
                )
                if type(seconds) is int and 0 < seconds <= 86400:
                    values["seconds"] = seconds
                rate = number(port.get(direction + "_mbps"))
                if rate is not None:
                    values["mbps"] = rate
    elif check in {
        "cpu_utilization",
        "eos_cpu_utilization",
        "memory_utilization",
        "eos_memory_utilization",
    }:
        add("percent", after, "value")
        add("warn_percent", after, "threshold" if "cpu" in check else "warn")
        if "memory" in check:
            add("fail_percent", after, "fail")
    elif check in {"evpn_bgp_health", "border_evpn_bgp_health"}:
        peers = after.get("neighbors")
        if (
            isinstance(peers, dict)
            and len(peers) <= 10000
            and all(
                isinstance(p, dict) and isinstance(p.get("state"), str)
                for p in peers.values()
            )
        ):
            down = [ip for ip, p in peers.items() if p["state"] != "Established"]
            values.update(peers=len(peers), not_established=len(down))
            if down and len(down) <= 8:
                try:
                    detail["peers"] = [
                        str(ipaddress.ip_address(ip)) for ip in down if "%" not in ip
                    ]
                except ValueError:
                    pass
    if values:
        detail["values"] = values
    return detail
