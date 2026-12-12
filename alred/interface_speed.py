"""Observed NX-OS Ethernet status speed, independent of configured bandwidth."""

import re
from decimal import Decimal

from .health.interface_state import physical_interface_identity

VERSION = "1.2"
HEADER = re.compile(
    r"^\s*Port\s+Name\s+Status\s+Vlan\s+Duplex\s+Speed\s+Type\s*$", re.I
)
ROW = re.compile(
    r"^\s*(Eth(?:ernet)?\d+/\d+(?:/\d+)?)\s+"
    r"(?:.*?\s+)?(connected|notconnect|notconnec|disabled|err-disabled|inactive|sfpabsent|xcvrabsen|xcvrabsent|down)"
    r"\s+\S+\s+(\S+)\s+(\S+)\s+\S+\s*$",
    re.I,
)
SPEED = re.compile(r"(?:a-)?(\d{1,8}(?:\.\d{1,6})?)([MGT]?)", re.I)


def parse(output):
    """Return only explicit observations; duplicates never imply a valid speed."""
    result = {}
    header = False
    invalid = any(s in output.lower() for s in ("% invalid", "% incomplete", "error:"))
    if invalid:
        return result
    for number, line in enumerate(output.splitlines(), 1):
        if HEADER.fullmatch(line):
            header = True
            continue
        fields = line.split()
        identity = physical_interface_identity(fields[0]) if fields else None
        if not header or not identity:
            continue
        if identity in result:
            result[identity] = dict(status="ambiguous", gbps=None, raw=None, line=None)
            continue
        match = ROW.fullmatch(line)
        value = dict(status="unrecognized", gbps=None, raw=None, line=number)
        if match:
            state, raw = match[2].lower(), match[4]
            duplex = match[3].lower().removeprefix("a-")
            value["duplex"] = duplex if state == "connected" and duplex in {"full", "half"} else None
            value.update(
                status="not_up" if state != "connected" else "unknown_speed", raw=raw
            )
            speed = SPEED.fullmatch(raw)
            if state == "connected" and speed:
                unit = speed[2].upper()
                amount = (
                    Decimal(speed[1])
                    * {
                        "": Decimal("0.001"),
                        "M": Decimal("0.001"),
                        "G": Decimal(1),
                        "T": Decimal(1000),
                    }[unit]
                )
                if 0 < amount <= 10000:
                    value.update(
                        status="observed", gbps=format(amount.normalize(), "f")
                    )
        result[identity] = value
    return result
