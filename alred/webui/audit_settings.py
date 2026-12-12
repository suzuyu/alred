"""Administrator retention preview/save and bounded maintenance."""

import hashlib
import hmac
import json
from .config import WebUIError
from .store import DAY, iso

DEFAULT = {"revision": 1, "retention_days": 365}
KEY = "audit_policy"


def read(db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else dict(DEFAULT)


def pending(db, cutoff):
    return [
        dict(row)
        for row in db.execute(
            "SELECT d.id,count(*) AS count FROM syslog_outbox q JOIN syslog_destinations d ON d.id=q.destination JOIN audit a ON a.id=q.event_id WHERE a.at<? GROUP BY d.id ORDER BY d.id",
            (cutoff,),
        )
    ]


def stats(store, db, policy):
    count = db.execute(
        "SELECT count(*) FROM audit WHERE at<?",
        (store.clock() - policy["retention_days"] * DAY,),
    ).fetchone()[0]
    row = db.execute(
        "SELECT value FROM metadata WHERE key='audit_maintenance'"
    ).fetchone()
    maintenance = json.loads(row[0]) if row else None
    return {
        **policy,
        "expired_count": count,
        "maintenance": maintenance,
        "batch_limit": 1000,
    }


def view(store, token):
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, "audit.settings.read")
        if failure:
            raise failure
        result = stats(store, db, read(db))
        store.audit(db, actor["user_id"], "audit.settings.read", "success")
        return result


def preview(store, token, days):
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, "audit.settings.preview")
        if failure:
            raise failure
        now = store.clock()
        value = {
            "user_id": actor["user_id"],
            "session_id": actor["id"],
            "revision": read(db)["revision"],
            "retention_days": days,
            "at": now,
            "cutoff": now - days * DAY,
        }
        value["count"] = db.execute(
            "SELECT count(*) FROM audit WHERE at<?", (value["cutoff"],)
        ).fetchone()[0]
        value["pending"] = pending(db, value["cutoff"])
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
        key = db.execute("SELECT value FROM metadata WHERE key='csrf_key'").fetchone()[
            0
        ]
        signature = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
        store.audit(db, actor["user_id"], "audit.settings.preview", "success")
        return {
            "confirmation": raw,
            "signature": signature,
            "count": value["count"],
            "pending": [
                {
                    "name": json.loads(
                        db.execute(
                            "SELECT config FROM syslog_destinations WHERE id=?",
                            (r["id"],),
                        ).fetchone()[0]
                    )["name"],
                    "count": r["count"],
                }
                for r in value["pending"]
            ],
            "cutoff": iso(value["cutoff"]),
            "revision": value["revision"],
            "retention_days": days,
        }


def save(store, token, revision, confirmation, signature, current, reason, ip):
    def operation(db, actor):
        key = db.execute("SELECT value FROM metadata WHERE key='csrf_key'").fetchone()[
            0
        ]
        expected = hmac.new(
            key.encode(), confirmation.encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise WebUIError(
                "WEBUI_CONFLICT", "保持期間の変更内容を再確認してください。", 409
            )
        value = json.loads(confirmation)
        old = read(db)
        if (
            value["user_id"] != actor["user_id"]
            or value["session_id"] != actor["id"]
            or value["revision"] != revision
            or old["revision"] != revision
            or not 0 <= store.clock() - value["at"] <= 600
        ):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "保持期間の確認が失効しています。再確認してください。",
                409,
            )
        count = db.execute(
            "SELECT count(*) FROM audit WHERE at<?", (value["cutoff"],)
        ).fetchone()[0]
        if count != value["count"] or pending(db, value["cutoff"]) != value["pending"]:
            raise WebUIError(
                "WEBUI_CONFLICT", "整理対象が変わりました。再確認してください。", 409
            )
        updated = {"revision": revision + 1, "retention_days": value["retention_days"]}
        db.execute(
            "INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (KEY, json.dumps(updated)),
        )
        return updated, {
            "before": old,
            "after": updated,
            "confirmed_count": count,
            "cutoff": value["cutoff"],
        }

    return store._admin_mutation(
        token, current, reason, ip, "audit.settings.update", operation
    )


def maintain(store, db):
    from .audit_usage import require_capacity

    # Deletion can require a rollback journal: keep protection for maintenance too.
    require_capacity(store, additional_bytes=store.path.stat().st_size)
    db.execute("DELETE FROM audit_daily WHERE day<?", (int(store.clock() // DAY) - 90,))
    policy = read(db)
    cutoff = store.clock() - policy["retention_days"] * DAY
    from .syslog import expire

    expire(db, cutoff)
    deleted = db.execute(
        "DELETE FROM audit WHERE id IN (SELECT id FROM audit WHERE at<? ORDER BY at,id LIMIT 1000)",
        (cutoff,),
    ).rowcount
    detail = {"at": iso(store.clock()), "deleted": deleted, "cutoff": iso(cutoff)}
    db.execute(
        "INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ("audit_maintenance", json.dumps(detail)),
    )

    return deleted == 1000
