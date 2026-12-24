"""Versioned inspection exceptions. The server always reconstructs the reviewed inputs."""

from datetime import UTC, datetime
from hashlib import sha256
import hmac
import json
import secrets
import time
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Request
from pydantic import Field, ValidationError

from ..health.profile import BUILTIN_PROFILES

from ..project import ProjectError
from ..report_export import safe_cell
from .check_exceptions import VERSION, preview, sign
from .config import WebUIError
from .exception_conditions import Model, Preview, Ref, invalid, stale, validate_reason
from .exception_store import latest
from . import exception_targets
from .iam import roles_for
from .reference_access import authorized
from .role_policy import permits


class Target(Model):
    ident: Ref
    artifact: Ref
    preview: Preview


class Change(Model):
    action: Literal["create", "edit", "enable", "disable", "end"]
    request_id: str = Field(pattern="^[0-9a-f]{32}$")
    id: str = Field(default="", pattern="^([0-9a-f]{32})?$")
    version: int = Field(default=0, ge=0)
    targets: list[Target] = Field(default_factory=list, max_length=1000)
    reason: str = Field(min_length=1, max_length=150)


class Commit(Model):
    change: Change
    seal: str = Field(pattern="^[0-9a-f]{64}$")
    confirmed: bool
    current_password: str = Field(min_length=1, max_length=128)


class UnknownPolicy(Model):
    revision: int = Field(ge=0)
    include: bool
    overrides: dict[Ref, bool] = Field(max_length=256)

    def applies(self, profile):
        return self.overrides.get(profile, self.include)


class UnknownUpdate(UnknownPolicy):
    confirmed: bool
    current_password: str = Field(min_length=1, max_length=128)


def unknown_policy(db, project):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("check_unknown:" + project,)
    ).fetchone()
    if row is None:
        return UnknownPolicy(revision=0, include=False, overrides={})
    try:
        policy = UnknownPolicy.model_validate_json(row[0])
    except ValidationError:
        conflict("UNKNOWN の判定設定を読み取れません。管理データを確認してください。")
    if not policy.overrides.keys() <= BUILTIN_PROFILES.keys():
        conflict("UNKNOWN の判定設定に未対応の Profile が含まれています。")
    return policy


def set_unknown_policy(inv, token, project, body, ip):
    if not body.confirmed:
        invalid("運用判定への影響を確認してください。")

    def update(db, actor):
        require_owner(inv.iam, db, actor["user_id"], project)
        old = unknown_policy(db, project)
        if body.revision != old.revision:
            conflict("判定設定が変更されています。再読み込みして確認してください。")
        if not body.overrides.keys() <= BUILTIN_PROFILES.keys():
            invalid("対象の Profile を確認してください。")
        new = UnknownPolicy(
            revision=old.revision + 1, include=body.include, overrides=body.overrides
        )
        db.execute(
            "INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("check_unknown:" + project, new.model_dump_json()),
        )
        return new.model_dump(), dict(
            project=project, previous=old.model_dump(), policy=new.model_dump()
        )

    return inv.store._admin_mutation(
        token,
        body.current_password,
        "check-unknown-policy",
        ip,
        "inventory.exception.unknown_policy",
        update,
        authorize=inv.iam._authorize(project),
    )


class Verdicts(Model):
    scope_id: Ref
    jobs: list[Ref] = Field(min_length=1, max_length=200)


class Assessment(Model):
    ident: Ref
    artifact: Ref
    scope_id: Ref
    generation: Ref
    current: bool = False
    summary_only: bool = False


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def conflict(message="版・対象・確認内容が変わりました。再確認してください。"):
    raise WebUIError("WEBUI_CONFLICT", message, 409)


def allowed(iam, db, user, project):
    scopes, grants = iam._graph(db, user)
    if project not in scopes or scopes[project]["kind"] != "project":
        return False
    roles = roles_for(scopes, grants, project)
    return "owner" in roles and all(
        permits(db, project, roles, p)
        for p in ("inventory_write", "secret_read", "iam_manage")
    )


