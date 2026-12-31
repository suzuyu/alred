"""Shared kind placement review and isolated lifecycle checks. No shell access."""

from .lab_endpoint_csv import member_roles
from .project import fail


def review(rows, resources):
    """Members are the actual containers. A cluster is not another VM."""
    clusters = {
        name: dict(image=row["image"], members=[], delay=row["delay"])
        for name, row in rows.items()
        if row["kind"] == "k8s-kind"
    }
    for name, row in rows.items():
        if row["kind"] != "ext-container":
            continue
        owner = (
            name.removesuffix("-control-plane")
            if name.endswith("-control-plane")
            else name.rpartition("-")[0]
        )
        if owner not in clusters:
            fail("kind メンバーの所属を確認してください。", "PROJECT_LAB_GENERATION")
        clusters[owner]["members"].append(name)
    for name, cluster in clusters.items():
        members = cluster["members"]
        if set(members) != {name + "-" + role for role in member_roles(len(members))}:
            fail(
                "kind の control plane と worker の構成を確認してください。",
                "PROJECT_LAB_GENERATION",
            )
    return dict(
        clusters=clusters,
        resources=resources,
        n9kv_delays={
            h: n["delay"] for h, n in rows.items() if n["kind"] == "cisco_n9kv"
        },
        fixed_management=sum(bool(n["management"]) for n in rows.values()),
        unchecked=[
            "auxiliary_images",
            "pull_control",
            "cluster_conflicts",
            "ownership",
        ],
        execution_authorized=False,
    )


def require(ok):
    if not ok:
        fail(
            "kind の実行コピー・Image・所有資源と確認条件を再照合してください。",
            "PROJECT_LAB_GENERATION",
        )


def image_plan(required, evidence):
    """Resolve pins without pulling. Installation needs a new, complete observation."""
    from .clab_environment import DIGEST, ProbeError
    from .lab_image_preflight import architecture
    from .clab_image_load_plan import inspect_metadata
    from .clab_servers import ServerError
    from .lab_images import image
    from .project import digest, encoded

    try:
        target = "linux/" + architecture(evidence["architecture"])
    except ProbeError:
        require(False)
    policies = evidence["image_sources"]
    placed = evidence["images"]
    require(set(policies) == required and set(placed) <= required)
    rows = {}
    for ref in sorted(required):
        item = policies[ref]
        mode = item["mode"]
        ident = item["image_id"]
        platform = item["platform"]
        require(
            image(ref) == ref
            and DIGEST.fullmatch(ident)
            and platform == evidence["platform"]
            and platform == target
        )
        require(ref not in placed or placed[ref] == ident)
        if mode == "alred":
            record = evidence["catalog"][item["artifact"]]
            meta = record["inspection"]
            try:
                inspect_metadata(meta)
            except ServerError:
                require(False)
            require(
                record["id"] == item["artifact"]
                and record["revision"] == item["revision"]
                and type(item["revision"]) is int
                and item["revision"] > 0
                and isinstance(record["allowed_projects"], list)
                and {evidence["project"], "*"}.intersection(record["allowed_projects"])
                and meta["platform"] == platform
                and meta["reference"] == ref
                and meta["image_config_digest"] == ident
                and meta["archive_sha256"] == item["artifact"]
            )
        elif mode == "registry":
            # Only a manifest-bound approval for this exact project and reference.
            pin = evidence["registry"][ref]
            require(
                pin
                == dict(
                    project=evidence["project"],
                    reference=ref,
                    platform=platform,
                    manifest=item["manifest"],
                    image_id=ident,
                )
                and DIGEST.fullmatch(item["manifest"])
                and ("@" not in ref or ref.split("@")[1] == item["manifest"])
            )
        else:
            require(mode == "installed" and ref in placed)
        rows[ref] = dict(
            image_id=ident,
            platform=platform,
            source=mode,
            action="present" if ref in placed else "prepare",
        )
    return dict(
        items=rows, fingerprint=digest(encoded(policies)), execution_authorized=False
    )


def validate(info, evidence):
    from .lab_bundle_endpoints import execution_path
    from .lab_communication import plan
    from .project import digest, encoded

    directory = execution_path(evidence["execution_directory"])
    require(directory and evidence["execution_sha256"] == evidence["bundle_sha256"])
    clusters = info["kind_review"]["clusters"]
    require(
        isinstance(evidence["existing_clusters"], list)
        and not set(clusters).intersection(evidence["existing_clusters"])
    )
    for name, cluster in clusters.items():
        row = evidence["clusters"][name]
        require(
            cluster["image"] == row["image"]
            and set(cluster["members"]) == set(row["members"])
        )
        require(
            row["mounts"]
            == {m: directory + "/.alred/linux" for m in cluster["members"]}
        )
        require(
            type(row["auxiliary"]) is list
            and len(set(row["auxiliary"])) == len(row["auxiliary"])
            and row["image"] not in row["auxiliary"]
        )
        pods = row["required_pods"]
        require(
            type(pods) is list
            and pods
            and all(type(p) is str and p for p in pods)
            and len(set(pods)) == len(pods)
        )
    require(
        type(evidence["baseline"]) is dict and evidence["inventory_complete"] is True
    )
    baseline_clusters = set()
    for ident, resource in evidence["baseline"].items():
        require(
            isinstance(ident, str) and ident and resource["name"] and resource["kind"]
        )
        if resource["kind"] == "cluster":
            baseline_clusters.add(resource["name"])
        if resource["kind"] == "container":
            require(resource["name"] not in info["nodes"])
    require(baseline_clusters == set(evidence["existing_clusters"]))
    require(
        evidence["authorized"] is True
        and evidence["runtime_version"] == evidence["approved_runtime"]
    )
    require(type(evidence["paths"]) is list)
    require(evidence["purpose"] in ("traffic", "config"))
    if evidence["purpose"] == "config":
        require(evidence["paths"] == [])
        return None
    for path in evidence["paths"]:
        require(
            path["pattern"] == "kind"
            and {info["nodes"][path[k]]["kind"] for k in ("source", "destination")}
            == {"linux", "ext-container"}
        )
    comparison = dict(
        build=info,
        generation_id=evidence["generation"],
        generation_sha256=evidence["topology"],
        plan_id=evidence["plan_id"],
        binding_id=evidence["instance"],
        inspection_id=evidence["inspection_id"],
        comparison_sha256=digest(encoded(evidence)),
    )
    return plan(comparison, evidence["paths"], purpose="traffic")


def owned(inventory, baseline, owner, info):
    """Only the exact new resources in this isolated attempt may be removed."""
    if type(inventory) is not dict or any(
        k not in inventory or inventory[k] != v for k, v in baseline.items()
    ):
        return None
    delta = {k: v for k, v in inventory.items() if k not in baseline}
    names = set()
    for ident, row in delta.items():
        if (
            not isinstance(ident, str)
            or not ident
            or type(row) is not dict
            or row.get("owner") != owner
        ):
            return None
        kind, name = row.get("kind"), row.get("name")
        if (
            kind not in ("cluster", "container", "network", "volume")
            or not isinstance(name, str)
            or not name
        ):
            return None
        if (kind, name) in names:
            return None
        names.add((kind, name))
    expected = {
        ("cluster" if v["kind"] == "k8s-kind" else "container", k)
        for k, v in info["nodes"].items()
    }
    if {pair for pair in names if pair[0] in ("cluster", "container")} != expected:
        return None
    return delta
