"""Private Web management DB. No rule text in job payloads or audit details."""

import json
import time

SQL = (
    """CREATE TABLE IF NOT EXISTS check_rule_versions (
       project TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
       actor TEXT NOT NULL, stamp REAL NOT NULL, action TEXT NOT NULL,
       state TEXT NOT NULL, request TEXT NOT NULL, digest TEXT NOT NULL,
       reason TEXT NOT NULL, policy TEXT NOT NULL,
       PRIMARY KEY(project,id,version), UNIQUE(project,actor,request))""",
    """CREATE TABLE IF NOT EXISTS check_rule_results (
       project TEXT NOT NULL, job TEXT NOT NULL, manifest TEXT NOT NULL,
       stamp REAL NOT NULL, result TEXT NOT NULL, PRIMARY KEY(project,job))""",
)


def install(db):
    for statement in SQL:
        db.execute(statement)
    validate(db)
    if (
        db.execute("SELECT 1 FROM check_rule_versions LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM check_rule_results LIMIT 1").fetchone()
    ):
        raise ValueError("Unexpected check rules before migration")


def validate(db):
    for statement in SQL:
        name = statement.split()[5]
        found = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        if (
            not found
            or found[0].split() != statement.replace("IF NOT EXISTS ", "").split()
        ):
            raise ValueError("Invalid check rule schema")


def latest(db, project):
    rows = db.execute(
        """SELECT v.* FROM check_rule_versions v JOIN
        (SELECT id, max(version) AS version FROM check_rule_versions WHERE project=? GROUP BY id)
        USING(id,version) WHERE project=? ORDER BY stamp DESC,id""",
        (project, project),
    )
    return [dict(r) | {"policy": json.loads(r["policy"])} for r in rows]


def suspend(db):
    validate(db)
    now = time.time()
    for (project,) in db.execute(
        "SELECT DISTINCT project FROM check_rule_versions"
    ).fetchall():
        for row in latest(db, project):
            end = row["policy"]["until"]
            if row["state"] == "active" and (end is None or end > now):
                db.execute(
                    """INSERT INTO check_rule_versions
                SELECT project,id,version+1,'restore',?,'restore','suspended',
                lower(hex(randomblob(16))),'','復元後の再確認',policy
                FROM check_rule_versions WHERE project=? AND id=? AND version=?""",
                    (now, project, row["id"], row["version"]),
                )
