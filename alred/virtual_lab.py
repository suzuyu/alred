"""Offline, Project-scoped Lab history and rebuilds. No runtime executor."""

import csv
import json
import ipaddress
import tempfile
from pathlib import Path

from .lab_endpoint_baseline import resolve
from .lab_project_bundle import validate_kinds
from .lab_project_diff import read_generation
from .lab_project_generation import RENDER_REVISION, render_configs, render_topology
from .lab_project_sources import freeze_source
from .lab_runtime_bindings import active, registration_binding
from .project import MAX_INPUT, ProjectError, digest, encoded, fail, key, load_text, yml


def history(project, *, limit=50, offset=0, allow_unverified=False):
    """Only saved plans can be resumed. Do not expose paths, login or raw config."""
    if not 1 <= limit <= 100 or offset < 0 or offset > 2**31 - 1:
        fail("履歴の開始位置と件数を確認してください。")
    with project.locked(readonly=True) as db:
        state = project._inspect(db)
        if state["project"].get("backend") != "containerlab":
            fail("Containerlab の専用 Project が必要です。", "PROJECT_LAB_BACKEND")
        current, pending = state["current"], state["pending"]
        uncertain = False
        try:
            binding = active(project)
            if binding:
                record = binding["record"]
                if (
                    record["project_id"] != state["project"]["id"]
                    or record["inventory_revision"] != current
                    or state["lab"] != record["lab"]
                ):
                    fail(
                        "台帳と稼働先の照合が必要です。",
                        "PROJECT_LAB_RUNTIME_UNCONFIRMED",
                    )
        except (OSError, ProjectError):
            if not allow_unverified:
                raise
            uncertain, binding = True, None
        last = None
        if binding:
            try:
                registration_binding(project, record)
                matches = True
            except ProjectError:
                matches = False
            last = dict(
                id=binding["id"],
                registration_matches=matches,
                server_id=record["request"]["server_id"],
                instance_id=record["request"]["instance_id"],
                observed_at=record["observation"]["observed_at"],
                nodes=[
                    {k: n[k] for k in ("hostname", "state", "management_ip_matches")}
                    for n in record["observation"]["nodes"]
                ],
            )
        rows = db.execute(
            """SELECT id, EXISTS(SELECT 1 FROM audit
               WHERE action='publish.complete' AND plan_id=plans.id) AS published
               FROM plans ORDER BY rowid DESC LIMIT ? OFFSET ?""",
            (limit + 1, offset),
        ).fetchall()
        items = []
        for row in rows[:limit]:
            plan = project._plan(db, row["id"])
            lab = plan.get("lab")
            if (
                not lab
                or plan["project_id"] != state["project"]["id"]
                or plan["id"] != row["id"]
            ):
                fail("固定した Lab 計画を確認してください。", "PROJECT_PLAN_INVALID")
            if row["id"] == pending:
                status = "pending"
            elif row["id"] == current:
                status = "current"
            elif row["published"]:
                status = "published"
            elif plan["base"] != current:
                status = "stale"
            else:
                status = "candidate"
            reason = ""
            if status not in ("candidate", "pending"):
                reason = (
                    "基準台帳が変更済みです。"
                    if status == "stale"
                    else "公開済みです。"
                )
            elif uncertain:
                reason = "稼働先の照合不能。別ラボへ複製してください。"
            elif binding:
                reason = "稼働先が登録済みです。別ラボへ複製してください。"
            elif pending and status != "pending":
                reason = "公開途中の計画を先に復旧してください。"
            elif state["drift"]:
                reason = "台帳の参照コピーを確認してください。"
            if not reason:
                from .lab_project_inventory import verify_fixed_plan

                try:
                    verify_fixed_plan(project, db, lab)
                except (ProjectError, OSError):
                    reason = (
                        "生成物または固定入力の検証に失敗しました。再生成してください。"
                    )
            items.append(
                dict(
                    plan_id=plan["id"],
                    base=plan["base"],
                    lab_id=lab["lab_id"],
                    generation_id=lab["generation_id"],
                    created=plan["created"],
                    devices=len(plan["rows"]),
                    status=status,
                    publishable=not reason,
                    reason=reason,
                )
            )
        return dict(
            project_id=state["project"]["id"],
            current=current,
            pending=pending,
            binding=last,
            plans=items,
            has_more=len(rows) > limit,
            offset=offset,
        )


