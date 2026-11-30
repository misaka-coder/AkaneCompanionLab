"""Shared command execution statuses, output budgets and wait normalization.

The capability fabric registers these tools when a provider is configured.
Runtime readiness is reported explicitly; schema exposure follows host selection.

[关系说明] docs/process_and_output.md#等待与查询
"""

from __future__ import annotations

from typing import Any


EXEC_RUN_TOOL_NAME = "run_command"
EXEC_STATUS_TOOL_NAME = "read_task_output"
EXEC_CANCEL_TOOL_NAME = "cancel_task"

# Command-inner execution statuses carried by run_command / read_task_output payloads.
# These are the command's own outcome, orthogonal to the executor broker's
# dispatch-integrity status (see runs/mapping.map_exec_run_outcome).
EXEC_STATUS_RUNNING = "running"
EXEC_STATUS_COMPLETED = "completed"
EXEC_STATUS_FAILED = "failed"
EXEC_STATUS_TIMED_OUT = "timed_out"
EXEC_STATUS_CANCELLED = "cancelled"
EXEC_STATUS_UNAVAILABLE = "unavailable"
EXEC_STATUS_UNKNOWN = "unknown"
EXEC_STATUS_EXECUTION_UNKNOWN = "execution_unknown"

EXEC_RUN_INNER_STATUSES: frozenset[str] = frozenset(
    {
        EXEC_STATUS_COMPLETED,
        EXEC_STATUS_FAILED,
        EXEC_STATUS_TIMED_OUT,
        EXEC_STATUS_CANCELLED,
        EXEC_STATUS_RUNNING,
        EXEC_STATUS_UNAVAILABLE,
        EXEC_STATUS_EXECUTION_UNKNOWN,
    }
)
EXEC_STATUS_QUERY_STATUSES: frozenset[str] = frozenset(
    {
        EXEC_STATUS_RUNNING,
        EXEC_STATUS_COMPLETED,
        EXEC_STATUS_FAILED,
        EXEC_STATUS_TIMED_OUT,
        EXEC_STATUS_CANCELLED,
        EXEC_STATUS_UNAVAILABLE,
        EXEC_STATUS_UNKNOWN,
        EXEC_STATUS_EXECUTION_UNKNOWN,
    }
)
EXEC_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        EXEC_STATUS_COMPLETED,
        EXEC_STATUS_FAILED,
        EXEC_STATUS_TIMED_OUT,
        EXEC_STATUS_CANCELLED,
        # Bounded kill-retry fallback: the executor gave up confirming
        # termination; the run is terminal so it can be evicted, and the
        # status honestly reports "cannot confirm" instead of fake success.
        EXEC_STATUS_EXECUTION_UNKNOWN,
    }
)

# cancel_task outcome: confirmed cancellation, an ended/unknown run, or a
# failed termination attempt. A cancellation request alone is never success.
EXEC_CANCEL_RESULT_STATUSES: frozenset[str] = frozenset(
    {EXEC_STATUS_CANCELLED, "already_ended", EXEC_STATUS_UNKNOWN, "cancel_failed"}
)

# Command-end reason describing the *output stream* rather than the command's own
# result: the command's process ended while a surviving child still held the
# inherited stdout/stderr handles, so the captured output ends at that exit and
# the exit code above remains the command's real result.
EXEC_REASON_OUTPUT_OPEN_AFTER_EXIT = "output_open_after_exit"

# Execution deadlines are opt-in; returning a running receipt never ends a
# process. Initial/status waits only bound how long a tool call waits for it.
EXEC_DEFAULT_TIMEOUT_SECONDS = 0
EXEC_DEFAULT_INITIAL_WAIT_SECONDS = 8
EXEC_MIN_INITIAL_WAIT_SECONDS = 1
EXEC_MAX_INITIAL_WAIT_SECONDS = 10
EXEC_DEFAULT_STATUS_WAIT_SECONDS = 0
EXEC_MIN_STATUS_WAIT_SECONDS = 0
EXEC_MAX_STATUS_WAIT_SECONDS = 60

EXEC_DEFAULT_RUN_RETENTION_SECONDS = 600
EXEC_DEFAULT_MAX_RUNS = 128
EXEC_DEFAULT_MAX_LOG_BYTES = 64 * 1024
# The initial result is intentionally generous: most commands should be usable
# without a mechanical follow-up. Status reads are smaller incremental views.
EXEC_INITIAL_OUTPUT_MAX_BYTES = 50 * 1024
EXEC_INITIAL_OUTPUT_MAX_LINES = 2000
EXEC_STATUS_OUTPUT_MAX_BYTES = 32 * 1024
EXEC_STATUS_OUTPUT_MAX_LINES = 1000
# Leave room for JSON escaping, status metadata, and model feedback around the
# bounded text. These are envelope budgets, not additional visible output.
EXEC_RUN_RESULT_MAX_BYTES = 128 * 1024
EXEC_STATUS_RESULT_MAX_BYTES = 96 * 1024
EXEC_CANCEL_RESULT_MAX_BYTES = 4 * 1024

EXEC_CWD_MAX_CHARS = 512
EXEC_RUN_ID_MAX_CHARS = 96
EXEC_CURSOR_MAX_CHARS = 160

# Output-artifact registration states, orthogonal to the command's own status.
# ``registered`` is the only success; everything else is a structured reason
# for the model to act on without pretending the file was delivered.
ARTIFACT_STATUS_REGISTERED = "registered"
ARTIFACT_STATUS_REGISTRATION_FAILED = "registration_failed"
ARTIFACT_STATUS_NOT_REGISTERED = "not_registered"
ARTIFACT_STATUS_NOT_REQUESTED = "not_requested"


def normalize_timeout_seconds(value: Any) -> int:
    if value is None:
        return EXEC_DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_execution_timeout") from exc
    if isinstance(value, bool) or seconds < 0 or (isinstance(value, float) and value != seconds):
        raise ValueError("invalid_execution_timeout")
    return seconds


def normalize_initial_wait_seconds(value: Any) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = EXEC_DEFAULT_INITIAL_WAIT_SECONDS
    return max(EXEC_MIN_INITIAL_WAIT_SECONDS, min(EXEC_MAX_INITIAL_WAIT_SECONDS, seconds))


def normalize_status_wait_seconds(value: Any) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = EXEC_DEFAULT_STATUS_WAIT_SECONDS
    return max(EXEC_MIN_STATUS_WAIT_SECONDS, min(EXEC_MAX_STATUS_WAIT_SECONDS, seconds))
