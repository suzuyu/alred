"""Summarize a sealed generation and verify isolated build observations without I/O."""

from . import (
    lab_delivery,
    lab_startup,
    lab_start_resources,
    lab_kind,
    lab_communication,
)
from .project import digest, encoded, fail


def summary(topology, *, config=None):
    from .lab_project_bundle import verified_links

    layout = topology["topology"]
    lab_startup.max_delay(layout["nodes"])
    delivery = lab_delivery.mode(layout)
    rows = {}
    for name, node in sorted(layout["nodes"].items()):
        kind = node.get("kind")
        if kind not in (
            "linux",
            "arista_ceos",
            "cisco_n9kv",
            "k8s-kind",
            "ext-container",
        ):
            return dict(nodes={}, restricted=True, delivery="invalid", resources={})
        from .lab_image_preflight import reference

        image = node.get("image", layout.get("kinds", {}).get(kind, {}).get("image"))
        rows[name] = dict(
            image=reference(image) if image else None,
            kind=kind,
            delay=node.get("startup-delay", 0),
            management=node.get("mgmt-ipv4"),
            delivery=delivery if kind == lab_delivery.KIND else "platform",
        )
    need = lab_start_resources.requirements(topology, config=config)
    resources = {
        key: need[key]
        for key in ("cpu", "memory_mib", "docker_bytes", "execution_bytes")
    }
    result = dict(
        nodes=rows,
        links=verified_links(layout),
        delivery=delivery,
        restricted=any(
            r["kind"] in ("k8s-kind", "ext-container") for r in rows.values()
        ),
        resources=resources,
    )
    if result["restricted"]:
        result["kind_review"] = lab_kind.review(rows, resources)
    return result


def require(condition):
    if not condition:
        fail(
            "構築対象・実行先・予約・Image と容量を再照合してください。",
            "PROJECT_LAB_GENERATION",
        )


def fixed(topology, evidence):
    try:
        return _fixed(topology, evidence)
    except (KeyError, TypeError, ValueError, AttributeError):
        require(False)


def _fixed(topology, evidence):
    """Offline adapter contract only. Not accepted by a live start endpoint."""
    import re
    from ipaddress import ip_address, ip_network
    from .lab_image_preflight import reference

    info = summary(topology)
    nodes = topology["topology"]["nodes"]
    kinds = topology["topology"].get("kinds", {})
    require(
        info["nodes"]
        and not topology["topology"].get("defaults")
        and not topology["topology"].get("groups")
    )
    require(
        evidence["topology"] == digest(encoded(topology))
        and evidence["server"]
        and evidence["revision"] > 0
        and evidence["generation"]
        and evidence["instance"]
        and evidence["project"]
        and evidence["runtime_version"]
        and re.fullmatch("[0-9a-f]{64}", evidence["bundle_sha256"])
    )
    require(
        evidence["no_pull"] is True
        and not evidence["occupied"]
        and all(
            type(evidence["available"].get(key)) is int
            and evidence["available"][key] >= v
            for key, v in info["resources"].items()
        )
    )
    if any(r["kind"] == lab_delivery.KIND for r in info["nodes"].values()):
        require(
            info["delivery"] in ("startup", "post_boot") and evidence["kvm"] is True
        )
    required = set()
    external = {}
    clusters = set()
    guests = set()
    for name, node in nodes.items():
        kind = node["kind"]
        effective = {**kinds.get(kind, {}), **node}
        require(not effective.get("ports") and not effective.get("mgmt-ipv6"))
        if kind == "ext-container":
            guests.add(name)
            require(
                "image" not in effective
                and "mgmt-ipv4" not in effective
                and not effective.get("binds")
            )
        else:
            required.add(reference(effective.get("image")))
            if kind == "k8s-kind":
                require(not effective.get("mgmt-ipv4") and "extras" not in effective)
                clusters.add(name)
            elif effective.get("mgmt-ipv4"):
                external[name] = effective["mgmt-ipv4"]
            elif evidence["external"]:
                require(kind == "linux" and effective.get("network-mode") == "none")
    require(
        evidence["assignments"] == external
        and len(set(external.values())) == len(external)
    )
    mgmt = topology.get("mgmt", {})
    require(evidence["network"] == mgmt)
    if external:
        subnet = ip_network(mgmt["ipv4-subnet"])
        require(subnet.version == 4)
        for address in external.values():
            ip = ip_address(address)
            require(
                ip in subnet
                and ip not in (subnet.network_address, subnet.broadcast_address)
                and address not in evidence["reserved"]
            )
    if evidence["external"]:
        mgmt = topology["mgmt"]
        require(
            evidence["network"] == mgmt
            and mgmt.get("bridge")
            and mgmt.get("ipv4-range")
        )
        dynamic = ip_network(mgmt["ipv4-range"])
        parent = ip_network(mgmt["ipv4-subnet"])
        require(
            dynamic.version == parent.version == 4
            and dynamic.subnet_of(parent)
            and not any(ip_address(ip) in dynamic for ip in evidence["reserved"])
        )
        for address in external.values():
            ip = ip_address(address)
            require(
                ip in parent
                and ip not in dynamic
                and address not in evidence["reserved"]
            )
    else:
        require(
            not topology.get("mgmt", {}).get("bridge")
            and not topology.get("mgmt", {}).get("external-access")
        )
    require(set(evidence["clusters"]) == clusters)
    children = set()
    for cluster, row in evidence["clusters"].items():
        require(
            row["version"]
            and row["network_isolated"] is True
            and (row["auxiliary"] or row.get("single_control_plane_preloaded") is True)
            and row["members"]
            and row["complete"] is True
        )
        require(
            not children.intersection(row["members"])
            and len(set(row["members"])) == len(row["members"])
            and all(h.startswith(cluster + "-") for h in row["members"])
        )
        children.update(row["members"])
        required.update(reference(image) for image in row["auxiliary"])
    require(children == guests)
    require(
        set(evidence["images"]) == required
        and all(
            re.fullmatch("sha256:[0-9a-f]{64}", v) for v in evidence["images"].values()
        )
    )
    if clusters:
        lab_kind.validate(info, evidence)
        lab_kind.image_plan(required, evidence)
        require(evidence["attempt_id"])
    return digest(encoded(evidence))


