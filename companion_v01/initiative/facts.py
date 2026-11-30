"""Assemble the closed-vocabulary fact snapshot the scheduler evaluates.

Facts come from three host owners: the care runtime (vitals and affection),
the message store (recency and unanswered opens) and the wall clock. A fact
that cannot be read is left out on purpose: missing facts never match, which
keeps an unreadable signal quiet instead of firing on a guess.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def describe_elapsed(seconds: int) -> str:
    """Render an elapsed span as a short Chinese phrase."""
    total = max(0, int(seconds))
    if total < 60:
        return "不到一分钟"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rest_minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {rest_minutes} 分" if rest_minutes else f"{hours} 小时"
    days, rest_hours = divmod(hours, 24)
    return f"{days} 天 {rest_hours} 小时" if rest_hours else f"{days} 天"


def build_facts(
    *,
    now_ts: int,
    care: dict[str, Any] | None = None,
    message_times: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the numeric/boolean facts this tick can honestly observe."""
    moment = datetime.fromtimestamp(int(now_ts))
    facts: dict[str, Any] = {
        "hour_of_day": int(moment.hour),
        "weekday": int(moment.isoweekday()),
    }
    snapshot = care if isinstance(care, dict) else {}
    if snapshot.get("enabled") is not False:
        for name in ("hunger", "energy", "affection"):
            value = _as_int(snapshot.get(name))
            if value is not None:
                facts[name] = max(0, min(100, value))

    times = message_times if isinstance(message_times, dict) else {}
    last_user_at = _as_int(times.get("last_user_at")) or 0
    last_own_at = _as_int(times.get("last_own_at")) or 0
    if last_user_at > 0:
        facts["minutes_since_user_message"] = max(0, (int(now_ts) - last_user_at) // 60)
    if last_own_at > 0:
        facts["minutes_since_own_message"] = max(0, (int(now_ts) - last_own_at) // 60)
    unanswered = _as_int(times.get("unanswered_own_messages"))
    if unanswered is not None:
        facts["unanswered_own_messages"] = max(0, unanswered)
    return facts
