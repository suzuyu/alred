"""Closed trial catalogue. The caller never supplies a topology, path or command."""

import hashlib
import re
import secrets
import time
from copy import deepcopy
from pathlib import Path

import yaml

from . import lab_sizing, clab_servers, clab_image_catalog, clab_setup
from .clab_environment import DIGEST, TAG
from .clab_image_archive import matches_id
from .clab_image_load_plan import inspect_metadata
from .constants import DEFAULT_CISCO_N9KV_KIND_IMAGE
from .lab_lifecycle import digest
from .lab_runtime_identity import runtime_name
from .lab_start_resources import requirements

NX = DEFAULT_CISCO_N9KV_KIND_IMAGE.rsplit(":", 1)[0]
PATTERNS = {
    "linux": ("基本試験", "Linux 2 台を直結", "約 1 分"),
    "image": ("Image 転送試験", "Linux 2 台と Image の転送照合", "1～5 分"),
    "boot": ("N9Kv 起動試験", "N9Kv 1 台の NX-OS 応答", "5～15 分"),
    "link": ("N9Kv 接続試験", "N9Kv 2 台の LLDP と疎通", "10～20 分"),
    "l2": ("L2 通信試験", "N9Kv 1 台と Linux 2 台、VLAN 100", "5～15 分"),
}
require = clab_setup.require


def validate(plan):
    preview = plan.get("action") == "preview"
    required = {"stage", "action", "pattern"}
    optional = {"choice", "method"}
    if plan.get("pattern") in ("linux","boot","l2"):
        optional.add("external_network")
        if "external_network" in plan:
            from .lab_management import name
            require(name(plan["external_network"]), "外部管理網を確認してください。")
    if plan.get("pattern") == "l2":
        optional.update(("linux_choice", "linux_method"))
    if plan.get("pattern") in ("boot", "link", "l2"):
        optional.update(lab_sizing.KEYS)
    require(
        plan.get("stage") == "smoke"
        and isinstance(plan.get("pattern"), str)
        and plan["pattern"] in PATTERNS
        and plan.get("action") in ("run", "preview")
        and (
            required <= plan.keys() <= required | optional
            if preview
            else required | {"choice", "method", "nonce", "approve"}
            <= plan.keys()
            <= required | optional | {"nonce", "approve"}
        )
        and all(
            plan.get(k, "installed") in ("installed", "transfer", "missing")
            for k in ("method", "linux_method")
        )
        and all(
            type(plan[k]) is int and 1 <= plan[k] <= 2**31 - 1
            for k in lab_sizing.KEYS
            if k in plan
        )
        and all(
            isinstance(plan[k], str) and re.fullmatch("[0-9a-f]{64}", plan[k])
            for k in ("choice", "linux_choice", "approve")
            if k in plan
        )
        and (
            preview
            or isinstance(plan["nonce"], str)
            and re.fullmatch("[0-9a-f]{32}", plan["nonce"])
        ),
        "試験パターンと承認内容を確認してください。",
    )
    return dict(plan)


def startup(pattern, host):
    lines = ["hostname " + host]
    if pattern == "link":
        local, peer = (1, 2) if host == "nx1" else (2, 1)
        lines += [
            "feature lldp",
            "interface Ethernet1/1",
            "  no switchport",
            f"  mac-address 0200.0000.000{local}",
            f"  ip address 192.0.2.{local}/30",
            f"  ip arp 192.0.2.{peer} 0200.0000.000{peer}",
            "  no shutdown",
        ]
    if pattern == "l2":
        lines.append("vlan 100")
        for i in (1, 2):
            lines += [
                f"interface Ethernet1/{i}",
                "  switchport",
                "  switchport mode access",
                "  switchport access vlan 100",
                "  spanning-tree port type edge",
                "  no shutdown",
            ]
    return "\n".join(lines) + "\n"