def require_owner(iam, db, user, project):
    if not allowed(iam, db, user, project):
        raise WebUIError(
            "WEBUI_IAM_FORBIDDEN",
            "Project オーナー、台帳変更・原本閲覧・IAM 管理の権限が必要です。",
            403,
        )


def state(row, now):
    p = row["policy"]
    if row["state"] == "ended":
        return "ended"
    if row["state"] != "active":
        return row["state"]
    if p["until"] is not None and now >= p["until"]:
        return "expired"
    return "scheduled" if now < p["start"] else "active"


def owner(inventory, db, token, project):
    user = inventory.jobs.access(db, token)["user_id"]
    require_owner(inventory.iam, db, user, project)
    return user


def listing(inventory, token, project):
    from .exception_application import permitted

    with inventory.store.transaction() as db:
        owner(inventory, db, token, project)
        now = time.time()
        stats = {}
        for r in db.execute(
            "SELECT result,stamp FROM check_rule_results WHERE project=?", (project,)
        ):
            for group in json.loads(r["result"]).values():
                for k, count in group.get("uses", {}).items():
                    total, last = stats.get(k, (0, 0))
                    stats[k] = (total + count, max(last, r["stamp"]))
        items = []
        for r in latest(db, project):
            p = r["policy"]
            review = p["period"]["review"]
            due = (
                review
                and review
                <= datetime.fromtimestamp(now, ZoneInfo(p["period"]["zone"]))
                .date()
                .isoformat()
            )
            n, last = stats.get(f"{r['id']}:{r['version']}", (0, None))
            history = [
                dict(h)
                | {"matches": stats.get(f"{r['id']}:{h['version']}", (0, None))[0]}
                for h in db.execute(
                    """SELECT v.version,v.action,v.stamp,v.reason,u.username
                FROM check_rule_versions v LEFT JOIN users u ON v.actor=u.id
                WHERE v.project=? AND v.id=? ORDER BY v.version DESC""",
                    (project, r["id"]),
                )
            ]
            items.append(
                dict(
                    id=r["id"],
                    version=r["version"],
                    history=history,
                    status=state(r, now),
                    policy=public(p),
                    matches=n,
                    last=last,
                    review_due=bool(due),
                    eligible=permitted(inventory.jobs, db, r),
                )
            )
        return {
            "items": items,
            "profiles": sorted(BUILTIN_PROFILES),
            "unknown_policy": unknown_policy(db, project).model_dump(),
        }


def local_start(policy):
    return (
        datetime.fromtimestamp(policy["start"], ZoneInfo(policy["period"]["zone"]))
        .replace(tzinfo=None)
        .isoformat(timespec="seconds")
    )


def public(policy):
    return {
        **policy,
        "local_start": local_start(policy),
        "targets": [
            {k: v for k, v in t.items() if k not in {"known", "profile_hash"}}
            for t in policy["targets"]
        ],
    }


def overlap(rows, policy, ident):
    overlaps = []
    for row in rows:
        p = row["policy"]
        if (
            row["id"] == ident
            or row["state"] != "active"
            or (
                (p["until"] is not None and p["until"] <= policy["start"])
                or (policy["until"] is not None and policy["until"] <= p["start"])
            )
        ):
            continue
        a, b = p["condition"], policy["condition"]
        if any(a[k] != b[k] for k in ("profile", "check_id")) or (
            a["result"] != b["result"] and "both" not in (a["result"], b["result"])
        ):
            continue
        if any(
            x["fabric"] == y["fabric"] and set(x["devices"]).intersection(y["devices"])
            for x in p["targets"]
            for y in policy["targets"]
        ):
            if a == b:
                conflict(
                    "同じ条件で対象機器と期間が重複しています。該当ルールを編集してください。"
                )
            overlaps.append(row["id"])
    return overlaps