def rehearse(topology, adapter, *, approval, deadline, clock):
    """Exercise the offline lifecycle against a closed fixture; never execute commands."""
    from copy import deepcopy

    require(adapter.simulation is True and clock() < deadline)
    snapshot = adapter.observe()
    require(approval == fixed(topology, snapshot))
    require(adapter.reserve_once(approval) is True)
    planned = summary(topology)
    mixed = planned["restricted"]
    probes = lab_kind.validate(planned, snapshot) if mixed else None
    start = clock()
    result = dict(
        status="INCOMPLETE",
        events=[],
        devices={},
        simulation=True,
        execution_authorized=False,
    )

    def record(node, action, state):
        result["events"].append(
            dict(node=node, stage=action, status=state, elapsed=clock() - start)
        )
        if node:
            result["devices"].setdefault(node, {})[action] = state

    def step(action, node=None, *, perform=None):
        if clock() >= deadline:
            record(node, action, "EXPIRED")
            return False
        try:
            require(fixed(topology, adapter.observe()) == approval)
            if clock() >= deadline:
                record(node, action, "EXPIRED")
                return False
            state = perform() if perform else adapter.perform(action, node)
        except (ConnectionError, TimeoutError):
            state = "UNKNOWN"
        if clock() >= deadline or state not in (
            "READY",
            "WAIT",
            "REJECTED",
            "DIFFERENT",
        ):
            state = "UNKNOWN"
        record(node, action, state)
        return state == "READY"

    result["ownership"] = deepcopy(
        {
            k: snapshot[k]
            for k in ("project", "server", "generation", "instance", "bundle_sha256")
        }
    )

    def wait(action, node, **options):
        while not step(action, node, **options):
            if result["events"][-1]["status"] != "WAIT":
                return False
            clock.until(min(clock() + 5, deadline))
        return True

    if mixed:
        result["ownership"].update(
            attempt_id=snapshot["attempt_id"], revision=snapshot["revision"]
        )
        result.update(
            traffic="NOT_MEASURED", remaining="UNKNOWN", purpose=snapshot["purpose"]
        )
        baseline = snapshot["baseline"]

        def unchanged():
            return "READY" if adapter.inventory() == baseline else "DIFFERENT"

        if not step("baseline", perform=unchanged):
            return result
    if not step("transfer"):
        return result
    if mixed and not step("before_start", perform=unchanged):
        return result
    started = clock()
    if not step("start"):
        return result
    if mixed:
        captured = {}

        def capture():
            delta = lab_kind.owned(
                adapter.inventory(), baseline, result["ownership"], planned
            )
            if not delta or adapter.created_resources(snapshot["attempt_id"]) != delta:
                return "DIFFERENT"
            captured.update(deepcopy(delta))
            return "READY"

        if not step("ownership", perform=capture):
            return result
    for node, row in sorted(
        planned["nodes"].items(), key=lambda item: item[1]["delay"]
    ):
        clock.until(min(started + row["delay"], deadline))
        if row["kind"] == "k8s-kind":
            if not wait("cluster", node):
                return result
            continue
        for action in (
            ("container", "nxos")
            if row["kind"] == lab_delivery.KIND
            else ("container",)
        ):
            if not wait(action, node):
                return result
        if row["kind"] == lab_delivery.KIND:
            if row["delivery"] == "post_boot":
                if not step("before", node) or not step("apply", node):
                    return result
            if not step("verify", node):
                return result
    if not step("inspection"):
        return result
    if not mixed:
        for action in ("stop", "remove", "absent"):
            if not step(action):
                return result
        result["status"] = "PASS"
        return result

    def cluster_status(name, cluster):
        observed = adapter.kubernetes(name)
        if (
            not isinstance(observed, dict)
            or observed.get("owner") != result["ownership"]
        ):
            return "UNKNOWN"
        pins = {
            ref: snapshot["images"][ref]
            for ref in [cluster["image"], *cluster["auxiliary"]]
        }
        if (
            observed.get("version") != cluster["version"]
            or observed.get("images") != pins
        ):
            return "DIFFERENT"
        ready = True
        for field, expected in (
            ("nodes", cluster["members"]),
            ("pods", cluster["required_pods"]),
        ):
            rows = observed.get(field)
            if not isinstance(rows, dict) or set(rows) != set(expected):
                return "DIFFERENT"
            for key in sorted(rows):
                state = rows[key]
                if state not in ("READY", "WAIT", "REJECTED"):
                    state = "UNKNOWN"
                record(key if field == "nodes" else name + "/" + key, field, state)
                if state not in ("READY", "WAIT"):
                    return state
                ready &= state == "READY"
        return "READY" if ready else "WAIT"

    for name, cluster in snapshot["clusters"].items():
        if not wait("kubernetes", name, perform=lambda: cluster_status(name, cluster)):
            return result
    for node, row in planned["nodes"].items():
        if row["kind"] == lab_delivery.KIND and not wait("routing", node):
            return result
    if probes:
        observations = {}
        end = min(deadline, clock() + probes["timeout_seconds"])

        def measure():
            if clock() >= end:
                return "UNKNOWN"
            reply = adapter.measure(probes["id"], path["id"], path["limit"], end)
            if clock() >= end or type(reply) is not dict:
                return "UNKNOWN"
            observations[path["id"]] = reply
            measured = lab_communication.assess(
                probes, observations, config="PASS", control="PASS"
            )
            result["measurements"] = measured["paths"]
            status = next(
                v["measurement"] for v in measured["paths"] if v["id"] == path["id"]
            )
            return {"PASS": "READY", "FAIL": "DIFFERENT"}.get(status, "UNKNOWN")

        for path in probes["paths"]:
            if not step("traffic", path["source"], perform=measure):
                break
        result["traffic"] = lab_communication.assess(
            probes, observations, config="PASS", control="PASS"
        )["traffic"]

    def cleanup(action):
        delta = lab_kind.owned(
            adapter.inventory(), baseline, result["ownership"], planned
        )
        if delta != captured or clock() >= deadline:
            return "DIFFERENT"
        require(fixed(topology, adapter.observe()) == approval)
        if clock() >= deadline:
            return "UNKNOWN"
        return adapter.perform_owned(action, deepcopy(captured))

    for action in ("stop", "remove"):
        if not step(action, perform=lambda: cleanup(action)):
            return result
    if not step("absent") or not step("restored", perform=unchanged):
        return result
    result["remaining"] = 0
    if not probes or result["traffic"] == "PASS":
        result["status"] = "PASS"
    return result


def generation(root, fixed):
    """Read only the same hash-checked generation as the config diff."""
    import yaml
    from .lab_project_diff import _config_bytes, MAX_CONFIG_VIEW
    from .clab_environment import ProbeError

    name = "topology.clab.yaml"
    entry = fixed["state"]["files"][name]
    if entry["size"] > MAX_CONFIG_VIEW:
        return None
    raw = _config_bytes(dict(entry, path=root / "generated" / name))
    try:
        topology = yaml.safe_load(raw)
        value = summary(topology)
        plan = (fixed["state"].get("endpoint_intent") or {}).get("kind_plan")
        if plan and "kind_review" in value:
            value["kind_review"].update(
                access=plan["access"],
                managed_candidate=(
                    len(plan["names"]) == 1
                    and plan["access"] != "offline"
                ),
            )
    except (
        ProbeError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        yaml.YAMLError,
    ):
        return None
    value["purpose"] = fixed["state"].get("reproduction_purpose")
    value["reproduction"] = fixed["state"].get("reproduction", {})
    return value