def _network(value):
    try:
        network = ipaddress.IPv4Network(value)
        if not isinstance(value, str) or network.prefixlen > 30:
            raise ValueError
        return network
    except (ValueError, TypeError):
        fail("有効な管理 IPv4 subnet を指定してください。", "PROJECT_LAB_ADDRESS")


def _no_references(value):
    if isinstance(value, dict):
        for name, child in value.items():
            if name.endswith("_ref"):
                fail(
                    "外部参照・認証参照を含む設定は複製できません。先の設定を別途指定してください。",
                    "PROJECT_LAB_SOURCE",
                )
            _no_references(child)
    elif isinstance(value, list):
        for child in value:
            _no_references(child)


def _clone_profile(profile, network):
    # Only carry Image choices and bounded QEMU settings. Never move mounts, host paths, executable
    # attributes or arbitrary environment variables to another Project.
    try:
        if set(profile) - {"mgmt", "topology"} or set(profile.get("mgmt", {})) - {
            "ipv4-subnet"
        }:
            raise ValueError
        if set(profile["topology"]) != {"kinds"}:
            raise ValueError
        kinds = profile["topology"]["kinds"]
        if (
            set(kinds) - {"cisco_n9kv", "linux", "k8s-kind"}
            or "cisco_n9kv" not in kinds
        ):
            raise ValueError
        validate_kinds(kinds)
    except (KeyError, AttributeError, ValueError, TypeError):
        fail(
            "個別の起動指定を含む Lab profile は複製できません。Image を確認してください。",
            "PROJECT_LAB_PROFILE",
        )
    return {"mgmt": {"ipv4-subnet": str(network)}, "topology": {"kinds": kinds}}


def _fixed_definition(root, source, name):
    expected = source["files"].get(name)
    if not expected or expected["size"] > MAX_INPUT:
        fail("固定した Lab 入力がありません。", "PROJECT_LAB_SOURCE")
    from .lab_project_diff import _config_bytes

    raw = _config_bytes(dict(expected, path=root / name))
    if digest(raw) != expected["sha256"]:
        fail("Lab 入力の内容が変わりました。", "PROJECT_LAB_SOURCE_CHANGED")
    return load_text(raw.decode("utf-8"))


def _generation_design(root, fixed):
    """Carry the published allocation even if the original profile omitted it."""
    from .lab_sizing import from_layout
    source = fixed["source"]
    design = (_fixed_definition(root, source, "lab-design.json")
              if "lab-design.json" in source["files"] else None)
    if design and "reproduction" in design and fixed["state"].get("reproduction"):
        design["reproduction"]["vlans"] = {
            row["vrf"]: row["target"] for rows in fixed["state"]["reproduction"].values()
            for row in rows if row["target"] is not None
        }
    if design and ("composition.json" in source["files"] or {"cpu", "memory_mib"} <= design["defaults"].keys()):
        return design
    layout = _fixed_definition(root.parent / "generated", fixed["state"], "topology.clab.yaml")["topology"]
    effective = from_layout(layout, fixed["hosts"])
    if design:
        effective["overrides"] = design["overrides"]
        for key in ("delivery", "n9kv_startup", "reproduction"):
            if key in design:
                effective[key] = design[key]
    return effective


