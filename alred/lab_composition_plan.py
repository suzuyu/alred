"""Offline review and reproducible generation for LabComposition."""

from copy import deepcopy
from contextlib import contextmanager
import os
import csv
import json
from pathlib import Path
import tempfile

from . import __version__, lab_policy, lab_sizing
from .lab_composition import CONFLICT, SECTIONS, _state, evidence, parse, require
from .lab_endpoint_csv import read_csv
from .lab_project_diff import read_generation
from .lab_images import endpoint_images
from .lab_project_generation import render_configs, render_topology
from .lab_project_inventory import preview
from .lab_project_sources import freeze_source, verify_source
from .project import Project, MAX_INPUT, digest, encoded, load_text


def canonical(doc):
    value = deepcopy(doc)
    spec = value["spec"]
    for collection in SECTIONS:
        spec[collection] = sorted(
            spec.get(collection, []), key=lambda entry: entry["id"]
        )
    if "templates" in spec:
        spec["templates"].sort(key=lambda t: (t["id"], t["revision"]))
    spec["selected"].sort()
    spec["removed_links"] = sorted(spec.get("removed_links", []))
    for link in spec["links"]:
        if "a" in link and "b" in link and encoded(link["b"]) < encoded(link["a"]):
            link["a"], link["b"] = link["b"], link["a"]
    for bundle in spec["bundles"]:
        if "members" in bundle:
            bundle["members"].sort()
    return value


def _inputs(project, lab_id, doc, directory, definitions, design, acknowledged):
    binding = evidence(project, lab_id, doc, directory, acknowledged=acknowledged)
    generation = binding["generation_id"]
    previous = []
    addresses = {}
    prior = {}
    old_bundles = {}
    prior_interfaces = []
    old = None
    old_hosts = []
    old_images = {}
    if generation:
        root, source = verify_source(project, lab_id, generation)
        inputs = root / "inputs"
        fixed = read_generation(project, lab_id, generation)
        from .virtual_lab import _editable_composition

        old = _editable_composition(inputs, fixed, generation)
        spec = doc["spec"]
        if old:
            for section in (*SECTIONS, "removed_links"):
                if section not in spec:
                    spec[section] = old["spec"].get(section, [])
        intent = fixed["state"].get("endpoint_intent")
        if intent and "endpoints" not in spec:
            from .project import yml

            if old and "kind_options" in old["spec"] and "kind_options" not in spec:
                spec["kind_options"]=old["spec"]["kind_options"]
            spec["endpoints"] = dict(
                linux_csv=intent["csv"]["linux"],
                kind_cluster_csv=intent["csv"]["kind"],
                image_profile=yml(intent["image_profile"]),
            )
        layout = load_text((root / "generated/topology.clab.yaml").read_text())[
            "topology"
        ]
        old_hosts = sorted(layout["nodes"])
        old_images = endpoint_images(layout)
        if directory is None:
            directory = inputs / "evidence" / source["package_id"]
        defaults = dict(
            lab_parameters="lab-parameters.yaml",
            clab_lab_profile="clab-lab-profile.yaml",
            fabric_definition="fabrics.yaml",
        )
        for option, path in defaults.items():
            if definitions.get(option) is None:
                definitions[option] = inputs / path
        if design is None and "lab-design.json" in source["files"]:
            design = load_text((inputs / "lab-design.json").read_text())
        with (root / "generated/node-map.csv").open(newline="") as fp:
            previous = list(csv.DictReader(fp))
        if "composition.json" in source["files"]:
            record = json.loads(
                (root / "generated/composition-result.json").read_text()
            )
            addresses = record["addresses"]
            prior = record.get("assignments", {})
            old_bundles = {g["id"]: g["members"] for g in record.get("bundles", [])}
            prior_interfaces = record.get("interfaces", [])
    spec = doc["spec"]
    from .lab_composition_templates import validate

    validate(spec, old["spec"] if old else None)
    from .lab_composition_allocations import ledger

    excluded = (
        ledger(project, project.inspect()["project"]["id"])
        if spec.get("templates")
        else []
    )
    kind_plan = None
    if "kind_options" in spec:
        from .lab_kind_options import plan
        rows = read_csv(spec.get("endpoints", {}).get("kind_cluster_csv", ""), kind=True)
        kind_plan = plan(spec["kind_options"], project.inspect()["project"]["name"].lower(), lab_id.lower(), rows)
    selected = spec["selected"]
    if design is None:
        design = dict(hosts=selected)
    design = lab_sizing.validate(design)
    require(design["hosts"] == selected, "構成定義と規模の対象機器が一致しません。")
    previous = [row for row in previous if row["source_hostname"] in selected]
    return (
        dict(
            document=canonical(doc),
            **({"kind_plan":kind_plan} if kind_plan else {}),
            binding=binding,
            previous_addresses=addresses,
            prior_hosts=old_hosts,
            previous_assignments=prior,
            excluded=excluded,
            previous_bundles=old_bundles,
            previous_interfaces=prior_interfaces,
        ),
        directory,
        design,
        previous,
        old_images,
    )


