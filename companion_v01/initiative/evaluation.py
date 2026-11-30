"""Trigger evaluation, edge latching and due-time computation.

Time-based triggers are due at a stored timestamp. Every node owns its own path
inside the trigger, so a timer nested in `all(...)` keeps its own due time and a
composite can never borrow the root's clock.

Condition triggers fire on the rising edge only: staying past the threshold does
not repeat, returning to the other side re-arms it. That latch replaces a daily
cap. A missing host fact is reported as unknown instead of "false", so an
unreadable sensor can neither fire a rule nor silently clear its latch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .rules import BOOL_FACTS, compare_fact

ROOT_PATH = "0"


@dataclass(frozen=True)
class TriggerEvaluation:
    matched: bool
    observable: bool = True
    edge_state: dict[str, Any] = field(default_factory=dict)
    state_changed: bool = False
    next_due_at: int = 0


def _local(ts: int) -> datetime:
    return datetime.fromtimestamp(int(ts))


def next_clock_ts(after_ts: int, at: str) -> int:
    """Return the next local occurrence of HH:MM strictly after after_ts."""
    hour_text, minute_text = str(at).split(":")
    hour, minute = int(hour_text), int(minute_text)
    moment = _local(after_ts)
    candidate = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= moment:
        candidate = candidate + timedelta(days=1)
    return int(candidate.timestamp())


def _child_path(path: str, index: int) -> str:
    return f"{path}.{index}"


def initial_due_map(trigger: dict[str, Any], created_ts: int) -> dict[str, int]:
    """Resolve the first due timestamp for every time node of a fresh rule."""
    due: dict[str, int] = {}

    def walk(node: dict[str, Any], path: str) -> None:
        kind = node.get("kind")
        if kind == "timer":
            due[path] = int(created_ts) + int(node["after_minutes"]) * 60
        elif kind == "clock":
            due[path] = next_clock_ts(created_ts, str(node["at"]))
        elif kind in ("any", "all"):
            for index, child in enumerate(node.get("of") or []):
                if isinstance(child, dict):
                    walk(child, _child_path(path, index))

    if isinstance(trigger, dict) and trigger:
        walk(trigger, ROOT_PATH)
    return due


def advance_schedule(
    trigger: dict[str, Any], due_map: dict[str, Any] | None, now_ts: int
) -> dict[str, int]:
    """Move every time node to its next occurrence after a real wake-up."""
    advanced = {str(key): int(value) for key, value in (due_map or {}).items() if int(value or 0) > 0}

    def walk(node: dict[str, Any], path: str) -> None:
        kind = node.get("kind")
        if kind == "timer":
            advanced[path] = int(now_ts) + int(node["after_minutes"]) * 60
        elif kind == "clock":
            if node.get("repeat") == "daily":
                advanced[path] = next_clock_ts(now_ts, str(node["at"]))
            else:
                advanced.pop(path, None)
        elif kind in ("any", "all"):
            for index, child in enumerate(node.get("of") or []):
                if isinstance(child, dict):
                    walk(child, _child_path(path, index))

    if isinstance(trigger, dict) and trigger:
        walk(trigger, ROOT_PATH)
    return advanced


def earliest_due(due_map: dict[str, Any] | None) -> int:
    values = [int(value) for value in (due_map or {}).values() if int(value or 0) > 0]
    return min(values) if values else 0


def initial_due_at(trigger: dict[str, Any], created_ts: int) -> int:
    """Resolve the earliest due timestamp for a freshly written rule (0 if none)."""
    return earliest_due(initial_due_map(trigger, created_ts))


def _date_matches(trigger: dict[str, Any], now_ts: int) -> bool:
    moment = _local(now_ts)
    return moment.month == int(trigger["month"]) and moment.day == int(trigger["day"])


def _fired_today(last_fired_at: int, now_ts: int) -> bool:
    if last_fired_at <= 0:
        return False
    return _local(last_fired_at).date() == _local(now_ts).date()


def trigger_is_time_based(trigger: dict[str, Any]) -> bool:
    kind = trigger.get("kind")
    if kind in ("timer", "clock", "date"):
        return True
    if kind in ("any", "all"):
        return any(trigger_is_time_based(child) for child in trigger.get("of", []))
    return False


def describe_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Return only the closed-vocabulary facts, coerced for display and comparison."""
    projection: dict[str, Any] = {}
    for name, value in facts.items():
        if name in BOOL_FACTS:
            projection[name] = bool(value)
            continue
        try:
            projection[name] = float(value)
        except (TypeError, ValueError):
            continue
    return projection


