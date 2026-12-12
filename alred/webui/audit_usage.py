"""Bounded audit accounting and forecasts. Payload bytes are not SQLite bytes."""

from datetime import datetime, timezone
import json
import shlex
from .config import WebUIError
from ..runtime_capacity import inspect_capacity

DAY = 86400
TEXT_BYTES = " + ".join(
    f"length(CAST(coalesce({name},'') AS BLOB))"
    for name in ("actor", "action", "outcome", "detail")
)
NEW_BYTES = TEXT_BYTES.replace("coalesce(", "coalesce(NEW.")
OLD_BYTES = TEXT_BYTES.replace("coalesce(", "coalesce(OLD.")
SCHEMA = [
    "CREATE TABLE audit_totals (id INTEGER PRIMARY KEY CHECK(id=1), events INTEGER NOT NULL, payload_bytes INTEGER NOT NULL, measured_since REAL NOT NULL)",
    "INSERT INTO audit_totals VALUES(1,0,0,0)",
    "CREATE TABLE audit_daily (day INTEGER PRIMARY KEY, events INTEGER NOT NULL, payload_bytes INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS audit_at ON audit(at)",
    f"""CREATE TRIGGER audit_usage_insert AFTER INSERT ON audit BEGIN
       UPDATE audit_totals SET events=events+1,payload_bytes=payload_bytes+({NEW_BYTES}) WHERE id=1;
       INSERT INTO audit_daily VALUES(CAST(NEW.at / 86400 AS INTEGER),1,({NEW_BYTES}))
       ON CONFLICT(day) DO UPDATE SET events=events+1,payload_bytes=payload_bytes+excluded.payload_bytes;
       END""",
    f"""CREATE TRIGGER audit_usage_delete AFTER DELETE ON audit BEGIN
       UPDATE audit_totals SET events=events-1,payload_bytes=payload_bytes-({OLD_BYTES}) WHERE id=1;
       END""",
]
WARNING_EVENTS = 1_000_000
WARNING_PAYLOAD_BYTES = 1024**3
EMERGENCY_BUDGET = 16 * 1024**2


def initialize(db, now):
    db.execute(
        f"UPDATE audit_totals SET events=(SELECT count(*) FROM audit),payload_bytes=(SELECT coalesce(sum({TEXT_BYTES}),0) FROM audit),measured_since=? WHERE id=1",
        (now,),
    )


def require_capacity(store, path=None, additional_bytes=1024**2):
    status = inspect_capacity(path or store.state, additional_bytes)
    if status["status"] not in {"ok", "warning"}:
        raise WebUIError(
            "WEBUI_CAPACITY_HOLD",
            "空き容量・inode が保護下限を下回るか、容量を検査できません。新しい変更を保留しました。",
            503,
        )
    return status


def guard_audit(store, db, detail):
    status = inspect_capacity(store.state, 64 * 1024)
    if status["status"] in {"critical", "unknown", "read_only"}:
        raise WebUIError(
            "WEBUI_CAPACITY_CRITICAL",
            "管理領域の空き容量を確保してください。監査を保存できないため処理を停止しました。",
            503,
        )
    if status["status"] == "hold":
        row = db.execute(
            "SELECT value FROM metadata WHERE key='capacity_emergency_used'"
        ).fetchone()
        used = int(row[0]) if row else 0
        required = max(64 * 1024, len(detail.encode("utf-8")) * 4)
        if (
            used + required > EMERGENCY_BUDGET
            or status["available_bytes"] - required
            <= status["policy"]["critical_bytes"]
        ):
            raise WebUIError(
                "WEBUI_CAPACITY_CRITICAL",
                "容量不足時の保守用記録予算を使い切りました。管理領域の空きを確保してください。",
                503,
            )
        db.execute(
            "INSERT INTO metadata VALUES('capacity_emergency_used',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(used + required),),
        )
    else:
        db.execute("DELETE FROM metadata WHERE key='capacity_emergency_used'")


def usage(store, db):
    now = store.clock()
    totals = dict(db.execute("SELECT * FROM audit_totals WHERE id=1").fetchone())
    first = max(int(totals["measured_since"] // DAY) + 1, int(now // DAY) - 7)
    end = int(now // DAY)
    days = max(0, end - first)
    growth = db.execute(
        "SELECT coalesce(sum(events),0),coalesce(sum(payload_bytes),0) FROM audit_daily WHERE day>=? AND day<?",
        (first, end),
    ).fetchone()
    daily_events = growth[0] / days if days else None
    daily_bytes = growth[1] / days if days else None
    from .audit_settings import read

    retention = read(db)["retention_days"]
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free_pages = db.execute("PRAGMA freelist_count").fetchone()[0]
    auxiliary = 0
    for suffix in ("-wal", "-shm", "-journal"):
        path = store.path.with_name(store.path.name + suffix)
        try:
            auxiliary += path.stat().st_size
        except FileNotFoundError:
            pass
    row = db.execute(
        "SELECT value FROM metadata WHERE key='capacity_emergency_used'"
    ).fetchone()
    return {
        "as_of": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "events": totals["events"],
        "payload_bytes": totals["payload_bytes"],
        "database_bytes": store.path.stat().st_size,
        "database_used_bytes": (pages - free_pages) * page_size,
        "database_reusable_bytes": free_pages * page_size,
        "database_auxiliary_bytes": auxiliary,
        "retention_days": retention,
        "cli": "alred webui audit usage --state-dir "
        + shlex.quote(str(store.state.absolute())),
        "complete_days": days,
        "daily_events": daily_events,
        "daily_payload_bytes": daily_bytes,
        "retention_forecast_events": daily_events * retention if days else None,
        "retention_forecast_payload_bytes": daily_bytes * retention if days else None,
        "warning_events": WARNING_EVENTS,
        "warning_payload_bytes": WARNING_PAYLOAD_BYTES,
        "audit_warning": totals["events"] >= WARNING_EVENTS
        or totals["payload_bytes"] >= WARNING_PAYLOAD_BYTES,
        "capacity": inspect_capacity(store.state),
        "emergency_used_bytes": int(row[0]) if row else 0,
        "emergency_budget_bytes": EMERGENCY_BUDGET,
    }


def web_usage(store, token):
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, "audit.usage.read")
        if failure:
            raise failure
        store.audit(db, actor["user_id"], "audit.usage.read", "success")
        return usage(store, db)


def run_cli(args):
    import os
    import sqlite3
    import sys
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from .audit import local_db, reject_startup_options
    from .syslog import enqueue

    try:
        reject_startup_options(args)
        db = local_db(args.state_dir)
        try:
            state = Path(args.state_dir)
            store = SimpleNamespace(
                state=state, path=state / "accounts.sqlite3", clock=time.time
            )
            db.execute("BEGIN IMMEDIATE")
            guard_audit(store, db, "")
            event = db.execute(
                "INSERT INTO audit(at,actor,action,outcome,detail) VALUES(?,?,?,?,?)",
                (
                    time.time(),
                    f"cli:uid:{os.getuid()}" if hasattr(os, "getuid") else "cli:local",
                    "audit.usage.read",
                    "success",
                    "",
                ),
            ).lastrowid
            enqueue(db, event)
            result = usage(store, db)
            db.commit()
        finally:
            db.close()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except WebUIError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print(
            "WEBUI_AUDIT_STORAGE: 管理領域の存在・権限・容量を確認してください。",
            file=sys.stderr,
        )
        return 2
