"""Retire only active Containerlab indexes. Immutable inputs and audit stay in place."""

import json
import os
import re
import time

from .project import digest, encoded, fail

PENDING = "lab.archive.pending"
LATEST = "lab.archive.latest"


def _require(ok):
    if not ok:
        fail("ラボの退避記録または台帳を確認できません。", "PROJECT_INTEGRITY")


def latest(db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (LATEST,)).fetchone()
    return row[0] if row else None


def load(db, ident):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("lab.archive.data." + ident,)
    ).fetchone()
    _require(
        row
        and digest(row[0]) == ident
        and db.execute(
            "SELECT 1 FROM audit WHERE action IN ('lab.delete','lab.reset') AND plan_id=?",
            (ident,),
        ).fetchone()
    )
    return json.loads(row[0])


def plans(project, db, state):
    rows = []
    for row in db.execute("SELECT * FROM plans ORDER BY rowid"):
        plan = project._plan(db, row["id"])
        _require(
            plan.get("lab")
            and plan["id"] == row["id"]
            and plan["project_id"] == state["project"]["id"]
        )
        rows.append(list(row))
    return rows


def extra(db):
    return dict(
        db.execute(
            "SELECT key,value FROM metadata WHERE key GLOB 'lab.claims.*' OR key GLOB 'lab.composition.*' ORDER BY key"
        )
    )


def files(project, meta, snapshot):
    _require(
        meta.get("backend") == "containerlab" and meta["id"] == snapshot["project"]
    )
    if not snapshot["current"]:
        return {}
    index = {i: json.loads(doc) for i, doc, h in snapshot["plans"] if digest(doc) == h}
    current = index.get(snapshot["current"])
    _require(
        current
        and current.get("lab")
        and (not current["base"] or current["base"] in index)
    )
    result = project.outputs(current, meta, index.get(current["base"]))
    project.verify_inventory_files(current, result)
    for name in result:
        _require(
            name.split("/")[0] in {"inventory", "fabrics", "labs", "settings"}
            and (
                not name.startswith("labs/")
                or name == f"labs/{current['lab']['lab_id']}/publication.json"
            )
        )
        project.path(name)
    return result


def finish(project, db, marker):
    """Replay the committed projection only. Never unlink or replace drifted files."""
    _require(
        isinstance(marker, str)
        and re.fullmatch(r"[a-f0-9]{64}/(delete|reset|restore)", marker)
    )
    _require(
        db.execute("SELECT value FROM metadata WHERE key=?", (PENDING,)).fetchone()[0]
        == marker
    )
    ident, action = marker.split("/")
    _require(action in ("delete", "reset", "restore"))
    archive = load(db, ident)
    restoring = action == "restore"
    _require(
        db.execute("SELECT current,pending FROM state WHERE id=1").fetchone()[:]
        == (archive["current"] if restoring else None, None)
    )
    _require(
        db.execute(
            "SELECT action,plan_id FROM audit ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[:]
        == ("lab." + action, ident)
    )
    for rel, content in files(project, project.meta(db), archive).items():
        target = project.path(rel)
        if target.exists():
            if not project.matches(target, content):
                fail(
                    "公開ファイルが変更されています。退避時の内容を確認してください。",
                    "PROJECT_CONFLICT",
                )
            if not restoring:
                target.unlink()
        elif restoring:
            project.write(rel, content)
        if not restoring:
            fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    db.execute("DELETE FROM metadata WHERE key=?", (PENDING,))
    db.commit()


def change(db, action, snapshot, actor, policy):
    """Called under Project flock, inside the Web admin transaction with Project attached."""
    doc = encoded(snapshot)
    ident = digest(doc)
    now = time.time()
    if action == "restore":
        db.executemany(
            "INSERT INTO labdb.plans(id,document,hash) VALUES(?,?,?)", snapshot["plans"]
        )
        db.executemany(
            "INSERT INTO labdb.metadata VALUES(?,?)", snapshot["extra"].items()
        )
        db.execute("DELETE FROM labdb.metadata WHERE key=?", (LATEST,))
        current = snapshot["current"]
    else:
        db.execute(
            "INSERT INTO labdb.metadata VALUES(?,?)", ("lab.archive.data." + ident, doc)
        )
        db.execute("INSERT OR REPLACE INTO labdb.metadata VALUES(?,?)", (LATEST, ident))
        db.executemany(
            "DELETE FROM labdb.plans WHERE id=?",
            [(row[0],) for row in snapshot["plans"]],
        )
        db.executemany(
            "DELETE FROM labdb.metadata WHERE key=?", [(k,) for k in snapshot["extra"]]
        )
        current = None
    if snapshot["current"] or action == "reset":
        db.execute("UPDATE labdb.state SET current=? WHERE id=1", (current,))
        if policy["revision"]:
            value = (
                dict(snapshot["policy"])
                if action == "restore"
                else dict(
                    base=None,
                    purpose="unspecified",
                    observed_from=None,
                    observed_until=None,
                    pinned=False,
                )
            )
            value.update(revision=policy["revision"] + 1, base=current)
            text = encoded(value)
            db.execute(
                "INSERT INTO labdb.lab_policy VALUES(?,?,?)",
                (value["revision"], text, digest(text)),
            )
            db.execute(
                "INSERT INTO labdb.audit VALUES(?,?,?,?)",
                (now, actor, "lab.policy", current),
            )
    db.execute(
        "INSERT INTO labdb.audit VALUES(?,?,?,?)", (now, actor, "lab." + action, ident)
    )
    if snapshot["current"]:
        db.execute(
            "INSERT INTO labdb.metadata VALUES(?,?)", (PENDING, ident + "/" + action)
        )
    return ident