def topology(name, pattern, reference, *, allocation=None, linux=None):
    from .clab_smoke import recipe

    top = recipe(name)
    if linux:
        for node in top["topology"]["nodes"].values():
            node["image"] = linux["reference"]
    if pattern in ("linux", "image"):
        return top, {}
    layout = top["topology"]
    if pattern != "l2":
        layout["nodes"] = {}
    configs = {}
    for host in ["nx1", "nx2"] if pattern == "link" else ["nx1"]:
        values = lab_sizing.allocation(
            allocation if allocation is not None else lab_sizing.BASE
        )
        layout["nodes"][host] = {
            "kind": "cisco_n9kv",
            "image": reference,
            "network-mode": "none",
            "startup-config": f"startup-config/{host}_run.txt",
            "env": {env: values[key] for key, env in lab_sizing.KEYS.items()},
        }
        configs[host] = startup(pattern, host)
    layout["links"] = [
        dict(endpoints=ends)
        for ends in {
            "boot": [],
            "link": [["nx1:eth1", "nx2:eth1"]],
            "l2": [["left:eth1", "nx1:eth1"], ["nx1:eth2", "right:eth1"]],
        }[pattern]
    ]
    return top, configs


def structure(name, pattern, selected):
    top, configs = topology(
        name,
        pattern,
        selected["reference"],
        allocation=selected.get("allocation"),
        linux=selected.get("linux") if pattern == "l2" else None,
    )
    if selected.get("external"):
        from .clab_trial_management import apply
        apply(top, configs, selected["external"])
    return top, configs


def annotated(data, top):
    """Annotate only the deterministic, closed trial template, in dump order."""
    nodes = top["topology"]["nodes"]
    tags = [nodes[name]["image"] for name in sorted(nodes)]
    require(all(re.fullmatch(r"[A-Za-z0-9_./:-]+", tag) for tag in tags))
    lines = data.decode().splitlines(keepends=True)
    places = [i for i, line in enumerate(lines) if line.startswith("      image: ")]
    require(len(places) == len(tags))
    for i, tag in reversed(list(zip(places, tags))):
        lines.insert(i, "      # " + tag + "\n")
    return "".join(lines).encode()


def members(selected):
    return [selected, selected["linux"]] if "linux" in selected else [selected]


def drawing(name, pattern, selected):
    from .clab_smoke import IMAGE, APPROVED

    top, configs = structure(name, pattern, selected)
    doc = deepcopy(top)
    for n in doc["topology"]["nodes"].values():
        n["image"] = (
            IMAGE.split(":")[0] + "@" + APPROVED
            if n["kind"] == "linux"
            else selected["pinned"]
        )
        n["image-pull-policy"] = "Never"
    data = yaml.safe_dump(doc, allow_unicode=True).encode()
    if selected.get("tag_comments"):
        data = annotated(data, top)
    return dict(
        pattern=pattern,
        topology=doc["topology"],
        configs=configs,
        yaml=data.decode(),
        execution_yaml_sha256=hashlib.sha256(data).hexdigest(),
        resources=requirements(top),
    )


