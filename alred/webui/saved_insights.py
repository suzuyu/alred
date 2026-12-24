"""Aggregate verified Health results locally, without exposing raw check data."""

from contextlib import contextmanager
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import math
import re
import time

import ijson

from ..report_export import safe_cell
from .artifact_views import verified
from .config import WebUIError

STATES = ("FAIL", "WARN", "UNKNOWN", "PASS", "NOT_APPLICABLE")
CHECKS = {
    "percent": ("interface_utilization",),
    "mbps": ("interface_utilization",),
    "cpu": ("cpu_utilization", "eos_cpu_utilization"),
    "memory": ("memory_utilization", "eos_memory_utilization"),
    "errors": ("interface_error_health",),
}
CPU = {
    "instant_percent": "瞬時",
    "one_minute_percent": "1 分",
    "five_seconds_percent": "5 秒",
    "five_minutes_percent": "5 分",
}
MAX_ROWS = 50000


def invalid():
    raise WebUIError(
        "WEBUI_INSIGHTS_INVALID",
        "保存結果の形式または集計対象を確認できません。元の Checklist を確認してください。",
        422,
    )


def limit():
    raise WebUIError(
        "WEBUI_INSIGHTS_LIMIT",
        "集計上限を超えました。より小さい範囲の保存結果を選択してください。",
        422,
    )


def metadata(stream, deadline):
    meta = {}
    check_events = 0
    keys = []
    depth = 0
    for key, event, value in ijson.parse(stream):
        if time.monotonic() > deadline:
            limit()
        if event in ("start_map", "start_array"):
            depth += 1
            if depth > 64:
                limit()
            if event == "start_map":
                keys.append(set())
        elif event in ("end_map", "end_array"):
            depth -= 1
            if event == "end_map":
                keys.pop()
        elif event == "map_key":
            # Detect duplicates before materializing objects. Raising inside
            # ijson's native map callback can obscure the validation error.
            if value in keys[-1]:
                invalid()
            if len(keys[-1]) >= MAX_ROWS:
                limit()
            keys[-1].add(value)
        if key == "checks.item" and event == "start_map":
            check_events = 0
        if key.startswith("checks.item."):
            check_events += 1
            if check_events > 1_000_000:
                limit()
        if key in {
            "schema_version",
            "profile_sha256",
            "completed_at",
            "checks",
            "unexecuted_hosts",
        } and event not in {"end_map", "end_array", "map_key"}:
            if key in meta:
                invalid()
            if key in {"checks", "unexecuted_hosts"} and event != "start_array":
                invalid()
            meta[key] = value
        elif key == "unexecuted_hosts.item" and event not in {
            "end_map",
            "map_key",
            "end_array",
        }:
            meta["skipped"] = meta.get("skipped", 0) + 1
        elif (
            key == "unexecuted_hosts.item.profile_result"
            and event == "string"
            and value == "NOT_APPLICABLE"
        ):
            meta["out_of_scope"] = meta.get("out_of_scope", 0) + 1
    if (
        "checks" not in meta
        or type(meta.get("schema_version")) is not int
        or meta["schema_version"] != 1
        or not re.fullmatch("sha256:[0-9a-f]{64}", str(meta.get("profile_sha256", "")))
    ):
        invalid()
    completed = meta.get("completed_at")
    if completed is not None:
        meta["completed_at"] = datetime.fromisoformat(completed).isoformat()
    return meta


def number(x, maximum=None):
    if (
        type(x) not in (int, float, Decimal)
        or not 0 <= x <= 1e15
        or not math.isfinite(x)
        or (maximum is not None and x > maximum)
    ):
        return None
    return float(x)


def readings(metric, after, direction):
    """Yield group, interface, direction, window, value. None means missing."""
    if not isinstance(after, dict) or not after:
        yield None
        return
    if metric in ("cpu", "memory"):
        window = CPU.get(str(after.get("metric"))) if metric == "cpu" else "時点"
        value = number(after.get("value"), 100)
        yield (
            (metric.upper() if metric == "cpu" else "メモリ", "", "", window, value)
            if window and value is not None
            else None
        )
        return
    interfaces = after if metric == "errors" else after.get("interfaces")
    if not isinstance(interfaces, dict) or not interfaces:
        yield None
        return
    for name, info in interfaces.items():
        match = re.fullmatch(
            r"(Ethernet|Eth|Po|port-channel|mgmt)([0-9]+(?:/[0-9]+){0,3})", name, re.I
        )
        if not match or len(name) > 64 or not isinstance(info, dict) or not info:
            yield None
            continue
        family = match[1].lower()
        kind = (
            "Ethernet"
            if family.startswith("eth")
            else "mgmt"
            if family == "mgmt"
            else "port-channel"
        )
        if metric == "errors":
            for column, v in info.items():
                if (
                    not re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,39}", column)
                    or type(v) is not int
                    or v < 0
                    or v > 2**53 - 1
                ):
                    yield None
                elif v:
                    yield (kind + " / " + safe_cell(column), name, "", "累積", v)
            continue
        if kind == "mgmt":
            yield None
            continue
        windows = defaultdict(list)
        for side in ("input", "output"):
            if direction not in ("peak", side):
                continue
            duration = info.get(
                side + "_load_interval_seconds", info.get("load_interval_seconds")
            )
            value = number(
                info.get(side + "_" + metric), 100 if metric == "percent" else None
            )
            if value is None or type(duration) is not int or not 0 < duration <= 86400:
                yield None
                continue
            windows[duration].append((value, side))
        for seconds, items in windows.items():
            peak = max(v for v, _ in items)
            sides = [s for v, s in items if v == peak]
            yield (
                kind,
                name,
                "both" if len(sides) == 2 else sides[0],
                str(seconds) + " 秒",
                peak,
            )