def _editable_composition(root, fixed, generation):
    source = fixed["source"]
    if "composition.json" not in source["files"]:
        return None
    composition = _fixed_definition(root, source, "composition.json")["document"]
    composition["spec"]["base"]["generation_id"] = generation
    composition["metadata"]["revision"] = 1
    result=json.loads((root.parent/"generated/composition-result.json").read_text())
    if "assignments" in result or "assignments" in composition["spec"]:
        composition["spec"]["assignments"]=result.get("assignments",{})
    intent = fixed["state"].get("endpoint_intent")
    # A later CSV replacement takes precedence, including an empty replacement.
    if intent is not None:
        if not intent.get("kind_plan"):
            composition["spec"].pop("kind_options", None)
        composition["spec"]["endpoints"] = dict(
            linux_csv=intent["csv"]["linux"], kind_cluster_csv=intent["csv"]["kind"],
            image_profile=yml(intent["image_profile"]),
        )
    return composition


def update_inputs(project, state):
    """Recover verified inputs for the selected plan, including endpoint derivatives."""
    lab = state.get("lab")
    if state["pending"] or not lab or state["drift"]:
        fail("現行台帳と公開途中の処理を確認してください。", "PROJECT_CONFLICT")
    name, generation = lab["lab_id"], lab["generation_id"]
    fixed = read_generation(project, name, generation)
    if digest(encoded(fixed["state"])) != lab["generation_sha256"]:
        fail("公開世代を照合できません。", "PROJECT_LAB_GENERATION")
    resolve(project, name, generation, fixed)
    root = project.path(f"labs/{name}/generations/{generation}/inputs")

    def definition(path):
        value = _fixed_definition(root, fixed["source"], path)
        _no_references(value)
        load_text(yml(value))
        return value

    parameters = definition("lab-parameters.yaml")
    subnet = parameters["spec"]["management"]["ipv4_subnet"]
    profile = definition("clab-lab-profile.yaml")
    _clone_profile(profile, _network(subnet))
    fabrics = definition("fabrics.yaml")
    intent = fixed["state"].get("endpoint_intent")
    composition = _editable_composition(root, fixed, generation)
    counts = (
        {k: len(list(csv.DictReader(v.splitlines()))) for k, v in intent["csv"].items()}
        if intent
        else {}
    )
    return dict(
        base=state["current"],
        management_policy=_management_policy(root.parent, fixed),
        material_sha256=fixed["source"]["package_manifest_sha256"],
        render_revision=fixed["state"].get("render_revision"),
        current_render_revision=RENDER_REVISION,
        composition=composition,
        endpoint_inputs=dict(linux_csv=intent["csv"]["linux"], kind_cluster_csv=intent["csv"]["kind"],
                             image_profile=yml(intent["image_profile"])) if intent else {},
        generation=generation,
        lab_id=name,
        lab_parameters=yml(parameters),
        subnet=subnet,
        profile=profile,
        fabrics=yml(fabrics),
        endpoints=counts,
        design=_generation_design(root, fixed),
        hosts={
            v["hostname"]: dict(ip=v["ip"], fabrics=v["fabric_ids"])
            for v in state["rows"]
        },
    )


def _endpoints(project, lab_id, generation_id, intent, actor, check):
    if not intent:
        return generation_id
    from .lab_endpoint_generation import create

    rows = intent["csv"]
    if not any(list(csv.DictReader(text.splitlines())) for text in rows.values()):
        return generation_id
    return create(
        project,
        lab_id,
        generation_id,
        rows["linux"],
        rows["kind"],
        kind_plan=intent.get("kind_plan"),
        image_profile=yml(intent["image_profile"]),
        actor=actor,
        check=check,
    )["generation_id"]


def selected(project, lab_id, generation_id):
    """Pin a complete generation, including its network basis for endpoint edits."""
    data = read_generation(project, lab_id, generation_id)
    resolve(project, lab_id, generation_id, data)
    if data["source"].get("config_content") != "sanitized":
        fail("複製元は sanitized の生成世代に限定します。", "PROJECT_LAB_SOURCE")
    return data