def _context(project, lab_id, expected_project):
    with project.locked(readonly=True) as db:
        state = _state(project, db, lab_id, expected_project)
        require(
            not state["pending"] and not state["drift"],
            "公開状態を確認してください。",
            CONFLICT,
        )
        return dict(
            project_id=state["project"]["id"],
            lab_id=lab_id,
            base=state["current"],
            policy_revision=lab_policy.allow_update(db),
            tool_version=__version__,
            generation=(state.get("lab") or {}).get("generation_id"),
        )


def _generate(project, lab_id, directory, inputs, previous, old_images, *, actor, check):
    source = freeze_source(
        project, lab_id, directory, actor=actor, check=check, **inputs
    )
    ident = source["generation_id"]
    render_configs(project, lab_id, ident, previous_mapping=previous, check=check)
    render_topology(project, lab_id, ident, check=check)
    spec = inputs["composition"]["document"]["spec"]
    endpoint = spec.get("endpoints", {})
    linux = endpoint.get("linux_csv", "")
    kind = endpoint.get("kind_cluster_csv", "")
    count_linux = len(read_csv(linux))
    count_kind = len(read_csv(kind, kind=True))
    if count_linux or count_kind:
        from .lab_endpoint_generation import create

        ident = create(
            project,
            lab_id,
            ident,
            linux,
            kind,
            kind_plan=inputs["composition"].get("kind_plan"),
            image_profile=endpoint.get("image_profile", ""),
            actor=actor,
            check=check,
        )["generation_id"]
    elif endpoint.get("image_profile", "").strip():
        # Removing the last endpoint must not leave an unchecked override.
        from .lab_images import profile

        profile(endpoint["image_profile"], (), ())
    view = preview(project, lab_id, ident)
    fixed = read_generation(project, lab_id, ident)
    root = project.path(f"labs/{lab_id}/generations/{ident}/generated")
    layout = load_text((root / "topology.clab.yaml").read_text())["topology"]
    result = json.loads((root / "composition-result.json").read_text())
    from .lab_composition_platforms import NX, add_estimate

    design = lab_sizing.from_layout(
        layout, [h for h in fixed["hosts"] if layout["nodes"][h]["kind"] == NX]
    )
    if "assignments" in result:
        result["address_assignments"] = result["assignments"]
    result.update(
        hosts=sorted(layout["nodes"]),
        removed_hosts=sorted(
            set(inputs["composition"].get("prior_hosts", [])) - layout["nodes"].keys()
        ),
        linux=count_linux,
        kind_nodes=count_kind,
        resources=lab_sizing.total(
            len(design["hosts"]),
            design["defaults"],
            design["overrides"].values(),
            count_linux,
            count_kind,
        ),
        config_hashes={h: c["sha256"] for h, c in fixed["configs"].items()},
        link_count=len(layout.get("links", [])),
        assignments={row["hostname"]: row["fabric_ids"] for row in view["rows"]},
    )
    images = endpoint_images(layout)
    changes = [
        dict(name=name, before=old_images.get(name), after=images.get(name))
        for name in sorted(images.keys() | old_images.keys())
        if old_images.get(name) != images.get(name)
    ]
    if changes:
        result["image_changes"] = changes
    add_estimate(result["resources"], layout)
    return ident, result


