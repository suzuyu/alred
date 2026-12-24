"""Bounded observations for the raw-authorized local Checklist view only."""

from collections import Counter
import hashlib
import json
import re

from .ai_health_fields import describe
from .saved_insights import limit

PORT = re.compile(
    r"(?:Eth(?:ernet)?|Po|port-channel|mgmt)\d{1,6}(?:/\d{1,6}){0,3}", re.I | re.ASCII
)
COUNTERS = {
    "align-err",
    "fcs-err",
    "xmit-err",
    "rcv-err",
    "crc",
    "crc-err",
    "undersize",
    "oversize",
    "runts",
    "giants",
    "outdiscards",
    "indiscards",
    "out-discards",
    "in-discards",
    "input-errors",
    "output-errors",
    "single-col",
    "multi-col",
    "late-col",
    "excess-col",
    "carri-sen",
    "sqe-test",
    "deferred-tx",
    "intmacrx-err",
    "intmactx-err",
    "symbol-err",
}
MAX_COUNTERS = 64


def counters(after, before):
    paired = "deltas" in after
    ports = after.get("deltas") if paired else after
    samples = []
    incomplete = False
    if not isinstance(ports, dict):
        return {"incomplete": True}
    for port, columns in ports.items():
        if not PORT.fullmatch(port) or not isinstance(columns, dict):
            incomplete = True
            continue
        for name, value in columns.items():
            if type(value) is not int or not 0 <= value <= 2**63 - 1:
                incomplete = True
                continue
            if not value:
                continue
            if (
                not name.isascii()
                or name.lower() not in COUNTERS
                or len(samples) >= MAX_COUNTERS
            ):
                incomplete = True
                continue
            basis = "累積"
            if paired:
                old = before.get(port) if isinstance(before, dict) else None
                previous = old.get(name) if isinstance(old, dict) else None
                current = after.get("counters")
                now = current.get(port) if isinstance(current, dict) else None
                total = now.get(name) if isinstance(now, dict) else None
                if type(total) is not int or not 0 <= total <= 2**63 - 1:
                    incomplete = True
                    continue
                if (
                    isinstance(before, dict)
                    and (
                        port not in before or isinstance(old, dict) and name not in old
                    )
                    and total == value
                ):
                    basis = "初出"
                elif (
                    type(previous) is int
                    and previous >= 0
                    and previous + value == total
                ):
                    basis = "増分"
                else:
                    incomplete = True
                    continue
            # Decimal text avoids rounding a hardware counter in JavaScript.
            samples.append((port, name, str(value), basis))
    return dict(counters=samples, incomplete=incomplete)


def observe(row):
    check = row["check_id"]
    after = row.get("after")
    if not isinstance(after, dict):
        return {}
    if check == "interface_error_health":
        return counters(after, row.get("before"))
    if check == "ntp_health":
        return {
            k: after[k]
            for k in ("configured", "synchronized")
            if type(after.get(k)) is bool
        }
    detail = describe(row)
    return {k: detail[k] for k in ("values", "interface") if k in detail}


class Triage:
    def __init__(self, payload, fabric):
        self.fabric = fabric
        self.targets = payload.get("inspection_targets") or {}
        self.unique = Counter(v for v in self.targets.values() if isinstance(v, str))
        self.observations = {}
        self.identities = {}
        self.size = 0

    def add(self, index, row, profile_hash):
        facts = observe(row)
        if facts:
            self.size += len(json.dumps(facts))
            if self.size > 4 * 1024**2:
                limit()
            self.observations[index] = facts
        host = row.get("host") or row.get("device")
        device = self.targets.get(host)
        if (
            self.fabric
            and isinstance(device, str)
            and device
            and self.unique[device] == 1
        ):
            parts = [
                self.fabric,
                profile_hash,
                device,
                host,
                row["profile"],
                row["check_id"],
                row.get("resource"),
            ]
            if all(isinstance(x, str) or x is None for x in parts):
                self.identities[index] = hashlib.sha256(
                    json.dumps(parts).encode()
                ).hexdigest()
