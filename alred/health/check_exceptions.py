"""Read-only decomposition of a saved baseline check. No change to HealthResult."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import math
import re

from .evaluator import _interface_identity
from .parsers import _parse_interface_counters_table, _parse_interface_status

PROFILE = "network-baseline-nxos"
CHECK = "interface_utilization"
VERSION = 2
SIDES = ("input", "output")
REASONS = {
    "detail": "詳細が空・非表示または長すぎるため照合できません。",
    "changed": "比較元と詳細が異なるため要確認です。",
    "unknown": "比較元の同じ検査・事象を確認できません。",
    "identity": "収集時と現在の機器 ID が一致しないか、未確定です。",
}


@dataclass(frozen=True, slots=True)
class Event:
    port: str | None
    side: str | None
    seconds: int | None
    percent: float | None
    severity: str
    detail: str
    observed: str | None
    thresholds: tuple[float, float, float] | None

    @property
    def identity(self):
        return self.port, self.side, self.seconds, self.thresholds, self.severity


@dataclass(slots=True)
class Finding:
    position: int
    host: str
    device: str | None
    profile: str
    check: str
    original: str
    events: list[Event]
    held: str | None
    whole_row: bool = False
    ambiguous: bool = False


class Incomplete(ValueError):
    """One indivisible check lacks evidence."""


def require(condition):
    if not condition:
        raise Incomplete


def percent(value):
    require(type(value) in (float, int) and 0 <= value <= 100 and math.isfinite(value))
    return float(value)


def port_id(name):
    require(
        isinstance(name, str)
        and len(name) <= 64
        and re.fullmatch(
            r"(?:(?:Eth|Ethernet)[0-9]+(?:/[0-9]+){1,3}|(?:Po|port-channel)[0-9]+)",
            name,
            re.I | re.ASCII,
        )
    )
    return _interface_identity(name).replace("ethernet", "Ethernet")


def eligible(status_text, counter_text):
    status = _parse_interface_status(status_text)[0]["interfaces"]
    counters = _parse_interface_counters_table(counter_text, verify_saved=True)[0][
        "interface_utilization"
    ]["interfaces"]

    def physical(table):
        ports = {}
        for name, record in table.items():
            if not name.lower().startswith(("eth", "po")):
                continue
            key = port_id(name)
            require(key not in ports)
            ports[key] = record
        return ports

    states, rates = physical(status), physical(counters)
    active = {
        key for key, state in states.items() if state["operational_state"] == "up"
    }
    require(active and active <= rates.keys() <= states.keys())
    return {key: rates[key] for key in active}


def split_bandwidth(row, observed=None, proof=None):
    after = row["after"]
    bounds = tuple(
        percent(after["thresholds"][k + "_percent"]) for k in ("info", "warn", "fail")
    )
    info, warn, fail = bounds
    require(info < warn < fail)
    ports = after["interfaces"]
    require(isinstance(ports, dict) and ports)
    peak = percent(after["peak_percent"])
    top = after["peak_interface"]
    direction = after["peak_direction"]
    require(direction in SIDES and top in ports)
    require(peak >= warn and row["result"] == ("FAIL" if peak >= fail else "WARN"))
    require(ports[top][direction + "_percent"] == peak)
    require(direction == "input" or ports[top]["input_percent"] < peak)
    seen = set()
    events = []
    for name, values in ports.items():
        port = port_id(name)
        require(port not in seen and isinstance(values, dict))
        seen.add(port)
        directional = [side + "_load_interval_seconds" in values for side in SIDES]
        require(all(directional) or not any(directional))
        readings = []
        for side in SIDES:
            value = percent(values[side + "_percent"])
            seconds = values.get(
                side + "_load_interval_seconds", values.get("load_interval_seconds")
            )
            require(type(seconds) is int and 1 <= seconds <= 86400)
            if "load_interval_seconds" in values:
                require(
                    type(values["load_interval_seconds"]) is int
                    and values["load_interval_seconds"] == seconds
                )
            if proof is not None:
                raw = proof[port]
                require(
                    percent(raw[side + "_percent"]) == value
                    and raw[side + "_load_interval_seconds"] == seconds
                )
            readings.append(value)
            require(value <= peak)
            if value >= warn:
                prefix = "Peak interface" if value == peak else "Interface"
                events.append(
                    Event(
                        port,
                        side,
                        seconds,
                        value,
                        "FAIL" if value >= fail else "WARN",
                        f"{prefix} utilization is {value:.2f}% on {port} ({side})",
                        observed,
                        bounds,
                    )
                )
        if "peak_percent" in values:
            require(percent(values["peak_percent"]) == max(readings))
    require(proof is None or seen == proof.keys())
    return events


def identify(rows, devices, evidence):
    """Prefer verified individual events. Otherwise keep the whole original row."""
    keys = Counter((r["host"], r["profile"], r["check_id"]) for r in rows)
    resources = Counter(
        (r["host"], r["profile"], r["check_id"], r.get("resource")) for r in rows
    )
    for i, row in enumerate(rows):
        host, profile, check = row["host"], row["profile"], row["check_id"]
        original = row["result"]
        if original not in ("WARN", "FAIL"):
            continue
        device = devices.get(host)
        held = None
        events = []
        if profile == PROFILE and check == CHECK and keys[host, profile, check] == 1:
            try:
                split_bandwidth(row)
                observed, thresholds, status, counters = evidence(row)
                require(datetime.fromisoformat(observed).tzinfo is not None)
                require(row["after"]["thresholds"] == thresholds)
                events = split_bandwidth(row, observed, eligible(status, counters))
            except (KeyError, TypeError, ValueError, OverflowError):
                # Incomplete per-port proof does not invalidate a verified Checklist.
                # Integrity failures (WebUIError) must still abort the entire preview.
                pass
        whole = not events
        if whole:
            message = row.get("message")
            if isinstance(message, str) and message.strip() and len(message) <= 2048:
                events = [
                    Event(
                        row.get("resource"),
                        None,
                        None,
                        None,
                        original,
                        message,
                        None,
                        None,
                    )
                ]
            else:
                held = "detail"
        yield Finding(
            i,
            host,
            device,
            profile,
            check,
            original,
            events,
            held if device else "identity",
            whole,
            resources[host, profile, check, row.get("resource")] > 1,
        )
