"""EOS adapters. Strict saved-output parsing; no NX-OS fall-through."""

import json
import math
import re

VERSION = "1.0"


def _error(message):
    from .parsers import ParserError

    raise ParserError("EOS: " + message)


def _object(value):
    if not isinstance(value, dict):
        _error("object expected")
    return value


def _pairs(items):
    result = {}
    for k, v in items:
        if k in result:
            _error("duplicate JSON key")
        result[k] = v
    return result


def _text(value):
    if not isinstance(value, str) or not value.strip():
        _error("nonempty string expected")
    return value


def _number(value, low=0, high=None):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < low
        or (high is not None and value > high)
    ):
        _error("numeric value is missing or out of range")
    return value


def parse(identifier, output):
    from .parsers import _parse_lldp_neighbors_detail

    if identifier == "lldp_neighbors_detail":
        return _parse_lldp_neighbors_detail(output, device_type="eos")
    if identifier == "running_config":
        if not re.search(r"^hostname\s+\S+\s*$", output, re.M):
            _error("running-config hostname anchor missing")
        return {}, {}
    if identifier == "running_config_diff":
        from .parsers import _parse_running_config_diff

        return _parse_running_config_diff(output)
    if identifier == "ntp_status":
        match = re.search(r"^\s*(synchronised|unsynchronised)\b", output, re.M | re.I)
        if not match:
            _error("NTP synchronization anchor missing")
        return {
            "eos_observations": {
                identifier: {"synchronized": match[1].lower() == "synchronised"}
            }
        }, {}
    supported = {
        "show_version",
        "hostname",
        "processes_cpu",
        "interface_status",
        "ospf_neighbors",
        "bgp_ipv4_summary",
        "mlag",
        "environment",
    }
    if identifier not in supported:
        raise KeyError(identifier)
    try:
        data = _object(
            json.loads(
                output,
                object_pairs_hook=_pairs,
                parse_constant=lambda _: _error("non-finite JSON value"),
            )
        )
    except (json.JSONDecodeError, RecursionError) as exc:
        _error("invalid JSON: " + type(exc).__name__)
    try:
        return _normalize(identifier, data), {}
    except (KeyError, TypeError) as exc:
        _error(
            "missing or invalid fields for " + identifier + ": " + type(exc).__name__
        )


def _normalize(identifier, data):
    if identifier == "show_version":
        total = _number(data["memTotal"], 1)
        free = _number(data["memFree"], 0, total)
        return {
            "system": {
                "platform": "eos",
                "version": _text(data["version"]),
                "model": _text(data["modelName"]),
            },
            "resources": {
                "memory": dict(
                    total_kib=total,
                    free_kib=free,
                    used_kib=total - free,
                    used_percent=round(100 * (total - free) / total, 2),
                )
            },
        }
    if identifier == "hostname":
        return {"system": {"reported_hostname": _text(data["hostname"])}}
    if identifier == "processes_cpu":
        idle = _number(data["cpuInfo"]["%Cpu(s)"]["idle"], 0, 100)
        return {"cpu": {"instant_percent": 100 - idle}}
    if identifier == "interface_status":
        interfaces = {}
        states = {
            "connected": ("up", "up"),
            "up": ("up", "up"),
            "notconnect": ("up", "down"),
            "disabled": ("down", "down"),
            "errdisabled": ("up", "down"),
            "err-disabled": ("up", "down"),
            "notpresent": ("unknown", "down"),
        }
        for name, value in _object(data["interfaceStatuses"]).items():
            state = _text(_object(value)["linkStatus"]).lower()
            if state not in states:
                _error("unrecognized interface linkStatus")
            admin, oper = states[state]
            interfaces[name] = dict(
                admin_state=admin, operational_state=oper, status=state
            )
        if not interfaces:
            _error("no interface states")
        return {"interfaces": interfaces}
    observation = {}
    if identifier == "ospf_neighbors":
        rows = []
        for vrf, v in _object(data["vrfs"]).items():
            for process, p in _object(_object(v)["instList"]).items():
                entries = _object(p)["ospfNeighborEntries"]
                if not isinstance(entries, list):
                    _error("OSPF neighbor array expected")
                for n in entries:
                    n = _object(n)
                    rows.append(
                        dict(
                            vrf=vrf,
                            process=process,
                            neighbor=_text(n["routerId"]),
                            interface=_text(n["interfaceName"]),
                            state=_text(n["adjacencyState"]).lower(),
                        )
                    )
        observation = {"neighbors": rows}
    elif identifier == "bgp_ipv4_summary":
        rows = []
        for vrf, v in _object(data["vrfs"]).items():
            for address, n in _object(_object(v)["peers"]).items():
                rows.append(
                    dict(
                        vrf=vrf, neighbor=address, state=_text(_object(n)["peerState"])
                    )
                )
        observation = {"neighbors": rows}
    elif identifier == "mlag":
        observation = {"state": _text(data["state"])}
        if observation["state"] != "disabled":
            observation.update(
                {
                    k: _text(data[k])
                    for k in ("negStatus", "localIntfStatus", "peerLinkStatus")
                }
            )
    elif identifier == "environment":
        observation = {"systemStatus": _text(data["systemStatus"])}
    return {"eos_observations": {identifier: observation}}