def options(db, server, project, identity, pattern, method):
    from .clab_smoke import IMAGE, APPROVED

    status = clab_servers.view(db, server["id"])
    require(
        status["server"] == server
        and server["enabled"]
        and ("*" in server["allowed_projects"] or project in server["allowed_projects"])
    )
    snap = status["latest"]["result"] if status["environment_confirmed"] else {}
    rows = {x["repository"] + ":" + x["tag"]: x for x in snap.get("images") or []}
    nx = pattern not in ("linux", "image", "l2-linux")
    choices = []

    def add(ref, record=None):
        if nx:
            if not ref.startswith(NX + ":") or not TAG.fullmatch(ref[len(NX) + 1 :]):
                return
        elif pattern != "l2-linux":
            if ref != IMAGE:
                return
        elif ref.rsplit(":", 1)[0] != IMAGE.rsplit(":", 1)[0] or not TAG.fullmatch(
            ref.rsplit(":", 1)[-1]
        ):
            return
        row = rows.get(ref)
        iid = row["image_id"] if row else None
        digests = sorted((row or {}).get("repo_digests", []))
        reason = ""
        if not nx and row and APPROVED not in digests:
            reason = "承認済み Linux digest と一致する Image が必要です。"
        if not row and not record and nx:
            reason = "N9Kv が未確認です。Image を導入して再診断するか、転送方法を選んでください。"
        if record:
            info = record["inspection"]
            inspect_metadata(info)
            require(record["id"] == info["archive_sha256"])
            if iid and not matches_id(info, iid):
                reason = "同じ TAG に別の Image があります。上書きできません。"
            if not iid:
                iid = info.get("manifest_digest") or info["image_config_digest"]
                if nx and info.get("manifest_digest"):
                    digests = [iid]
            if not nx and APPROVED not in [*digests, info.get("manifest_digest"), iid]:
                reason = "承認済み Linux digest と一致する Image が必要です。"
        if iid:
            require(isinstance(iid, str) and DIGEST.fullmatch(iid))
        pin = NX + "@" + digests[0] if nx and digests else iid or ref
        if not nx:
            pin = IMAGE.rsplit(":", 1)[0] + "@" + APPROVED
        sel = dict(
            reference=ref,
            image_id=iid,
            pinned=pin,
            present=bool(row),
            daemon=snap.get("daemon_id"),
            method=method,
        )
        if record:
            sel.update(
                archive=record["id"],
                revision=record["revision"],
                size=info["archive_bytes"],
            )
        choices.append(dict(**sel, key=digest(sel), blocked=reason))

    if method == "installed":
        if nx:
            for ref in sorted(rows):
                add(ref)
        else:
            if pattern == "l2-linux":
                for ref, row in sorted(rows.items()):
                    if APPROVED in row.get("repo_digests", []):
                        add(ref)
            if not choices:
                add(IMAGE)
                if pattern == "l2-linux" and not choices[0]["present"]:
                    choices[0]["blocked"] = (
                        "承認済み Linux Image が未確認です。再診断するか、転送方法を選んでください。"
                    )
    elif (
        server["transport"] == "ssh"
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='clab_image_artifacts'"
        ).fetchone()
    ):
        for rec in clab_image_catalog.listing(db):
            if set(rec["allowed_projects"]) & {"*", project, identity}:
                add(rec["inspection"]["reference"], rec)
    if method == "missing" and server["transport"] == "ssh":
        offered = {c["reference"] for c in choices}
        for ref, row in sorted(rows.items()):
            if ref not in offered and (nx or APPROVED in row.get("repo_digests", [])):
                add(ref)
    if not choices:
        add(DEFAULT_CISCO_N9KV_KIND_IMAGE if nx else IMAGE)
        if method != "installed":
            choices[0]["blocked"] = (
                "SSH 実行先と、Project に許可された保管済み Image が必要です。Container image 管理で登録してください。"
            )
    from . import clab_image_defaults as defaults

    settings = defaults.policy(db)
    preferred = defaults.resolve(defaults.available(db, settings), settings, project, identity)
    target = preferred.get(defaults.NX if nx else "linux", {})
    def priority(item):
        match = item["reference"] == target.get("reference") and (
            "archive" not in item or item["archive"] == target.get("id")
        )
        return bool(item["blocked"]), not match, not item["present"]

    return sorted(choices, key=priority)


def preview(db, server, project, identity, plan):
    validate(plan)
    pattern = plan["pattern"]
    nx = pattern in ("boot", "link", "l2")
    default = "missing" if nx and server["transport"] == "ssh" else "installed"
    method = plan.get("method", "transfer" if pattern == "image" else default)
    require(
        (pattern != "linux" or method == "installed")
        and (pattern != "image" or method == "transfer")
    )

    def pick(kind, mode, key):
        candidates = options(db, server, project, identity, kind, mode)
        chosen = next(
            (c for c in candidates if c["key"] == plan.get(key, candidates[0]["key"])),
            None,
        )
        require(
            chosen is not None,
            "Image または診断結果が変わりました。再選択してください。",
        )
        return candidates, dict(chosen)

    choices, selected = pick(pattern, method, "choice")
    selected["tag_comments"] = True
    extra = {}
    linux_choices = []
    if pattern == "l2":
        mode = plan.get("linux_method", default)
        linux_choices, linux = pick("l2-linux", mode, "linux_choice")
        selected["linux"] = linux
        extra.update(linux_choice=linux["key"], linux_method=mode)
    if nx:
        settings = lab_sizing.read(db)
        config = settings["resources"]
        ref = selected["reference"]
        overrides = {k: plan[k] for k in lab_sizing.KEYS if k in plan}
        values, _ = lab_sizing.resolve(dict(image=ref, defaults=overrides), config)
        sources = {
            k: "今回のみ"
            if k in overrides
            else "Image 別設定"
            if k in config["images"].get(ref, {})
            else "仮想ラボ共通設定"
            for k in lab_sizing.KEYS
        }
        selected.update(
            allocation=values, sources=sources, revision_resources=settings["revision"]
        )
        extra.update(overrides)
    blocked = any(item["blocked"] for item in members(selected))
    nonce = plan.get("nonce") or secrets.token_hex(16)
    name = runtime_name(project, "smoke", "linux", nonce)
    if plan.get("external_network"):
        from .clab_trial_management import select
        selected["external"] = select(db,server,project,identity,pattern,plan["external_network"],nonce)
        extra["external_network"] = plan["external_network"]
    view = drawing(name, pattern, selected)
    run = dict(
        stage="smoke",
        action="run",
        pattern=pattern,
        method=method,
        choice=selected["key"],
        nonce=nonce,
        **extra,
    )
    from .clab_image_defaults import policy
    run["approve"] = digest([server, project, identity, run, view, selected, policy(db)["revision"]])
    if plan["action"] == "run":
        require(
            not blocked and run == plan,
            "試験の承認内容が変わりました。構成を再確認してください。",
        )
    return dict(
        **view,
        patterns=PATTERNS,
        selected=selected,
        choices=choices,
        linux_choices=linux_choices,
        plan=None if blocked else run,
    )


