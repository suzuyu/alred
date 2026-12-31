"""Edit Image defaults and the existing sizing rules in one audited transaction."""

from .. import (
    clab_image_catalog as catalog,
    clab_image_defaults as defaults,
    lab_sizing,
)
from ..clab_servers import ServerError
from ..project import encoded, ProjectError
from . import lab_resources
from .config import WebUIError


def snapshot(db, items):
    from ..lab_capability import history

    policy = defaults.policy(db)
    sizing = lab_sizing.read(db)
    rows = defaults.available(db, policy, items)
    shared = defaults.resolve(rows, policy, "*")
    # Only earlier restricted registrations can displace an automatic shared choice.
    projects = {}
    seen = set()
    shared_seen = set()
    for item, kind in rows:
        if (
            not kind
            or kind in shared_seen
            or shared.get(kind, {}).get("source") == "全体"
        ):
            continue
        if "*" in item["allowed_projects"]:
            shared_seen.add(kind)
            continue
        for scope in item["allowed_projects"]:
            if (kind, scope) in seen or scope in policy["defaults"].get(kind, {}):
                continue
            seen.add((kind, scope))
            projects.setdefault(item["id"], []).append(scope)
    choices = {
        item["id"]: [
            kind
            for kind in defaults.KINDS
            if defaults.compatible(item["inspection"], kind)
        ]
        for item, _ in rows
    }
    return dict(
        revision=policy["revision"],
        profile_history=history(db, rows),
        profiles={
            i["id"]: policy["profiles"][i["id"]]
            for i, k in rows
            if k == defaults.NX and i["id"] in policy.get("profiles", {})
        },
        defaults=policy["defaults"],
        kinds={item["id"]: kind for item, kind in rows},
        labels=defaults.KINDS,
        choices=choices,
        shared=shared,
        projects=projects,
        resources_revision=sizing["revision"],
        common=sizing["resources"]["n9kv"],
        allocations=sizing["resources"]["images"],
        event=db.execute(
            "SELECT coalesce(max(id),0) FROM clab_image_events"
        ).fetchone()[0],
    )


def save(store, token, body, ip):
    def operation(db, actor):
        catalog.initialize(db)
        settings = defaults.policy(db)
        sizing = lab_sizing.read(db)
        event = db.execute(
            "SELECT coalesce(max(id),0) FROM clab_image_events"
        ).fetchone()[0]
        if (settings["revision"], sizing["revision"], event) != (
            body.revision,
            body.resources_revision,
            body.event,
        ):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "一覧または設定が変わりました。Image 一覧を更新してください。",
                409,
            )
        items = catalog.listing(db)
        item = next((i for i in items if i["id"] == body.artifact_id), None)
        if not item or item["revision"] != body.artifact_revision:
            raise WebUIError(
                "WEBUI_CONFLICT", "登録済み Image を再取得してください。", 409
            )
        info = item["inspection"]
        kind = body.kind
        allowed = set(body.allowed_projects)
        scopes = set(body.scopes)
        projects = {
            r[0] for r in db.execute("SELECT id FROM scopes WHERE kind='project'")
        }
        if (
            not defaults.compatible(info, kind)
            or not kind
            and scopes
            or info.get("verified") is not True
            or info["archive_sha256"] != item["id"]
            or len(allowed) != len(body.allowed_projects)
            or len(scopes) != len(body.scopes)
            or (allowed != {"*"} and not allowed <= projects)
            or not scopes <= (projects | {"*"} if allowed == {"*"} else allowed)
            or body.allocation
            and kind != defaults.NX
        ):
            raise WebUIError(
                "WEBUI_INPUT_INVALID",
                "用途・利用可能 Project・既定の範囲を確認してください。",
                422,
            )
        rules = settings["defaults"]
        for mapping in rules.values():
            for scope in list(mapping):
                if mapping[scope] == item["id"]:
                    del mapping[scope]
        if scopes:
            rules.setdefault(kind, {}).update(dict.fromkeys(scopes, item["id"]))
        settings["kinds"][item["id"]] = kind
        settings["revision"] += 1
        if body.capability is not None:
            from ..lab_capability import edit

            try:
                if kind != defaults.NX:
                    raise ValueError
                edit(db, settings, item, body.capability)
            except ValueError as exc:
                raise WebUIError(
                    "WEBUI_INPUT_INVALID",
                    "NX-OS 版、根拠、確認日と検証範囲を確認してください。",
                    422,
                ) from exc
        ref = info["reference"]
        try:
            if kind == defaults.NX:
                config = sizing["resources"]
                old = config["images"].get(ref, {})
                values = lab_sizing.allocation(body.allocation)
                if values != old:
                    if values:
                        config["images"][ref] = values
                    else:
                        config["images"].pop(ref, None)
                    lab_resources.write(
                        db, sizing["revision"], encoded(dict(resources=config))
                    )
            if allowed != set(item["allowed_projects"]):
                catalog.register(
                    db,
                    item,
                    projects=body.allowed_projects,
                    actor=actor["user_id"],
                    source_note=item["source_note"],
                    expected_revision=item["revision"],
                )
        except (ProjectError, ServerError) as exc:
            raise WebUIError("WEBUI_INPUT_INVALID", str(exc), 422) from exc
        db.execute(
            "INSERT INTO metadata VALUES ('lab-image-defaults',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (encoded(settings),),
        )
        detail = dict(
            artifact=item["id"],
            kind=kind,
            revision=settings["revision"],
            scopes=sorted(scopes),
            allowed_projects=sorted(allowed),
            allocation=body.allocation,
        )
        return dict(revision=settings["revision"]), detail

    return store._admin_mutation(
        token, body.current_password, body.reason, ip, "clab.images.defaults", operation
    )
