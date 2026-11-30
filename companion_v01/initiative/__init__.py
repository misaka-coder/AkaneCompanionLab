"""Self-written initiative rules: vocabulary, evaluation and wake-up plumbing."""

from __future__ import annotations

from .evaluation import (
    TriggerEvaluation,
    advance_schedule,
    describe_facts,
    earliest_due,
    evaluate_trigger,
    initial_due_map,
    initial_due_at,
    next_clock_ts,
    trigger_is_time_based,
)
from .facts import build_facts, describe_elapsed
from .outcome import InitiativeOutcomeMixin
from .rules import (
    BOOL_FACTS,
    CHANNEL_DESKTOP,
    CHANNEL_QQ_PRIVATE,
    CHANNELS,
    FACT_NAMES,
    INT_FACTS,
    MAX_INTENT_CHARS,
    MAX_REASON_CHARS,
    OPERATORS,
    PERSISTENCE,
    TRIGGER_KINDS,
    InitiativeRuleError,
    channel_for_client,
    compare_fact,
    describe_trigger,
    new_rule_id,
    normalize_clock_text,
    normalize_persistence,
    normalize_trigger,
)
from .scheduler import INITIATIVE_TURN_KIND, InitiativeScheduler
from .wake import render_initiative_brief

__all__ = [
    "BOOL_FACTS",
    "CHANNEL_DESKTOP",
    "CHANNEL_QQ_PRIVATE",
    "CHANNELS",
    "FACT_NAMES",
    "INITIATIVE_TURN_KIND",
    "INT_FACTS",
    "MAX_INTENT_CHARS",
    "MAX_REASON_CHARS",
    "OPERATORS",
    "PERSISTENCE",
    "TRIGGER_KINDS",
    "InitiativeOutcomeMixin",
    "InitiativeRuleError",
    "InitiativeScheduler",
    "TriggerEvaluation",
    "advance_schedule",
    "build_facts",
    "channel_for_client",
    "compare_fact",
    "describe_elapsed",
    "describe_facts",
    "describe_trigger",
    "earliest_due",
    "evaluate_trigger",
    "initial_due_map",
    "initial_due_at",
    "new_rule_id",
    "next_clock_ts",
    "normalize_clock_text",
    "normalize_persistence",
    "normalize_trigger",
    "render_initiative_brief",
    "trigger_is_time_based",
]