def clone_hosts(data, target_hosts, mode=None):
    from .lab_sizing import targets
    if mode not in (None, "exact"):
        from .target_selection import resolve_target_hosts, TargetSelectionError
        try:
            target_hosts = resolve_target_hosts(
                [{"hostname": name, "device_type": row.get("device_type", "")}
                 for name, row in sorted(data["hosts"].items())],
                {}, None, targets=target_hosts, mode=mode
            ).matched_hosts
        except TargetSelectionError:
            fail("複製元の機器名に一致する文字列を指定してください。", "PROJECT_LAB_PROFILE")
    chosen = targets(target_hosts if target_hosts is not None else sorted(data["hosts"]), data["hosts"])
    intent = data["state"].get("endpoint_intent")
    if intent:
        selected_names = set(chosen)
        missing = {row[key] for raw in intent["csv"].values()
                   for row in csv.DictReader(raw.splitlines()) for key in ("LEAF1", "LEAF2")
                   if row[key] not in selected_names}
        if missing:
            fail("Linux・kind の接続先を選択してください。対象外の機器 " + "、".join(sorted(missing)[:20]), "PROJECT_LAB_PROFILE")
    return chosen


def clone(
    source,
    target,
    source_lab_id,
    generation_id,
    lab_id,
    management_subnet,
    *,
    actor="cli",
    check=lambda: None,
    expected_hash=None,
    target_hosts=None,
    target_hosts_match=None,
    expected_target=None,
    web_origin=None,
):
    check()
    key(source_lab_id)
    key(lab_id)
    key(generation_id)
    if lab_id == source_lab_id:
        fail("複製元と異なる Lab ID を指定してください。", "PROJECT_CONFLICT")
    dest = target.inspect()
    if dest["project"].get("backend") != "containerlab":
        fail("複製先に専用 Project を指定してください。", "PROJECT_LAB_BACKEND")
    if (
        dest["current"]
        or dest["pending"]
        or active(target)
        or (expected_target is not None and dest["project"]["id"] != expected_target)
    ):
        fail("初期化済みの空の複製先を確認してください。", "PROJECT_CONFLICT")
    data = selected(source, source_lab_id, generation_id)
    frozen = data["source"]
    if source.root == target.root or frozen["project_id"] == dest["project"]["id"]:
        fail("複製先は別の Project にしてください。", "PROJECT_CONFLICT")
    fingerprint = digest(encoded(data["state"]))
    if expected_hash is not None and expected_hash != fingerprint:
        fail("複製元の固定世代が変わりました。", "PROJECT_LAB_SOURCE_CHANGED")
    root = source.path(f"labs/{source_lab_id}/generations/{generation_id}/inputs")
    chosen = clone_hosts(data, target_hosts, target_hosts_match)
    composition = None
    doc = _editable_composition(root, data, None)
    if doc:
        from .lab_composition import evidence
        if set(chosen) != set(data["hosts"]):
            fail("追加構成を含む世代は全機器を複製し、複製先で除外を確認してください。", "PROJECT_LAB_COMPOSITION")
        chosen = doc["spec"]["selected"]
        composition = dict(document=doc, binding=evidence(target, lab_id, doc, root / "evidence" / frozen["package_id"]))
    design = _generation_design(root, data)
    overrides = design["overrides"]
    design.update(hosts=chosen, overrides={k: overrides[k] for k in chosen if k in overrides})
    network = _network(management_subnet)
    parameters = _fixed_definition(root, frozen, "lab-parameters.yaml")
    _no_references(parameters)
    mgmt = parameters["spec"]["management"]
    previous = _network(mgmt["ipv4_subnet"])
    if "external" in mgmt:
        # A different Project cannot inherit the source network or its reservations.
        mgmt = parameters["spec"]["management"] = {}
    if previous.overlaps(network):
        fail(
            "複製元と重ならない管理 subnet を指定してください。", "PROJECT_LAB_ADDRESS"
        )
    if "gateway" in mgmt:
        try:
            offset = int(ipaddress.IPv4Address(mgmt["gateway"])) - int(
                previous.network_address
            )
            if not 0 < offset < min(previous.num_addresses, network.num_addresses) - 1:
                raise ValueError
            mgmt["gateway"] = str(network.network_address + offset)
        except ValueError:
            fail("複製時の gateway を変換できません。", "PROJECT_LAB_ADDRESS")
    mgmt["ipv4_subnet"] = str(network)
    profile = _clone_profile(
        _fixed_definition(root, frozen, "clab-lab-profile.yaml"), network
    )
    fabrics = _fixed_definition(root, frozen, "fabrics.yaml")
    package_id = frozen.get("package_id")
    if (
        not package_id
        or Path(package_id).name != package_id
        or package_id in {".", ".."}
    ):
        fail("固定した Package ID が不正です。", "PROJECT_LAB_SOURCE")
    prefix = f"evidence/{package_id}/"
    expected = {
        name[len(prefix) :]: item
        for name, item in frozen["files"].items()
        if name.startswith(prefix)
    }
    check()
    with tempfile.TemporaryDirectory(dir=target.root) as temporary:
        directory = Path(temporary)
        for name, content in (
            ("parameters", parameters),
            ("profile", profile),
            ("fabrics", fabrics),
        ):
            (directory / name).write_text(yml(content))
        record = freeze_source(
            target,
            lab_id,
            root / prefix,
            lab_parameters=directory / "parameters",
            clab_lab_profile=directory / "profile",
            fabric_definition=directory / "fabrics",
            design=design or None,
            composition=composition,
            expected_files=expected,
            actor=actor,
            check=check,
            expected_project=dest["project"]["id"],
            web_origin=web_origin,
            clone_origin=dict(
                source_generation_id=generation_id, generation_sha256=fingerprint
            ),
        )
    if record["project_id"] != dest["project"]["id"]:
        fail("複製先 Project が変わりました。", "PROJECT_CONFLICT")
    ident = record["generation_id"]
    render_configs(target, lab_id, ident, check=check)
    render_topology(target, lab_id, ident, check=check)
    ident = _endpoints(
        target, lab_id, ident, data["state"].get("endpoint_intent"), actor, check
    )
    if selected(source, source_lab_id, generation_id)["state"] != data["state"]:
        fail("複製中に元の世代が変わりました。", "PROJECT_LAB_SOURCE_CHANGED")
    check()
    return target.plan_lab(
        lab_id,
        ident,
        server_id="local",
        route_id="direct",
        actor=actor,
        expected_base=None,
    )


