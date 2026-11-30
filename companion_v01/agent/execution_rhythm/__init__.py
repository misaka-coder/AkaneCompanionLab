"""Execution Rhythm domain package: config store, evaluation, and tail reminders."""

from .contracts import (
    DEFAULT_PLACEHOLDERS,
    ExecutionRhythmConfig,
    ExecutionRhythmRuleConfig,
    INJECTION_MODES,
    REMINDER_PREFIX,
    RULE_IDS,
    RhythmEvaluationContext,
    RhythmTriggerEvent,
    SCHEMA_VERSION,
    TRIGGER_ORIGINS,
    ToolBatchTelemetry,
    default_config_payload,
    default_rules_payload,
    normalize_rhythm_config,
)
from .evaluator import (
    apply_execution_rhythm,
    build_evaluation_context,
    evaluate_rules,
    record_batch_into_round_state,
    render_rule_message,
    resolve_trigger_origin,
)
from .service import ExecutionRhythmService
from .store import ExecutionRhythmRevisionConflict, ExecutionRhythmStore, compute_config_revision
from .telemetry import classify_tool_call, inspect_tool_result_failure, summarize_tool_batch

__all__ = [
    "DEFAULT_PLACEHOLDERS",
    "ExecutionRhythmConfig",
    "ExecutionRhythmRevisionConflict",
    "ExecutionRhythmRuleConfig",
    "ExecutionRhythmService",
    "ExecutionRhythmStore",
    "INJECTION_MODES",
    "REMINDER_PREFIX",
    "RULE_IDS",
    "RhythmEvaluationContext",
    "RhythmTriggerEvent",
    "SCHEMA_VERSION",
    "TRIGGER_ORIGINS",
    "ToolBatchTelemetry",
    "apply_execution_rhythm",
    "build_evaluation_context",
    "classify_tool_call",
    "compute_config_revision",
    "default_config_payload",
    "default_rules_payload",
    "evaluate_rules",
    "inspect_tool_result_failure",
    "normalize_rhythm_config",
    "record_batch_into_round_state",
    "render_rule_message",
    "resolve_trigger_origin",
    "summarize_tool_batch",
]
