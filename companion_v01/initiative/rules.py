"""Trigger vocabulary and rule normalization for the initiative scheduler.

The trigger vocabulary is closed on purpose: every fact is a named host signal
with a known numeric domain, and every operator is comparable. Arbitrary
expressions are rejected here, not silently degraded later.
"""

from __future__ import annotations

import uuid
from typing import Any

TRIGGER_KINDS = ("timer", "clock", "condition", "date", "any", "all")
PERSISTENCE = ("once", "persistent")
OPERATORS = ("below", "above", "equals", "between")

# fact -> (kind, minimum, maximum)
INT_FACTS: dict[str, tuple[int, int]] = {
    "hunger": (0, 100),
    "energy": (0, 100),
    "affection": (0, 100),
    "minutes_since_user_message": (0, 60 * 24 * 365),
    "minutes_since_own_message": (0, 60 * 24 * 365),
    "unanswered_own_messages": (0, 1000),
    "hour_of_day": (0, 23),
    "weekday": (1, 7),
}
# Accepted by validation, but the QQ scheduler has no desktop work-task source
# yet, so a rule written on it stays armed and never fires. Kept in the shared
# vocabulary so the trigger grammar does not fork.
BOOL_FACTS = ("work_task_active",)
FACT_NAMES = (*INT_FACTS, *BOOL_FACTS)

MAX_NESTED_TRIGGERS = 8
MAX_NESTING_DEPTH = 3
MAX_REASON_CHARS = 400
MAX_INTENT_CHARS = 400
MINUTE_CEILING = 60 * 24 * 30

# A rule belongs to the client it was written from. Each channel's wake enters
# its original queue; desktop rules must never borrow QQ delivery authority.
CHANNEL_QQ_PRIVATE = "qq_private"
CHANNEL_DESKTOP = "desktop_pet"
CHANNELS = (CHANNEL_QQ_PRIVATE, CHANNEL_DESKTOP)


def channel_for_client(client_mode: Any, *, session_id: Any = "") -> str:
    """Map one trusted client mode to the channel that owns its rules."""
    mode = str(client_mode or "").strip().lower()
    session = str(session_id or "").strip()
    if mode.startswith("qq"):
        return "" if session.startswith("qq_group_shared_") else CHANNEL_QQ_PRIVATE
    if mode.startswith("desktop"):
        return CHANNEL_DESKTOP
    return ""


class InitiativeRuleError(ValueError):
    """A rejected rule payload; the message is a stable machine code."""


def new_rule_id() -> str:
    return f"init::{uuid.uuid4().hex}"


def _fail(code: str) -> InitiativeRuleError:
    return InitiativeRuleError(code)


