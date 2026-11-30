"""Shared bounded scheduling; tool execution and authorization remain in the host.

[关系说明] ../docs/execution_and_scheduling.md#调度字段与批次顺序
"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
import json
import logging
import time
from typing import Any, Callable

from ..contracts import ToolExecutionResult
from ..protocol.invocation import TOOL_INVOCATION_ID_FIELD
from .policy import tool_parallel_limit


logger = logging.getLogger("akane.tool_batch")


def cancelled_tool_result(tool_type):
    return ToolExecutionResult(
        tool_type=tool_type,
        stream_events=[{"type": "tool_execution_cancelled", "tool_type": tool_type,
                        "status": "cancelled", "reason": "cancelled_before_execution"}],
        followup_context="<tool_use_error>Cancelled before execution; this call did not run.</tool_use_error>",
    )


def execute_tool_batch(
    calls: list[dict[str, Any]],
    *,
    execute: Callable[[dict[str, Any]], ToolExecutionResult],
    handler_for: Callable[[dict[str, Any]], Any],
    cancelled: Callable[[], bool] | None = None,
    scope_id: str = "",
    wait_for_background: Callable[[float], None] | None = None,
    wait_seconds: float | None = None,
) -> list[ToolExecutionResult]:
    from .wait import batch_wait_budget
    with batch_wait_budget(wait_seconds) as deadline:
        results = _execute_tool_batch(calls, execute=execute, handler_for=handler_for,
                                      cancelled=cancelled, scope_id=scope_id)
        if wait_for_background is not None:
            wait_for_background(deadline)
        return results


def _execute_tool_batch(
    calls: list[dict[str, Any]],
    *,
    execute: Callable[[dict[str, Any]], ToolExecutionResult],
    handler_for: Callable[[dict[str, Any]], Any],
    cancelled: Callable[[], bool] | None = None,
    scope_id: str = "",
) -> list[ToolExecutionResult]:
    """Overlap adjacent parallel-capable calls and collect results in call order.

    Return exactly one result per call in request order, including calls skipped
    after cancellation. Ordered actions remain barriers until their tool call
    returns; a background receipt does not imply that later calls depend on it.
    """
    def run(call):
        tool_type = str(call.get("type") or "unknown")
        started_at, started = time.time(), time.monotonic()
        try:
            if cancelled is not None and cancelled() and tool_type != "cancel_task":
                result = cancelled_tool_result(tool_type)
            else:
                result = execute(call)
                if not isinstance(result, ToolExecutionResult):
                    raise TypeError("tool_result_required")
        except Exception as exc:
            # Never expose exception messages: commands and provider errors may
            # contain secrets. A failed hook must not discard other tool results.
            result = ToolExecutionResult(
                tool_type=tool_type,
                stream_events=[{"type": "tool_execution_failed", "tool_type": tool_type,
                                "status": "failed", "reason": "tool_exception:" + type(exc).__name__}],
                followup_context=f"<tool_use_error>Tool execution failed ({type(exc).__name__}); inspect other results before continuing.</tool_use_error>",
            )
        # A handler may hand back a malformed timing field; the executed result
        # must still be returned, so only a real mapping is merged.
        reported_timing = result.execution_timing if isinstance(result.execution_timing, dict) else {}
        timing = {**reported_timing,
            "started_at": started_at, "finished_at": time.time(),
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
        }
        try:
            logger.info("tool_execution_timing %s", json.dumps({
                "scope_id": scope_id, "tool_type": tool_type,
                "call_id": str(call.get(TOOL_INVOCATION_ID_FIELD) or ""), **timing,
            }, ensure_ascii=True))
        except Exception:
            # Diagnostic sink failure must not erase an executed side effect.
            pass
        return replace(result, execution_timing=timing)

    def is_parallel(call):
        try:
            handler = handler_for(call)
            from ..exposure.contracts import ContractBoundHandler
            if isinstance(handler, ContractBoundHandler):
                handler = handler.bind_for_scheduling(call)
                if handler is None:
                    return False
            if bool(getattr(handler, "parallel_execution", False)):
                return True
            from ..traits import spec_is_read_only
            getter = getattr(handler, "tool_spec", None)
            spec = getter() if callable(getter) else None
            return spec_is_read_only(spec)
        except Exception:
            # Metadata failure does not bypass normal dispatch/validation; it
            # only prevents speculative parallel execution.
            return False

    results = []
    parallel_calls = []
    parallel_limit = tool_parallel_limit()

    def flush():
        if len(parallel_calls) == 1:
            results.append(run(parallel_calls[0]))
        elif parallel_calls:
            with ThreadPoolExecutor(max_workers=min(parallel_limit, len(parallel_calls)), thread_name_prefix="akane-tool") as pool:
                futures = [pool.submit(copy_context().run, run, call) for call in parallel_calls]
                results.extend(future.result() for future in futures)
        parallel_calls.clear()

    for call in calls:
        if is_parallel(call):
            parallel_calls.append(call)
        else:
            flush()
            results.append(run(call))
    flush()
    return results