@contextmanager
def _accept_once(project, action, context, draft):
    """Serialize the short real generation. A terminated worker releases flock."""
    import fcntl
    from .lab_composition import check_draft
    from .lab_project_inventory import verify_fixed_plan

    fd = os.open(
        project.path(".alred/composition.lock"),
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(
                False, "構成を生成しています。完了後に再確認してください。", CONFLICT
            )
        with project.locked(readonly=True) as db:
            if draft:
                check_draft(db, context["project_id"], context["lab_id"], draft)
            row = db.execute(
                "SELECT plan_id FROM audit WHERE action=? AND plan_id IN (SELECT id FROM plans) ORDER BY rowid DESC LIMIT 1", (action,)
            ).fetchone()
            before = project._plan(db, row[0]) if row else None
            if before:
                verify_fixed_plan(project, db, before["lab"])
                from .lab_composition_allocations import verify

                verify(project, db, before)
        yield before
    finally:
        os.close(fd)


def prepare(
    project,
    lab_id,
    text,
    *,
    actor,
    directory=None,
    lab_parameters=None,
    clab_lab_profile=None,
    fabric_definition=None,
    design=None,
    acknowledged=False,
    accept=None,
    check=lambda: None,
    expected_project=None,
    expected_base=...,
    expected_files=None,
    web_origin=None,
    template_origin=None,
):
    """A check uses a disposable local Project. Acceptance repeats the verified transform."""
    check()
    context = _context(project, lab_id, expected_project)
    require(
        expected_base is ... or expected_base == context["base"],
        "基準台帳が変更されました。",
        CONFLICT,
    )
    doc = parse(text)
    doc["spec"]["selected"].sort()
    require(
        doc["spec"]["base"].get("generation_id") == context["generation"],
        "構成の基準世代を現在の公開世代と照合してください。",
        CONFLICT,
    )
    reference = doc["metadata"].pop("draft_id", None)
    definitions = dict(
        lab_parameters=lab_parameters,
        clab_lab_profile=clab_lab_profile,
        fabric_definition=fabric_definition,
    )
    composition, directory, design, previous, old_images = _inputs(
        project, lab_id, doc, directory, definitions, design, acknowledged
    )
    draft = None
    if reference:
        from .lab_composition import check_draft

        draft = dict(
            draft_id=reference,
            revision=doc["metadata"]["revision"],
            binding=composition["binding"],
        )
        with project.locked(readonly=True) as db:
            check_draft(db, context["project_id"], lab_id, draft)
    inputs = dict(
        composition=composition,
        design=design,
        acknowledge_sensitive_config=acknowledged,
        expected_files=expected_files,
        template_origin=template_origin,
    )
    with tempfile.TemporaryDirectory(prefix="alred-composition-") as tmp:
        hashes = {}
        for option, raw in definitions.items():
            require(raw, f"{option} を指定してください。")
            path = Path(raw)
            require(
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_size <= MAX_INPUT,
                "生成条件には 2 MiB 以下の通常ファイルを指定してください。",
            )
            value = path.read_bytes()
            require(len(value) <= MAX_INPUT, "生成条件が上限を超えています。")
            inputs[option] = Path(tmp) / (option + ".yaml")
            inputs[option].write_bytes(value)
            hashes[option] = digest(encoded(load_text(value.decode("utf-8"))))
        sandbox = Path(tmp) / "review"
        sandbox.mkdir(mode=0o700)
        trial = Project(sandbox)
        trial.init("Review", "lab", backend="containerlab")
        _, summary = _generate(
            trial, lab_id, directory, inputs, previous, old_images, actor=actor, check=check
        )
        fingerprint = digest(
            encoded(
                dict(
                    context=context,
                    draft=draft,
                    composition=composition,
                    definitions=hashes,
                    design=design,
                    template_origin=template_origin,
                    summary=summary,
                )
            )
        )
        require(
            _context(project, lab_id, context["project_id"]) == context,
            "確認中に公開状態が変わりました。",
            CONFLICT,
        )
        if accept is None:
            return dict(
                schema_version=1,
                confirmation=fingerprint,
                summary=summary,
                context=context,
            )
        require(
            accept == fingerprint,
            "構成定義または生成条件が変更されました。再確認してください。",
            CONFLICT,
        )
        action = "lab.composition.plan." + digest(encoded([fingerprint, web_origin]))
        with _accept_once(project, action, context, draft) as before:
            check()
            require(
                _context(project, lab_id, context["project_id"]) == context,
                "基準台帳が変わりました。",
                CONFLICT,
            )
            if before:
                return before
            inputs.update(expected_project=context["project_id"], web_origin=web_origin)
            ident, actual = _generate(
                project, lab_id, directory, inputs, previous, old_images, actor=actor, check=check
            )
            check()
            require(
                actual == summary
                and _context(project, lab_id, context["project_id"]) == context,
                "生成結果が確認内容と一致しません。",
                CONFLICT,
            )
            return project.plan_lab(
                lab_id,
                ident,
                server_id="local",
                route_id="direct",
                actor=actor,
                expected_base=context["base"],
                composition_receipt=(action, context["policy_revision"], draft),
            )
