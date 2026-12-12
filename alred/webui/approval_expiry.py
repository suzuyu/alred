"""Server-owned deadline selection, included in each confirmation digest."""
from datetime import datetime, timezone
from ..approval_deadline import deadline
from .config import WebUIError


def selection(service, db, actor, payload, hours, expires):
    from .work_policy import effective
    scopes, _ = service.jobs.iam._graph(db, actor["user_id"])
    policy = effective(db, scopes, payload["scope_id"])["approval_lifetime"]
    try:
        end = deadline(datetime.fromtimestamp(service.store.clock(), timezone.utc),
                       hours=hours, expires_at=expires,
                       default_hours=policy["default_days"] * 24,
                       max_hours=policy["max_days"] * 24)
    except ValueError as exc:
        raise WebUIError("APPROVAL_INVALID", str(exc), 422) from exc
    return dict(approval_now=datetime.fromtimestamp(service.store.clock(), timezone.utc).isoformat(), approval_expires_at=expires, proposed_expiry=end.isoformat(), approval_lifetime=policy)


def fields(hours, expires, name="approval_hours"):
    return {name: hours, **({"approval_expires_at": expires} if expires else {})}


def validate_existing(service, db, actor, payload, record, *, started=False):
    """Policy tightening blocks a new mutation, without rewriting old evidence."""
    if started:
        return
    from .work_policy import effective
    scopes, _ = service.jobs.iam._graph(db, actor['user_id'])
    limit = effective(db, scopes, payload['scope_id'])['approval_lifetime']['max_days']
    start, end = datetime.fromisoformat(record['approved_at']), datetime.fromisoformat(record['expires_at'])
    if (end - start).total_seconds() > limit * 86400:
        raise WebUIError('APPROVAL_INVALID', '承認期間が現在の最大期間を超えています。新しい期限で再承認してください。', 409)
