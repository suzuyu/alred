"""Shared offline estimates. Management changes use the existing audited transaction."""


import json
from ..lab_sizing import PRESETS, resources, read
from ..project import ProjectError, encoded, load_text, yml
from .config import WebUIError


def reply(value):
    return dict(
        value, presets=PRESETS, document=yml(dict(resources=value["resources"]))
    )


def parse(document):
    try:
        data = load_text(document, max_bytes=131072)
        if data.keys() != {"resources"}:
            raise WebUIError(
                "WEBUI_INPUT_INVALID", "resources だけを指定してください。", 422
            )
        config = resources(data["resources"])
        canonical = yml(dict(resources=config))
        if len(canonical.encode()) > 131072:
            raise WebUIError(
                "WEBUI_INPUT_INVALID", "設定は 128 KiB 以下にしてください。", 422
            )
        load_text(canonical)
        return config
    except ProjectError as exc:
        raise WebUIError(exc.code, str(exc), 422) from exc


def view(store, token, document=None):
    with store.transaction() as db:
        _, failure = store._administrator(db, token, "lab.resources.read")
        if failure:
            raise failure
        value = read(db)
    if document is not None:
        value["resources"] = parse(document)
    return reply(value)


def write(db, revision, document):
    if read(db)["revision"] != revision:
        raise WebUIError(
            "WEBUI_CONFLICT", "仮想ラボ設定を再取得してください。", 409
        )
    value = dict(revision=revision + 1, resources=parse(document))
    db.execute(
        "INSERT INTO metadata VALUES ('lab-resources',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (encoded(value),),
    )
    return value


def save(store, token, body, ip):
    def operation(db, actor):
        value = write(db, body.revision, body.document)
        return reply(value), dict(revision=value["revision"])

    return store._admin_mutation(
        token, body.current_password, body.reason, ip, "lab.resources.update", operation
    )


def config_catalog(db):
    from ..lab_composition_templates import catalog

    row = db.execute(
        "SELECT value FROM metadata WHERE key='lab-config-templates'"
    ).fetchone()
    value = json.loads(row[0]) if row else dict(revision=0, templates=[])
    catalog(value["templates"])
    return value


def save_catalog(store, token, body, ip):
    from ..lab_composition_templates import catalog

    def operation(db, actor):
        before = config_catalog(db)
        if before["revision"] != body.revision:
            raise WebUIError(
                "WEBUI_CONFLICT", "機器 Config テンプレートを再取得してください。", 409
            )
        try:
            data = load_text(body.document, max_bytes=131072)
            if set(data) != {"templates"}:
                raise WebUIError(
                    "WEBUI_INPUT_INVALID", "templates を指定してください。", 422
                )
            catalog(data["templates"], previous=before["templates"])
        except ProjectError as exc:
            raise WebUIError(exc.code, str(exc), 422) from exc
        value = dict(revision=body.revision + 1, templates=data["templates"])
        db.execute(
            "INSERT INTO metadata VALUES ('lab-config-templates',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (encoded(value),),
        )
        return value, dict(revision=value["revision"])

    return store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "lab.config.templates.update",
        operation,
    )