@dataclass(frozen=True)
class _Context:
    facts: dict[str, Any]
    now_ts: int
    last_fired_at: int
    due: dict[str, int]
    fallback_due: int


def _leaf_truth(node: dict[str, Any], path: str, ctx: _Context) -> bool | None:
    """Return True, False or None (a required host fact was unreadable)."""
    kind = node.get("kind")
    if kind in {"timer", "clock"}:
        due = int(ctx.due.get(path) or (ctx.fallback_due if path == ROOT_PATH else 0) or 0)
        return bool(due) and ctx.now_ts >= due
    if kind == "date":
        return _date_matches(node, ctx.now_ts) and not _fired_today(ctx.last_fired_at, ctx.now_ts)
    fact = str(node["fact"])
    if fact not in ctx.facts:
        return None
    return compare_fact(fact, str(node["op"]), node.get("value"), ctx.facts)


def _observe_trigger(
    node: dict[str, Any], path: str, ctx: _Context, latched: dict[str, bool], *, legacy_latched: bool
) -> tuple[bool | None, bool]:
    """Return the current level and whether this node has a fresh occurrence.

    A condition needs a rising edge. A stored timer/clock occurrence stays ready
    until delivery advances its due timestamp, even if polling skips the entire
    interval before that timestamp. Composite nodes keep each child's edge.
    """
    previous = bool(latched.get(path, legacy_latched))
    if node.get("kind") in {"any", "all"}:
        children = [
            _observe_trigger(child, _child_path(path, index), ctx, latched, legacy_latched=legacy_latched)
            for index, child in enumerate(node["of"])
        ]
        levels = [level for level, _ in children]
        if node["kind"] == "all":
            if False in levels:
                truth = False
            elif None in levels:
                truth = None
            else:
                truth = True
        else:
            if True in levels:
                truth = True
            elif None in levels:
                truth = None
            else:
                truth = False
        fresh = truth is True and (not previous or any(ready for _, ready in children))
    else:
        truth = _leaf_truth(node, path, ctx)
        fresh = truth is True and (node["kind"] != "condition" or not previous)
    if truth is not None:
        latched[path] = truth
    return truth, fresh


def _normalized_state(edge_state: dict[str, Any] | None) -> dict[str, Any]:
    state = dict(edge_state or {})
    latched = state.get("latched")
    if not isinstance(latched, dict):
        latched = {}
    due = state.get("due")
    if not isinstance(due, dict):
        due = {}
    return {
        **state,
        "latched": {str(key): bool(value) for key, value in latched.items()},
        "due": {str(key): int(value) for key, value in due.items() if int(value or 0) > 0},
    }


def evaluate_trigger(
    trigger: dict[str, Any],
    facts: dict[str, Any],
    *,
    now_ts: int,
    last_fired_at: int = 0,
    edge_state: dict[str, Any] | None = None,
    fallback_due: int = 0,
) -> TriggerEvaluation:
    """Evaluate one normalized trigger without touching storage."""
    if not isinstance(trigger, dict) or not trigger:
        return TriggerEvaluation(matched=False, observable=False, edge_state=_normalized_state(edge_state))
    state = _normalized_state(edge_state)
    ctx = _Context(
        facts=describe_facts(facts if isinstance(facts, dict) else {}),
        now_ts=int(now_ts),
        last_fired_at=int(last_fired_at or 0),
        due=dict(state["due"]),
        fallback_due=int(fallback_due or 0),
    )
    before = {**state, "latched": dict(state["latched"])}
    truth, matched = _observe_trigger(
        trigger, ROOT_PATH, ctx, state["latched"], legacy_latched=bool(state["latched"].get(ROOT_PATH))
    )
    if truth is None:
        return TriggerEvaluation(
            matched=False,
            observable=False,
            edge_state=before,
            state_changed=False,
            next_due_at=earliest_due(state["due"]),
        )
    return TriggerEvaluation(
        matched=matched,
        observable=True,
        edge_state=state,
        state_changed=before != state,
        next_due_at=earliest_due(state["due"]),
    )
