"""Strict packet-counter normalization and independent active-probe verdicts.

The transport adapter supplies the pinned command context. A counter summary
alone cannot establish the source, VRF, destination, or permission to probe.
"""

from decimal import Decimal, InvalidOperation
import re

VERSION = "1.1"
SUMMARY = re.compile(
    r"^(\d+) packets transmitted, (\d+) (?:packets )?received, (?:\+(\d+) errors, )?(\d+(?:\.\d+)?)% packet loss(?:, time \d+(?:\.\d+)?ms)?\s*$",
    re.MULTILINE,
)


class CommunicationParseError(ValueError):
    pass


def parse(text, returncode, *, count=5):
    if (
        not isinstance(text, str)
        or len(text.encode()) > 1024 * 1024
        or type(returncode) is not int
        or returncode not in {0, 1}
        or type(count) is not int
        or count != 5
    ):
        raise CommunicationParseError("incomplete or unsupported probe")
    if re.search(r"(?im)^\s*(?:ping6?:|% ?(?:Invalid|Error)|(?:ip|timeout):)", text):
        raise CommunicationParseError("probe command error")
    rows = list(SUMMARY.finditer(text))
    if len(rows) != 1 or len(re.findall(r"packets transmitted", text)) != 1:
        raise CommunicationParseError("missing or duplicate packet summary")
    match = rows[0]
    transmitted, received = map(int, match.group(1, 2))
    errors = int(match.group(3) or 0)
    try:
        loss = Decimal(match.group(4))
    except InvalidOperation as exc:
        raise CommunicationParseError("invalid packet loss") from exc
    if (
        transmitted != count
        or not 0 <= received <= transmitted
        or errors > transmitted
        or loss != Decimal(100 * (transmitted - received)) / transmitted
        or (returncode == 0) != (received > 0)
    ):
        raise CommunicationParseError("unfinished or inconsistent packet counters")
    return dict(
        parser_version=VERSION,
        transmitted=transmitted,
        received=received,
        errors=errors,
        loss_percent=float(loss),
    )


def delivery_status(received, expected, errors=0):
    """Evaluate validated counters against this profile's fixed transmission count."""
    return "PASS" if received == expected and not errors else "FAIL"


def assess(probes, observations, *, route_verified):
    """Inputs are validated fixed probes and normalized, provenance-bound reads."""
    by_id = {p["id"]: p for p in probes}
    results = {}
    for probe in probes:
        item = observations.get(probe["id"])
        if item is None:
            results[probe["id"]] = dict(
                result="UNKNOWN", reason="probe_missing_or_invalid"
            )
        elif probe["expectation"] == "allowed":
            results[probe["id"]] = dict(
                result=delivery_status(item["received"], 5, item.get("errors", 0)),
                reason="allowed_packet_delivery",
                counters=item,
            )
        elif item["received"] > 0:
            results[probe["id"]] = dict(
                result="FAIL", reason="forbidden_reply_observed", counters=item
            )
        elif item.get("errors", 0):
            results[probe["id"]] = dict(
                result="UNKNOWN", reason="icmp_error_observed", counters=item
            )
        else:
            results[probe["id"]] = dict(
                result="UNKNOWN", reason="negative_controls_required", counters=item
            )
    for probe in probes:
        item = results[probe["id"]]
        if (
            probe["expectation"] != "forbidden"
            or item["reason"] != "negative_controls_required"
        ):
            continue
        controls = [
            by_id[c]
            for c in probe["controls"]
            if c in by_id
            and results[c]["result"] == "PASS"
            and by_id[c]["expectation"] == "allowed"
        ]
        source_ok = any(
            c["source_endpoint"] == probe["source_endpoint"]
            and c["source_ip"] == probe["source_ip"]
            for c in controls
        )
        destination_ok = any(
            c["destination_endpoint"] == probe["destination_endpoint"]
            and c["destination_ip"] == probe["destination_ip"]
            for c in controls
        )
        if source_ok and destination_ok and route_verified is True:
            item.update(result="PASS", reason="isolation_with_positive_controls")
        else:
            item["missing_conditions"] = [
                name for name, ok in (("source_control", source_ok),
                                      ("destination_control", destination_ok),
                                      ("route_verification", route_verified is True))
                if not ok
            ]
    return [dict(id=p["id"], **results[p["id"]]) for p in probes]
