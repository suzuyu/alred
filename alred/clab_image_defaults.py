"""Resolve initial values only. Image installation still requires an approved plan."""

import json

from . import clab_image_catalog
from .constants import (
    DEFAULT_KIND_CLUSTER_IMAGE,
    DEFAULT_LINUX_KIND_IMAGE,
    DEFAULT_CISCO_N9KV_KIND_IMAGE,
)

NX = "cisco_n9kv"
KINDS = {
    NX: "N9Kv",
    "arista_ceos": "cEOS",
    "srl": "SR Linux（分類のみ）",
    "linux": "Linux サーバー",
    "k8s-kind": "Kubernetes / kind",
    "": "未分類",
}
LEGACY = {"linux": DEFAULT_LINUX_KIND_IMAGE, "k8s-kind": DEFAULT_KIND_CLUSTER_IMAGE}
KNOWN = {
    ref.rsplit(":", 1)[0]: kind
    for kind, ref in {**LEGACY, NX: DEFAULT_CISCO_N9KV_KIND_IMAGE}.items()
}
KNOWN.update(
    {
        "ghcr.io/nokia/srlinux": "srl",
        "ceos": "arista_ceos",
        "arista/ceos": "arista_ceos",
        "ceos-lab": "arista_ceos",
    }
)


def compatible(info, kind):
    repo = info["repository"]
    known = KNOWN.get(repo)
    if not kind:
        return True
    if known and kind != known:
        return False
    if kind == "arista_ceos":
        return "ceos" in repo.split("/")[-1] and info["tag"] != "latest"
    return kind in KINDS


def policy(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='metadata'").fetchone():
        row = db.execute(
            "SELECT value FROM metadata WHERE key='lab-image-defaults'"
        ).fetchone()
        if row:
            return json.loads(row[0])
    return dict(revision=0, kinds={}, defaults={})


def restrict_defaults(db, artifact, projects):
    """Re-registration via CLI must not reactivate a revoked preference later."""
    if "*" in projects:
        return
    settings = policy(db)
    changed = False
    for mapping in settings["defaults"].values():
        for scope in list(mapping):
            if mapping[scope] == artifact and scope not in projects:
                del mapping[scope]
                changed = True
    if changed:
        settings["revision"] += 1
        db.execute(
            "UPDATE metadata SET value=? WHERE key='lab-image-defaults'",
            (json.dumps(settings, sort_keys=True),),
        )


def available(db, settings, items=None):
    """Event 1 survives re-registration. No data migration or writes on read."""
    if items is None:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='clab_image_artifacts'"
        ).fetchone():
            return []
        items = clab_image_catalog.listing(db)
    order = dict(
        db.execute("SELECT artifact_id, id FROM clab_image_events WHERE revision=1")
    )
    result = []
    for item in sorted(items, key=lambda x: order.get(x["id"], 0)):
        info = item["inspection"]
        if info.get("verified") is not True or item["id"] != info.get("archive_sha256"):
            continue
        kind = settings["kinds"].get(item["id"], KNOWN.get(info["repository"], ""))
        result.append((item, kind if compatible(info, kind) else ""))
    return result


def resolve(rows, settings, project, identity=None):
    """Return only eligible suggestions. Project-specific choices precede global ones."""
    result = {}
    scores = {}
    for item, kind in rows:
        allowed = item["allowed_projects"]
        if not kind or not {"*", project, identity}.intersection(allowed):
            continue
        choices = settings["defaults"].get(kind, {})
        ident = item["id"]
        score = 0
        if project != "*" and choices.get(project) == ident:
            score = 2
        elif choices.get("*") == ident and "*" in allowed:
            score = 1
        if score > scores.get(kind, -1):
            scores[kind] = score
            result[kind] = dict(
                id=ident,
                reference=item["inspection"]["reference"],
                source=("初回登録", "全体", "Project")[score],
            )
    return result


def lab_values(db, project, resources):
    settings = policy(db)
    rows = available(db, settings)
    row = db.execute(
        "SELECT metadata_id FROM project_identities WHERE scope_id=?", (project,)
    ).fetchone()
    identity = row[0] if row else None
    selected = resolve(rows, settings, project, identity)
    from .lab_capability import visible as profiles
    # A resource override can disclose an otherwise hidden repository name.
    hidden = set()
    visible = set()
    for item, _ in rows:
        target = (
            visible
            if {"*", project, identity}.intersection(item["allowed_projects"])
            else hidden
        )
        target.add(item["inspection"]["reference"])
    for ref in hidden - visible:
        resources["images"].pop(ref, None)
    return dict(
        legacy=LEGACY,
        profiles=profiles(settings, rows, {"*", project, identity} - {None}),
        values={**LEGACY, **{k: v["reference"] for k, v in selected.items()}},
        sources={k: v["source"] for k, v in selected.items()},
    )
