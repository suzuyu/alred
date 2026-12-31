"""Isolated, bounded Lab probe plans. A plan is never permission to send packets."""

from .project import digest, encoded, fail
from .health.communication import delivery_status

PATTERNS = ("basic", "l2", "l3", "ipv6", "vxlan", "kind", "endpoints")


def require(condition):
    if not condition:
        fail(
            "世代・経路・端点と試験条件を再確認してください。", "PROJECT_LAB_INSPECTION"
        )


def plan(comparison, paths, *, purpose, excluded=()):
    build = comparison.get("build") or {}
    endpoints = {
        name: node["kind"]
        for name, node in build.get("nodes", {}).items()
        if node["kind"] in ("linux", "ext-container")
    }
    require(purpose in ("config", "traffic", "custom") and 1 <= len(paths) <= 16)
    seen = set()
    rows = []
    for path in paths:
        require(
            type(path) is dict and set(path) == {"pattern", "source", "destination"}
        )
        mode, src, dst = (path[k] for k in ("pattern", "source", "destination"))
        require(mode in PATTERNS)
        if mode == "basic":
            require(src == dst == "")
        else:
            require(
                type(src) is str
                and type(dst) is str
                and src in endpoints
                and dst in endpoints
                and src != dst
            )
            if mode == "kind":
                require("ext-container" in (endpoints[src], endpoints[dst]))
        key = digest(encoded(path))
        require(key not in seen)
        seen.add(key)
        optional = key in excluded
        require(
            not optional or (purpose == "config" and mode in ("l3", "ipv6", "vxlan"))
        )
        rows.append(
            dict(
                **path,
                id=key,
                required=not optional,
                limit=0 if mode == "basic" else 3,
                reason="L3VNI_RETAINED" if optional else None,
            )
        )
    require(set(excluded) <= seen)
    fixed = {
        k: comparison[k]
        for k in (
            "generation_id",
            "generation_sha256",
            "plan_id",
            "binding_id",
            "inspection_id",
            "comparison_sha256",
        )
    }
    require(all(fixed.values()))
    value = dict(
        **fixed,
        purpose=purpose,
        paths=rows,
        timeout_seconds=60,
        execution_authorized=False,
    )
    return dict(**value, id=digest(encoded(value)))


def assess(fixed, observations, *, config, control):
    """Only an adapter's generation-bound, complete observations count as measurements."""
    require(
        fixed["id"] == digest(encoded({k: v for k, v in fixed.items() if k != "id"}))
    )
    results = []
    mandatory = []
    warn = False

    def verdict(status):
        return status if status in ("PASS", "FAIL") else "UNKNOWN"

    for path in fixed["paths"]:
        obs = observations.get(path["id"]) or {}
        valid = obs.get("plan") == fixed["id"] and obs.get("completed") is True
        status = "UNKNOWN"
        counts = None
        if valid and path["pattern"] == "basic":
            status = verdict(obs.get("status"))
        elif valid:
            n, replies = obs.get("sent"), obs.get("replies")
            if (
                type(n) is int
                and n == path["limit"]
                and type(replies) is list
                and len(replies) <= n
                and all(type(i) is int and 1 <= i <= n for i in replies)
                and len(set(replies)) == len(replies)
            ):
                r = len(replies)
                counts = dict(sent=n, received=r, loss_percent=100 * (n - r) / n)
                status = delivery_status(r, n)
        if path["required"]:
            mandatory.append(status)
        else:
            warn |= status != "PASS"
        results.append(
            dict(
                **path,
                counters=counts,
                measurement=status,
                status=status if path["required"] else "NOT_APPLICABLE",
            )
        )

    def total(values):
        if "FAIL" in values:
            return "FAIL"
        return "PASS" if values and all(v == "PASS" for v in values) else "UNKNOWN"

    status = total([verdict(config), verdict(control), total(mandatory)])
    return dict(
        plan=fixed["id"],
        paths=results,
        config=verdict(config),
        control=verdict(control),
        traffic=total([p["status"] for p in results if p["required"] and p["limit"]]),
        status="WARN" if warn and status == "PASS" else status,
        warning=warn,
    )


def preview(comparison, request):
    """Resolve selection only from the verified generation, never browser-supplied hosts."""
    from .lab_reproduction import NEW

    build = comparison.get("build") or {}
    require(
        isinstance(request, dict)
        and set(request) == {"pattern", "source", "destination", "reference"}
    )
    require(type(request["reference"]) is bool)
    path = {k: request[k] for k in ("pattern", "source", "destination")}
    purpose = build.get("purpose") or "traffic"
    excluded = []
    if request["reference"]:
        require(
            any(
                row["mode"] == NEW and row["target"] is None
                for rows in build.get("reproduction", {}).values()
                for row in rows
            )
        )
        excluded = [digest(encoded(path))]
    return plan(comparison, [path], purpose=purpose, excluded=excluded)


def rehearse(comparison, fixed, adapter, *, approval, clock):
    """Exercise a fixture only, with single-use approval and no automatic retries."""
    paths = [
        {k: row[k] for k in ("source", "destination", "pattern")}
        for row in fixed["paths"]
    ]
    excluded = [row["id"] for row in fixed["paths"] if not row["required"]]
    purpose = (comparison.get("build") or {}).get("purpose") or "traffic"
    require(plan(comparison, paths, purpose=purpose, excluded=excluded) == fixed)
    if excluded:
        for row in paths:
            if digest(encoded(row)) in excluded:
                preview(comparison, dict(row, reference=True))
    require(adapter.simulation is True and approval == fixed["id"])
    require(adapter.reserve_once(approval) is True)
    deadline = clock() + fixed["timeout_seconds"]
    observations = {}
    checks = {}
    state = "COMPLETE"
    try:
        for row in fixed["paths"]:
            if clock() >= deadline or adapter.cancelled():
                state = "INTERRUPTED"
                break
            checks = adapter.recheck()
            if (
                checks.get("plan") != approval
                or checks.get("config") != "PASS"
                or checks.get("control") != "PASS"
            ):
                state = "BLOCKED"
                break
            if clock() >= deadline or adapter.cancelled():
                state = "INTERRUPTED"
                break
            reply = adapter.observe(row["id"], row["limit"], deadline)
            if clock() >= deadline or adapter.cancelled():
                state = "INTERRUPTED"
                break
            observations[row["id"]] = reply
            measured = assess(fixed, observations, config="PASS", control="PASS")
            item = next(item for item in measured["paths"] if item["id"] == row["id"])
            if item["measurement"] == "UNKNOWN":
                state = "UNKNOWN"
                break
    except (ConnectionError, TimeoutError):
        state = "UNKNOWN"
    if checks.get("plan") != approval or state in ("INTERRUPTED", "UNKNOWN"):
        checks = {}
    result = assess(
        fixed, observations, config=checks.get("config"), control=checks.get("control")
    )
    return dict(**result, state=state, simulation=True)