def generate(
    project,
    lab_id,
    evidence_import,
    *,
    actor,
    server_id,
    route_id,
    check=lambda: None,
    expected_base=...,
    expected_project=None,
    **inputs,
):
    """Freeze a new import and revalidate the published endpoint intent on it."""
    from .lab_project_sources import verify_source

    check()
    baseline = project.inspect()
    if baseline["pending"] or (
        expected_base is not ... and baseline["current"] != expected_base
    ):
        fail("受付後に公開台帳が変更されました。", "PROJECT_CONFLICT")
    previous = baseline.get("lab")
    mapping, intent = [], None
    if previous:
        if previous["lab_id"] != lab_id:
            fail("公開済み Lab ID と一致させてください。", "PROJECT_LAB_GENERATION")
        ident = previous["generation_id"]
        prior = read_generation(project, lab_id, ident)
        if "composition.json" in prior["source"]["files"]:
            fail("追加構成を保持するため、公開済みの構成定義を読み込んで計画してください。", "PROJECT_CONFLICT")
        if digest(encoded(prior["state"])) != previous["generation_sha256"]:
            fail("公開版の生成世代が変更されています。", "PROJECT_LAB_GENERATION")
        resolve(project, lab_id, ident, prior)
        intent = prior["state"].get("endpoint_intent")
        root, prior_source = verify_source(project, lab_id, ident)
        if inputs.get("design") is None:
            inherited = _generation_design(root / "inputs", prior)
            if "lab-design.json" in prior_source["files"]:
                inputs["design"] = inherited
            else:
                inputs["inherited_defaults"] = inherited["defaults"]
        with (root / "generated/node-map.csv").open(newline="") as stream:
            mapping = list(csv.DictReader(stream))
    record = freeze_source(
        project,
        lab_id,
        evidence_import,
        actor=actor,
        check=check,
        expected_project=expected_project or baseline["project"]["id"],
        **inputs,
    )
    ident = record["generation_id"]
    render_configs(project, lab_id, ident, previous_mapping=mapping, check=check)
    render_topology(project, lab_id, ident, check=check)
    ident = _endpoints(project, lab_id, ident, intent, actor, check)
    check()
    return project.plan_lab(
        lab_id,
        ident,
        server_id=server_id,
        route_id=route_id,
        actor=actor,
        expected_base=baseline["current"],
    )