def event_key(f, e):
    return digest([f.device, f.profile, f.check, f.whole_row, e.identity[:-1]])


def matches(c, match, e):
    return c.result in ("both", e.severity) and match(e.detail) is not None


def reuse_policy(inventory, token, project, change, previous):
    """Only descriptive edits and a narrower end can preserve previous matches."""
    if previous["format"] != VERSION or len(change.targets) != len(previous["targets"]):
        return None
    first = change.targets[0].preview.draft
    if not first:
        return None
    period = first.period
    if period.zone != previous["period"]["zone"]:
        return None
    bounds = period.boundaries(datetime.fromtimestamp(previous["start"], UTC))
    until = bounds.end.timestamp() if bounds.end else None
    if bounds.start.timestamp() != previous["start"] or (
        previous["until"] is not None and (until is None or until > previous["until"])
    ):
        return None
    for group, target in zip(change.targets, previous["targets"], strict=True):
        req = group.preview
        d = req.draft
        if (
            not d
            or d.baseline
            or req.events
            or req.row_ref
            or req.row_refs
            or d.condition.model_dump() != previous["condition"]
            or d.on_change != previous["on_change"]
            or group.ident != target["source"]
            or group.artifact != target["artifact"]
            or req.generation != target["generation"]
            or set(d.devices) != set(target["devices"])
            or d.period != period
            or d.ticket != first.ticket
        ):
            return None
    expiry = None
    for group, target in zip(change.targets, previous["targets"], strict=True):
        generation, deadline = preview(
            inventory,
            token,
            project,
            group.ident,
            group.artifact,
            group.preview,
            verify_target=target,
        )
        if generation != previous["generation"]:
            return None
        expiry = min(expiry or deadline, deadline)
    return dict(
        previous, period=period.model_dump(), ticket=first.ticket, until=until
    ), expiry


def policy_for(inventory, token, project, change, previous=None, reuse=False):
    policy = None
    expiry = None
    fabrics = set()
    for group in change.targets:
        req = group.preview
        d = req.draft
        if (
            not d
            or not req.source
            or d.reason != change.reason
            or req.cursor
            or req.query
            or req.focus != "all"
        ):
            invalid("対象の試算をやり直してください。")
        d.validate_text()
        if previous and d.period.start is None:
            # A missing start on an existing rule must never restart its clock.
            d.period.start = local_start(previous)
    if reuse and change.targets:
        kept = reuse_policy(inventory, token, project, change, previous)
        if kept:
            return *kept, False

    for group in change.targets:
        req = group.preview
        d = req.draft
        c = d.condition
        # Re-run the same draft validation as the interactive preview.
        capture = {}
        result = preview(
            inventory, token, project, group.ident, group.artifact, req, capture=capture
        )
        if not result.fabric or result.fabric in fabrics:
            invalid("Fabric ごとに保存結果を 1 件指定してください。")
        if result.incomparable or (result.changed and d.on_change == "hold"):
            invalid("比較で保留された事象があります。対象と条件を見直してください。")
        fabrics.add(result.fabric)
        if c.profile not in capture["document"]["profiles"]:
            invalid("対象の Profile を実施した保存結果を指定してください。")
        fields = dict(
            condition=c.model_dump(),
            period=d.period.model_dump(),
            on_change=d.on_change,
            ticket=d.ticket,
            generation=result.inventory,
            format=VERSION,
        )
        if policy is None:
            policy = dict(
                **fields,
                start=result.period.start.timestamp(),
                until=result.period.end.timestamp() if result.period.end else None,
                targets=[],
            )
        elif any(policy[k] != v for k, v in fields.items()):
            invalid("全 Fabric に同じ条件・台帳世代を指定してください。")
        selected = set(d.devices)
        targets = {dev.id: dev.host for dev in result.devices if dev.id in selected}
        known = {}
        match = c.matcher()
        for f in capture["findings"]:
            if (
                f.held
                or f.device not in selected
                or (f.profile, f.check) != (c.profile, c.check_id)
            ):
                continue
            for e in f.events:
                if matches(c, match, e):
                    key = event_key(f, e)
                    known[key] = (
                        None
                        if f.ambiguous or key in known
                        else digest([e.severity, e.detail])
                    )
        policy["targets"].append(
            dict(
                fabric=result.fabric,
                devices=targets,
                known=known,
                profile_hash=capture["profile"].get(c.profile),
                source=group.ident,
                created=capture["created"],
                artifact=group.artifact,
                generation=result.generation,
                risk=result.risk,
                warnings=result.warnings,
                candidates=result.candidates,
                remaining=result.remaining_checks,
                held=result.held_checks,
                unmatched=[
                    dev.id
                    for dev in result.devices
                    if dev.id in selected and not dev.candidates
                ],
            )
        )
        expiry = min(expiry or result.expires, result.expires)
    if not policy:
        invalid("元の試算を指定してください。")
    if len(json.dumps(policy).encode()) > 4 * 1024**2:
        invalid("対象を分割してください。")
    return policy, expiry, True


