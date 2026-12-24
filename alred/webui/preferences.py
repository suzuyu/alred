"""Per-account non-secret display preferences, revisioned in existing metadata."""

import json
from .config import WebUIError

DEFAULT = {"revision": 1, "scheme": "light", "contrast": "system"}


def read(db, user_id):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("preferences:" + user_id,)
    ).fetchone()
    return json.loads(row[0]) if row else dict(DEFAULT)


def access(store, token, value=None):
    with store.read_snapshot() if value is None else store.transaction() as db:
        actor, failure = store._session(db, token, readonly=value is None)
        if failure:
            raise failure
        current = read(db, actor["user_id"])
        if value is None:
            return current
        if current["revision"] != value["revision"]:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "外観設定が更新されています。再取得してください。",
                409,
            )
        from .audit_usage import require_capacity

        require_capacity(store)
        updated = {**value, "revision": current["revision"] + 1}
        db.execute(
            "INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("preferences:" + actor["user_id"], json.dumps(updated)),
        )
        store.audit(db, actor["user_id"], "preferences.update", "success")
        return updated
