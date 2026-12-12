"""Shared approval lifetime; standalone CLI never needs a Web database."""
from datetime import datetime, timedelta

DEFAULT_HOURS = 7 * 24
MAX_HOURS = 30 * 24


def parse(value):
    if value is None:
        return None
    result = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if result.tzinfo is None:
        raise ValueError("承認期限には UTC offset を指定してください。")
    return result


def deadline(now, *, hours=None, expires_at=None, default_hours=DEFAULT_HOURS, max_hours=MAX_HOURS):
    if now.tzinfo is None:
        raise ValueError("approval clock must be timezone-aware")
    if hours is not None and expires_at is not None:
        raise ValueError("承認時間と承認期限は同時指定できません。")
    if expires_at is not None:
        end = parse(expires_at)
    else:
        hours = default_hours if hours is None else hours
        if type(hours) is not int or not 1 <= hours <= max_hours:
            raise ValueError(f"承認の有効時間は 1～{max_hours} 時間です。")
        end = now + timedelta(hours=hours)
    if not now < end <= now + timedelta(hours=max_hours):
        raise ValueError(f"承認期限は現在より後、{max_hours // 24} 日以内にしてください。")
    return end