def revision(rows, c):
    old = next((r for r in rows if r["id"] == c.id), None)
    if c.action == "create":
        if c.id or c.version:
            conflict()
    elif not old or c.version != old["version"] or old["state"] == "ended":
        conflict()
    elif c.action == "enable" and old["state"] not in ("disabled", "suspended"):
        conflict()
    elif c.action in ("disable", "edit") and old["state"] != "active":
        conflict()
    return old


def prepare(inv, token, project, c):
    with inv.store.transaction() as db:
        user = owner(inv, db, token, project)
        rows = latest(db, project)
        old = revision(rows, c)
        from .exception_application import permitted

        reuse = c.action == "edit" and permitted(inv.jobs, db, old)
    recalculated = False
    validate_reason(c.reason)
    if safe_cell(c.reason) != c.reason:
        invalid("秘密情報を含まない理由を入力してください。")
    with authorized(inv.jobs, token) as auth:
        if c.action in ("disable", "end"):
            if c.targets:
                invalid("停止時には対象を変更できません。")
            policy, expiry, overlaps = old["policy"], None, []
        else:
            policy, expiry, recalculated = policy_for(
                inv,
                token,
                project,
                c.model_copy(deep=True),
                old["policy"] if old else None,
                reuse,
            )
            if policy["until"] is not None and policy["until"] <= time.time():
                invalid("終了日時を過ぎています。期間を見直してください。")
            overlaps = overlap(rows, policy, c.id)
    fingerprint = digest([(r["id"], r["version"]) for r in rows])
    seal = sign(
        "rule",
        project,
        user,
        token,
        c.model_dump(),
        policy,
        auth.fixed,
        fingerprint,
        recalculated,
    )
    return (
        dict(
            seal=seal,
            policy=public(policy),
            overlaps=overlaps,
            expires=expiry,
            recalculated=recalculated,
        ),
        policy,
        auth,
        fingerprint,
    )


def receipt(db, project, user, request):
    return db.execute(
        "SELECT id,version,state,digest FROM check_rule_versions WHERE project=? AND actor=? AND request=?",
        (project, user, request),
    ).fetchone()


def lookup(inv, token, project, request):
    with inv.store.transaction() as db:
        r = receipt(db, project, owner(inv, db, token, project), request)
        return {
            "found": bool(r),
            **({k: r[k] for k in ("id", "version", "state")} if r else {}),
        }