def stage_image(
    server,
    selected,
    tid,
    store,
    session,
    check,
    directory,
    actor,
    reason,
    lock_root,
    connection,
):
    """An existing tag is never overwritten. On an uncertain load leave the journal intact."""
    from .clab_image_load_service import preview as inspect_load
    from .clab_image_install_service import install
    from .clab_remote_files import RemoteFiles

    require(session and directory and selected["method"] in ("transfer", "missing"))
    parent = Path(store).absolute().parent
    # Full IAM + route checks at each boundary and throughout long hash passes.
    next_check = 0.0

    def heartbeat():
        nonlocal next_check
        if time.monotonic() >= next_check:
            check()
            next_check = time.monotonic() + 0.2

    base = dict(
        directory=directory,
        server_store=store,
        image_store=store,
        image_root=parent / "image-artifacts",
        session=session,
        server_connection=connection,
        revalidate=check,
        check=heartbeat,
    )
    accepted = inspect_load(
        **base,
        server_id=server["id"],
        server_revision=server["revision"],
        artifact_id=selected["archive"],
        artifact_revision=selected["revision"],
    )
    plan = accepted["plan"]
    require(
        plan["artifact"]["reference"] == selected["reference"]
        and matches_id(plan["artifact"], selected["image_id"])
        and plan["state"] in ("ALREADY_PRESENT", "READY")
        and (
            not selected["daemon"] or plan["server"]["daemon_id"] == selected["daemon"]
        ),
        "導入計画の Image・容量・daemon を確認してください。",
    )
    check()
    if plan["load_required"]:
        require(not selected["present"], "導入状態が変化しました。再確認してください。")
        result = install(
            accepted,
            **base,
            journal_root=parent / "image-load-journals",
            lock_root=lock_root or parent / "runtime-locks",
            attempt=tid,
            actor=actor,
            reason=reason,
            confirmation=plan["confirmation"],
            acknowledge=True,
        )
        require(
            result["verified"] and result["load_sent"],
            "Image の導入が未確認です。再送せず journal を照会してください。",
        )
        return "転送・導入確認済み"
    require(
        plan["existing_image_id"] == selected["image_id"], "Image ID が変わりました。"
    )
    if selected["method"] == "missing":
        return "導入済みのため転送・導入を省略"
    path = Path(server["runtime_root"]) / ("trial-image-" + tid)
    from .clab_image_load_service import pinned_source

    *_, source, checked = pinned_source(
        **{k: v for k, v in base.items() if k != "server_connection"},
        server_id=server["id"],
        server_revision=server["revision"],
        artifact_id=selected["archive"],
        artifact_revision=selected["revision"],
    )
    checked()
    with RemoteFiles(session, server["runtime_root"], check=heartbeat) as files:
        files.mkdir_new(path)
        dest = path / "image.tar"
        with source.open("rb") as incoming:
            files.write_new(dest, incoming, selected["size"], selected["archive"])
        checked()
        files.checkpoint()
        files.client.remove(str(dest))
        files.client.rmdir(str(path))
        require(not files.exists(path), "試験アーカイブの撤去を確認してください。")
    return "転送・SHA256 照合済み（導入済みのため load を省略）"