def evaluate(snapshot, host, definition, effective):
    """Evaluate EOS-specific normalized observations; no raw-text parsing here."""
    from .evaluator import _check, _unknown, _source_evidence

    command = definition["id"].removeprefix("eos_")
    evidence = _source_evidence(snapshot, host, command)
    value = snapshot["hosts"][host]["common"].get("eos_observations", {}).get(command)
    if value is None:
        return _unknown(
            definition,
            host,
            "EOS observation is missing or unrecognized: " + command,
            evidence,
            resource=command,
        )
    result = "UNKNOWN"
    if command == "ntp_status":
        result = "PASS" if value["synchronized"] else "WARN"
    elif command == "mlag":
        result = (
            "NOT_APPLICABLE"
            if value["state"] == "disabled"
            else "PASS"
            if all(
                value[k] == expected
                for k, expected in dict(
                    state="active",
                    negStatus="connected",
                    localIntfStatus="up",
                    peerLinkStatus="up",
                ).items()
            )
            else "FAIL"
            if value["state"] in {"active", "inactive", "connecting"}
            and value["negStatus"] in {"connected", "disconnected", "connecting"}
            and value["localIntfStatus"] in {"up", "down"}
            and value["peerLinkStatus"] in {"up", "down"}
            else "UNKNOWN"
        )
    elif command == "environment":
        state = value["systemStatus"]
        result = (
            "PASS"
            if state == "temperatureOk"
            else "FAIL"
            if state
            in {"temperatureAlert", "temperatureCritical", "temperatureOverheat"}
            else "UNKNOWN"
        )
    elif command in {"ospf_neighbors", "bgp_ipv4_summary"}:
        rows = value["neighbors"]
        expected = "full" if command == "ospf_neighbors" else "Established"
        if rows:
            states = {r["state"] for r in rows}
            known = (
                {
                    "full",
                    "2way",
                    "twoway",
                    "down",
                    "attempt",
                    "init",
                    "exstart",
                    "exchange",
                    "loading",
                }
                if command == "ospf_neighbors"
                else {
                    "Idle",
                    "Connect",
                    "Active",
                    "OpenSent",
                    "OpenConfirm",
                    "Established",
                }
            )
            result = (
                "UNKNOWN"
                if not states <= known
                else "PASS"
                if states == {expected}
                else "WARN"
                if command == "ospf_neighbors" and states <= {"full", "2way", "twoway"}
                else "FAIL"
            )
    return _check(
        check_id=definition["id"],
        profile=definition["profile"],
        host=host,
        result=result,
        classification="normal"
        if result in {"PASS", "NOT_APPLICABLE"}
        else "collection_error"
        if result == "UNKNOWN"
        else "target_not_ready",
        message="EOS "
        + command
        + ": "
        + result
        + (
            " (no neighbors observed; check configuration/expected peers)"
            if "neighbors" in value and not value["neighbors"]
            else ""
        ),
        evidence=evidence,
        resource=command,
        after=value,
    )


def compare(before, after, host, definition, effective):
    old = evaluate(before, host, definition, effective)
    new = evaluate(after, host, definition, effective)
    new["before"] = old.get("after", {"result": old["result"]})
    if old["result"] == "UNKNOWN":
        new.update(
            result="UNKNOWN",
            classification="collection_error",
            message="EOS before observation unavailable",
        )
        return new
    previous = old.get("after", {}).get("neighbors")
    current = new.get("after", {}).get("neighbors")
    if previous is not None and current is not None:

        def identity(row):
            return (
                row["vrf"],
                row.get("process"),
                row["neighbor"],
                row.get("interface"),
            )

        lost = {identity(r) for r in previous} - {identity(r) for r in current}
        if lost:
            new.update(
                result="FAIL",
                classification="regression",
                message=f"EOS neighbor loss: {len(lost)}; compare before/after evidence",
            )
            return new
    if old["result"] == "PASS" and new["result"] not in {"PASS", "NOT_APPLICABLE"}:
        new["classification"] = "regression"
    elif old["result"] == new["result"] and new["result"] in {"WARN", "FAIL"}:
        new["classification"] = "pre_existing"
    elif old["result"] in {"WARN", "FAIL"} and new["result"] == "PASS":
        new["classification"] = "improvement"
    return new