def commit(inv, token, project, body, ip):
    c = body.change
    if not body.confirmed:
        invalid("影響範囲を確認してください。")
    key = digest(c.model_dump())
    with inv.store.transaction() as db:
        user = owner(inv, db, token, project)
        existing = receipt(db, project, user, c.request_id)
    if not existing:
        review, policy, auth, expected = prepare(inv, token, project, c)
        if not hmac.compare_digest(body.seal, review["seal"]):
            stale()

    def update(db, actor):
        require_owner(inv.iam, db, actor["user_id"], project)
        if actor["user_id"] != user:
            stale()
        r = receipt(db, project, user, c.request_id)
        if r:
            if key != r["digest"]:
                conflict("同じ要求 ID が別の変更に使われています。")
            reply = {k: r[k] for k in ("id", "version", "state")}
            return reply, dict(
                **reply, request=c.request_id, project=project, replay=True
            )
        if existing:
            stale()
        auth.check(db)
        auth.verify_projects()
        rows = latest(db, project)
        revision(rows, c)
        if expected != digest([(r["id"], r["version"]) for r in rows]):
            conflict()
        now = time.time()
        if review["expires"] and (
            review["expires"] <= now
            or (policy["until"] is not None and policy["until"] <= now)
        ):
            stale()
        ident = c.id or secrets.token_hex(16)
        status = {"disable": "disabled", "end": "ended"}.get(c.action, "active")
        reply = dict(id=ident, version=c.version + 1, state=status)
        db.execute(
            "INSERT INTO check_rule_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                project,
                ident,
                c.version + 1,
                user,
                now,
                c.action,
                status,
                c.request_id,
                key,
                c.reason.strip(),
                json.dumps(policy, ensure_ascii=False),
            ),
        )
        return reply, dict(
            **reply,
            project=project,
            request=c.request_id,
            targets=sum(len(t["devices"]) for t in policy["targets"]),
        )

    try:
        return inv.store._admin_mutation(
            token,
            body.current_password,
            "check-rule:" + c.request_id,
            ip,
            "inventory.exception." + c.action,
            update,
            authorize=inv.iam._authorize(project),
        )
    except ProjectError:
        stale()


def routes(app, inv, token, session, peer, management_reply):
    root = "/api/v1/projects/{project_id}/check-exceptions"

    @app.post(root + "/targets")
    def check_rule_targets(
        project_id: str, body: exception_targets.Catalog, request: Request
    ):
        session(request)
        return exception_targets.catalog(inv, token(request), project_id, body)

    @app.post(root + "/source")
    def check_rule_source(
        project_id: str, body: exception_targets.Source, request: Request
    ):
        session(request)
        return exception_targets.source(inv, token(request), project_id, body)

    @app.get(root + "/rules")
    def check_rule_list(project_id: str, request: Request):
        session(request)
        return listing(inv, token(request), project_id)

    @app.post(root + "/unknown-policy")
    def check_unknown_policy(project_id: str, body: UnknownUpdate, request: Request):
        session(request)
        return management_reply(
            set_unknown_policy(inv, token(request), project_id, body, peer(request))
        )

    @app.get(root + "/requests/{request_id}")
    def check_rule_request(project_id: str, request_id: str, request: Request):
        session(request)
        return lookup(inv, token(request), project_id, request_id)

    @app.post(root + "/review")
    def check_rule_review(project_id: str, body: Change, request: Request):
        session(request)
        return prepare(inv, token(request), project_id, body)[0]

    @app.post(root + "/commit")
    def check_rule_commit(project_id: str, body: Commit, request: Request):
        session(request)
        return management_reply(
            commit(inv, token(request), project_id, body, peer(request))
        )

    @app.post(root + "/verdicts")
    def check_rule_verdicts(project_id: str, body: Verdicts, request: Request):
        from .exception_application import verdicts

        session(request)
        return verdicts(inv, token(request), project_id, body)

    @app.post(root + "/assessment")
    def check_rule_assessment(project_id: str, body: Assessment, request: Request):
        from .exception_application import assessment

        session(request)
        return assessment(inv, token(request), project_id, body)