def aggregate(
    stream, metric="percent", direction="peak", threshold=None, comparison="ge", top=10
):
    if (
        metric not in (*CHECKS, "health")
        or direction not in {"peak", "input", "output"}
        or comparison not in {"ge", "le"}
        or not 1 <= top <= 100
    ):
        invalid()
    if (
        threshold is not None
        and number(threshold, 100 if metric in {"percent", "cpu", "memory"} else None)
        is None
    ):
        invalid()
    deadline = time.monotonic() + 10
    missing = 0
    total = 0
    valid = 0
    groups = defaultdict(list)
    hosts = {}
    coverage = defaultdict(set)
    eos_only = True
    health = {}
    seen = set()
    try:
        meta = metadata(stream, deadline)
        stream.seek(0)
        for index, check in enumerate(ijson.items(stream, "checks.item")):
            if index >= MAX_ROWS or time.monotonic() > deadline:
                limit()
            if not isinstance(check, dict):
                invalid()
            host = check.get("host") or check.get("device")
            status = check.get("result")
            key = check.get("check_id")
            if (
                not isinstance(host, str)
                or not host
                or len(host) > 256
                or status not in STATES
                or not isinstance(key, str)
            ):
                invalid()
            if host not in hosts:
                hosts[host] = safe_cell(host)
            eos_only &= check.get("profile") == "network-baseline-eos"
            for name, ids in CHECKS.items():
                if key in ids:
                    coverage[name].add(host)
            label = hosts[host]
            if metric == "health":
                group = health.setdefault(
                    (host, status),
                    dict(host=label, group=status, value=0, position=index),
                )
                group["value"] += 1
                total += 1
                continue
            if key not in CHECKS[metric]:
                continue
            for item in readings(metric, check.get("after"), direction):
                total += 1
                if total > MAX_ROWS or time.monotonic() > deadline:
                    limit()
                if item is None:
                    missing += 1
                    continue
                group, interface, side, window, value = item
                port = re.sub("^[a-z-]+", "", interface, flags=re.I)
                identity = (group, host, port, window)
                if identity in seen:
                    invalid()
                seen.add(identity)
                valid += 1
                if threshold is not None and (
                    value < threshold if comparison == "ge" else value > threshold
                ):
                    continue
                groups[group, window].append(
                    dict(
                        host=label,
                        group=group,
                        interface=interface,
                        direction=side,
                        window=window,
                        value=value,
                        position=index,
                    )
                )
    except (ijson.JSONError, ValueError, TypeError, ArithmeticError):
        invalid()
    rows = []
    cut = False
    if metric == "health":
        rows = sorted(
            health.values(), key=lambda row: (STATES.index(row["group"]), row["host"])
        )
        valid = total
    else:
        for _, values in sorted(groups.items()):
            values.sort(key=lambda r: (-r["value"], r["host"], r["interface"]))
            if len(values) > top and values[top]["value"] == values[top - 1]["value"]:
                cut = True
            for n, row in enumerate(values[:top]):
                if n == 0 or row["value"] != values[n - 1]["value"]:
                    rank = n + 1
                rows.append(dict(row, rank=rank))
    if len(rows) > 10000 or time.monotonic() > deadline:
        limit()
    return dict(
        rows=rows,
        completed=meta.get("completed_at"),
        skipped=meta.get("skipped", 0),
        out_of_scope=meta.get("out_of_scope", 0),
        coverage=dict(health=len(hosts), **{k: len(v) for k, v in coverage.items()}),
        eos_only=bool(hosts) and eos_only,
        valid=valid,
        missing=missing,
        excluded=valid - sum(map(len, groups.values())) if metric != "health" else 0,
        tie_cut=cut,
    )


@contextmanager
def verified_health(reader, token, ident, artifact):
    payload, result, manifest, entry, path = reader.report_entry(token, ident, artifact)
    relative = entry["path"]
    if (
        path.name != "health-result.json"
        or any(p in ("", ".", "..") for p in relative.split("/"))
        or sum(f["id"] == artifact or f["path"] == relative for f in manifest["files"])
        != 1
    ):
        invalid()
    if payload.get("fabric_groups"):
        selected = [
            f for f in manifest["fabric_results"] if f.get("result_path") == relative
        ]
        if (
            len(selected) != 1
            or selected[0]["state"] != "succeeded"
            or not relative.startswith("fabrics/" + selected[0]["id"] + "/")
            or sum(f["id"] == selected[0]["id"] for f in manifest["fabric_results"])
            != 1
            or sum(g["id"] == selected[0]["id"] for g in payload["fabric_groups"]) != 1
        ):
            invalid()
    elif relative != manifest["result_path"]:
        invalid()
    if entry["size"] > 64 * 1024**2:
        limit()
    with verified(reader, token, ident, path, entry) as stream:
        yield payload, result, manifest, entry, stream


def insights(reader, token, ident, artifact, **options):
    with verified_health(reader, token, ident, artifact) as (_, result, _, _, stream):
        data = aggregate(stream, **options)
    return dict(data, generation=result["artifacts_sha256"])