def _bounded_int(value: Any, *, low: int, high: int, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _fail(code)
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        raise _fail(code) from None
    if number < low or number > high:
        raise _fail(code)
    return number


def _text(value: Any, *, limit: int, code: str, required: bool = True) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise _fail(code)
    if required and not text:
        raise _fail(code)
    if len(text) > limit:
        raise _fail(code)
    return text


def normalize_clock_text(value: Any) -> str:
    text = _text(value, limit=5, code="initiative_clock_invalid")
    parts = text.split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise _fail("initiative_clock_invalid")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise _fail("initiative_clock_invalid")
    return f"{hour:02d}:{minute:02d}"


def normalize_trigger(raw: Any, *, depth: int = 0) -> dict[str, Any]:
    """Return a canonical trigger dict, or raise InitiativeRuleError."""
    if depth > MAX_NESTING_DEPTH:
        raise _fail("initiative_trigger_too_deep")
    if not isinstance(raw, dict):
        raise _fail("initiative_trigger_invalid")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in TRIGGER_KINDS:
        raise _fail("initiative_trigger_kind_invalid")

    if kind == "timer":
        minutes = _bounded_int(
            raw.get("after_minutes"), low=1, high=MINUTE_CEILING, code="initiative_timer_invalid"
        )
        return {"kind": "timer", "after_minutes": minutes}

    if kind == "clock":
        repeat = str(raw.get("repeat") or "daily").strip().lower()
        if repeat not in ("daily", "once"):
            raise _fail("initiative_clock_repeat_invalid")
        return {"kind": "clock", "at": normalize_clock_text(raw.get("at")), "repeat": repeat}

    if kind == "condition":
        fact = str(raw.get("fact") or "").strip().lower()
        if fact not in FACT_NAMES:
            raise _fail("initiative_fact_invalid")
        op = str(raw.get("op") or "").strip().lower()
        if op not in OPERATORS:
            raise _fail("initiative_operator_invalid")
        if fact in BOOL_FACTS:
            if op != "equals" or not isinstance(raw.get("value"), bool):
                raise _fail("initiative_condition_value_invalid")
            return {"kind": "condition", "fact": fact, "op": "equals", "value": bool(raw["value"])}
        low, high = INT_FACTS[fact]
        if op == "between":
            bounds = raw.get("value")
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                raise _fail("initiative_condition_value_invalid")
            first = _bounded_int(bounds[0], low=low, high=high, code="initiative_condition_value_invalid")
            second = _bounded_int(bounds[1], low=low, high=high, code="initiative_condition_value_invalid")
            if first > second:
                raise _fail("initiative_condition_value_invalid")
            return {"kind": "condition", "fact": fact, "op": "between", "value": [first, second]}
        value = _bounded_int(raw.get("value"), low=low, high=high, code="initiative_condition_value_invalid")
        return {"kind": "condition", "fact": fact, "op": op, "value": value}

    if kind == "date":
        month = _bounded_int(raw.get("month"), low=1, high=12, code="initiative_date_invalid")
        day = _bounded_int(raw.get("day"), low=1, high=31, code="initiative_date_invalid")
        return {"kind": "date", "month": month, "day": day}

    children = raw.get("of")
    if not isinstance(children, (list, tuple)) or not children:
        raise _fail("initiative_trigger_children_invalid")
    if len(children) > MAX_NESTED_TRIGGERS:
        raise _fail("initiative_trigger_children_invalid")
    normalized = [normalize_trigger(child, depth=depth + 1) for child in children]
    return {"kind": kind, "of": normalized}


def normalize_persistence(value: Any) -> str:
    text = str(value or "once").strip().lower()
    if text not in PERSISTENCE:
        raise _fail("initiative_persistence_invalid")
    return text


def compare_fact(fact: str, op: str, value: Any, facts: dict[str, Any]) -> bool:
    """Compare one host fact against a normalized condition; missing facts never match."""
    if fact not in facts:
        return False
    actual = facts.get(fact)
    if fact in BOOL_FACTS:
        return bool(actual) == bool(value)
    try:
        current = float(actual)
    except (TypeError, ValueError):
        return False
    if op == "between":
        low, high = value
        return float(low) <= current <= float(high)
    target = float(value)
    if op == "below":
        return current < target
    if op == "above":
        return current > target
    return current == target


def describe_trigger(trigger: dict[str, Any]) -> str:
    """Render a normalized trigger as a short Chinese phrase for tool output."""
    kind = trigger.get("kind")
    if kind == "timer":
        return f"{trigger['after_minutes']} 分钟后"
    if kind == "clock":
        suffix = "每天" if trigger.get("repeat") == "daily" else "一次"
        return f"{suffix} {trigger['at']}"
    if kind == "date":
        return f"每年 {trigger['month']} 月 {trigger['day']} 日"
    if kind == "condition":
        fact = trigger["fact"]
        op = trigger["op"]
        value = trigger["value"]
        if fact in BOOL_FACTS:
            return f"{fact} 为 {value}"
        if op == "between":
            return f"{fact} 在 {value[0]}~{value[1]} 之间"
        symbol = {"below": "<", "above": ">", "equals": "="}.get(op, op)
        return f"{fact} {symbol} {value}"
    if kind in ("any", "all"):
        joiner = " 或 " if kind == "any" else " 且 "
        return "(" + joiner.join(describe_trigger(child) for child in trigger.get("of", [])) + ")"
    return str(kind)