def _management_policy(root, fixed):
    params = _fixed_definition(root / "inputs", fixed["source"], "lab-parameters.yaml")
    external = params["spec"].get("management", {}).get("external")
    if external:
        p = external["profile"]
        return dict(server=p["server"], network=p["network"], revision=p["revision"],
                    enabled=p.get("external_access", False), legacy="external_access" not in p)
    return None


def detail(project, plan):
    from .lab_project_diff import compare

    lab = plan["lab"]
    with project.locked(readonly=True) as db:
        from .lab_project_inventory import verify_fixed_plan

        verify_fixed_plan(project, db, lab)
        prior = project._plan(db, plan["base"])["lab"] if plan["base"] else None
        if prior:
            verify_fixed_plan(project, db, prior)
        state = project._inspect(db)
    diff = compare(
        project,
        lab["lab_id"],
        prior["generation_id"] if prior else None,
        lab["generation_id"],
    )
    root = project.path(f"labs/{lab['lab_id']}/generations/{lab['generation_id']}")
    from .lab_project_diff import _config_bytes

    fixed = read_generation(project, lab["lab_id"], lab["generation_id"])
    if digest(encoded(fixed["state"])) != lab["generation_sha256"]:
        fail("対象の世代が変更されました。", "PROJECT_LAB_GENERATION")
    if prior and fixed["source"].get("config_content")=="sanitized":
        from .lab_material_diff import generation, difference
        prior_source=read_generation(project,lab["lab_id"],prior["generation_id"])["source"]
        if prior_source.get("config_content")=="sanitized" and prior_source.get("package_manifest_sha256") and fixed["source"].get("package_manifest_sha256"):
            diff["materials"]=difference(generation(project,lab["lab_id"],prior["generation_id"]),
                                        generation(project,lab["lab_id"],lab["generation_id"]))
    from .lab_build import generation as build_summary
    mapping = fixed["state"]["files"].get("node-map.csv")
    original = {}
    if mapping:
        raw = _config_bytes(dict(mapping, path=root / "generated/node-map.csv"))
        if digest(raw) != mapping["sha256"]:
            fail("管理 IP 対応表が変更されました。", "PROJECT_LAB_GENERATION")
        original = {
            r["target_hostname"]: r["source_mgmt_ip"]
            for r in csv.DictReader(raw.decode().splitlines())
        }
    return dict(
        source_management=original,
        build=build_summary(root, fixed),
        render_revision=fixed["state"].get("render_revision"),
        management_policy=_management_policy(root, fixed),
        package_sha256=fixed["source"].get("package_manifest_sha256"),
        plan_id=plan["id"],
        generation_id=lab["generation_id"],
        lab_id=lab["lab_id"],
        base=plan["base"],
        rows=plan["rows"],
        fabrics=plan["fabrics"],
        warnings=plan["warnings"],
        changes=plan["changes"],
        diff=diff,
        published=state["current"] == plan["id"],
        runtime_ready=False,
    )
