"""Classify removal evidence without changing reservations or accepting stale Config."""

from datetime import datetime, timezone

from .resource_allocation import fail


def _instant(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp
    except (TypeError, AttributeError, ValueError, OverflowError):
        pass
    fail("撤去・停止・原本の日時をタイムゾーン付きで確認してください。", "ALLOCATION_COVERAGE")


def review_sources(observed, bindings, target_hosts, *, verified_at, started_at=None, windows=(), now=None, port_only_ancestors=()):
    """Use server-owned inputs. A stopped non-target is a hold candidate, never fresh evidence."""
    finish = _instant(verified_at)
    start = _instant(started_at) if started_at is not None else finish
    checked = now or datetime.now(timezone.utc)
    sources = {s["hostname"]: s for s in observed["sources"]}
    if (not observed.get("complete") or not bindings or not target_hosts or checked.tzinfo is None
            or not start <= finish <= checked or not set(target_hosts) <= bindings.keys()
            or set(sources) != bindings.keys() or len(sources) != len(observed["sources"])
            or len(bindings) != len(set(bindings.values()))):
        fail("撤去の対象・公開機器 ID・Config の取得範囲を確認してください。", "ALLOCATION_COVERAGE")
    fresh, held, missing = [], [], []
    overlapping = {}
    for window in windows:
        began = _instant(window["start"])
        ends = [_instant(window[k]) for k in ("end", "ended_at") if window.get(k)]
        end = min(ends) if ends else None
        if began <= checked and (end is None or end > max(start, began)):
            overlapping.setdefault(window["device_id"], []).append((window, began, end))
    for host, device_id in sorted(bindings.items()):
        source = sources[host]
        collected = _instant(source["collected_at"])
        records = overlapping.get(device_id, [])
        if not records and finish <= collected <= checked:
            fresh.append(host)
            continue
        if len(records) == 1 and host not in target_hosts and started_at is not None:
            record, began, end = records[0]
            if (record.get("id") and record.get("host") == host
                    and (record.get("generation") == observed["inventory_revision"]
                         or record.get("generation") in port_only_ancestors)
                    and (end is None or end > checked)
                    and collected <= began <= start
                    and source.get("sha256") and source["sha256"] == record.get("evidence", {}).get(host)):
                held.append(dict(host=host, device_id=device_id, outage_id=record["id"],
                                 record_id=source["record_id"], sha256=source["sha256"]))
                continue
        missing.append(host)
    return dict(fresh=fresh, require_hold=held, unverified=missing)
