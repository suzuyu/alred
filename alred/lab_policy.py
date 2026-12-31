"""Lab purpose and opt-in protection of an adopted generation."""

from datetime import datetime, timezone
import json
import time

from .project import digest, encoded, fail

PURPOSES = ("unspecified", "normal", "incident", "recovered", "design")


def current(db):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_policy'"
    ).fetchone():
        row = db.execute(
            "SELECT * FROM lab_policy ORDER BY revision DESC LIMIT 1"
        ).fetchone()
        if not row or digest(row["document"]) != row["hash"]:
            fail("ラボの固定状態を確認できません。", "PROJECT_INTEGRITY")
        value = json.loads(row["document"])
        records, audits = db.execute(
            "SELECT COUNT(*), (SELECT COUNT(*) FROM audit WHERE action='lab.policy') FROM lab_policy"
        ).fetchone()
        if not row["revision"] == value["revision"] == records == audits:
            fail("ラボの固定履歴が一致しません。", "PROJECT_INTEGRITY")
        return value
    if db.execute("SELECT 1 FROM audit WHERE action='lab.policy'").fetchone():
        fail("ラボの固定履歴を確認できません。", "PROJECT_INTEGRITY")
    return dict(
        revision=0,
        purpose="unspecified",
        pinned=False,
        observed_from=None,
        observed_until=None,
        base=None,
    )


def allow_update(db, revision=None):
    value = current(db)
    if value["pinned"]:
        fail(
            "採用世代が固定されています。ラボ一覧で固定を解除するか、別のラボに複製してください。",
            "PROJECT_CONFLICT",
        )
    if revision is not None and value["revision"] != revision:
        fail(
            "固定状態または用途が変更されました。再計画してください。",
            "PROJECT_CONFLICT",
        )
    return value["revision"]


def policy(
    project,
    *,
    actor,
    base=None,
    revision=None,
    purpose=None,
    pinned=None,
    observed_from=None,
    observed_until=None,
    expected=None,
):
    write = any(
        v is not None
        for v in (base, revision, purpose, pinned, observed_from, observed_until)
    )
    with project.locked(readonly=not write) as db:
        state = project._inspect(db)
        if (
            not state["lab"]
            or state["drift"]
            or (expected and expected != state["project"]["id"])
        ):
            fail("公開済みのラボと台帳を確認してください。", "PROJECT_CONFLICT")
        old = current(db)
        if not write:
            return dict(current=state["current"], **old)
        if revision != old["revision"] or base != state["current"]:
            fail(
                "採用世代または固定状態が変わりました。再確認してください。",
                "PROJECT_CONFLICT",
            )
        if purpose not in PURPOSES or type(pinned) is not bool:
            fail("ラボの用途と固定状態を指定してください。")
        if observed_from is not None or observed_until is not None:
            try:
                start, end = [
                    datetime.fromisoformat(v) for v in (observed_from, observed_until)
                ]
                if not start.tzinfo or not end.tzinfo or start > end:
                    raise ValueError
                observed_from, observed_until = [
                    t.astimezone(timezone.utc).isoformat() for t in (start, end)
                ]
            except (ValueError, TypeError, OverflowError):
                fail(
                    "観測期間の開始・終了をタイムゾーン付き ISO 8601 で指定してください。"
                )
        value = dict(
            revision=revision + 1,
            purpose=purpose,
            pinned=pinned,
            observed_from=observed_from,
            observed_until=observed_until,
            base=base,
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS lab_policy(revision INTEGER PRIMARY KEY,document TEXT NOT NULL,hash TEXT NOT NULL)"
        )
        doc = encoded(value)
        db.execute(
            "INSERT INTO lab_policy VALUES(?,?,?)", (revision + 1, doc, digest(doc))
        )
        db.execute(
            "INSERT INTO audit VALUES(?,?,?,?)",
            (time.time(), actor, "lab.policy", base),
        )
        db.commit()
        return dict(current=base, **value)
