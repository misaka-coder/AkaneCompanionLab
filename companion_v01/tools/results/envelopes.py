"""Provider-neutral receipts, with transport and capability outcomes kept distinct."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Mapping

from capcore import CapabilityResult

from ..definitions.execution import EXEC_TOOL_SPEC_BY_ID
from ..contracts import ToolExecutionResult, ToolFollowupEnvelope
from ..protocol.invocation import ToolInvocation, ToolResultEnvelope, ValidationResult


# "This target cannot be used in this scope" rather than "the call failed".
# Kept in one place so capability results and execution envelopes agree.
_UNAVAILABLE_CAPABILITY_REASONS = frozenset({
    "capability_not_available",
    "executor_runtime_changed",
    "tool_not_declared",
})

# Declared result facts. An object exposing none of them is not a tool result,
# and must not be presented to the model as one.
_TOOL_RESULT_FACTS = (
    "tool_type",
    "followup_context",
    "followup_envelope",
    "stream_events",
    "state_updates",
    "capability_result",
)

# A command that ran and then failed inside a policy/processing step is a
# business failure with its own detail key, not a transport error.
_POLICY_STEP_FAILURE_STATUSES = frozenset({
    "resource_exhausted",
    "policy_rejected",
    "policy_failed",
    "result_processing_failed",
})


def _stream_events(result: Any) -> list[Any]:
    """Declared events as a sequence - never the characters of a string."""
    events = getattr(result, "stream_events", None)
    return list(events) if isinstance(events, (list, tuple)) else []


def _state_updates(result: Any) -> dict[str, Any]:
    updates = getattr(result, "state_updates", None)
    return dict(updates) if isinstance(updates, Mapping) else {}


def _shape_problems(result: Any) -> dict[str, str]:
    """Name declared facts whose actual shape cannot be used as declared."""
    problems: dict[str, str] = {}
    events = getattr(result, "stream_events", None)
    if events is not None and not isinstance(events, (list, tuple)):
        problems["stream_events"] = type(events).__name__
    updates = getattr(result, "state_updates", None)
    if updates is not None and not isinstance(updates, Mapping):
        problems["state_updates"] = type(updates).__name__
    feedback = getattr(result, "followup_context", None)
    if feedback is not None and not isinstance(feedback, str):
        problems["followup_context"] = type(feedback).__name__
    return problems


def _declares_tool_result(result: Any) -> bool:
    return any(hasattr(result, fact) for fact in _TOOL_RESULT_FACTS)


def _final_exec_envelope(
    *,
    invocation: ToolInvocation,
    result: ToolExecutionResult,
) -> ToolResultEnvelope:
    """Build the execution envelope with an honest status mapping.

    The generic builder labels every non-None result ``ok``; for the execution
    tools the command's own outcome (failed / timed_out / cancelled /
    execution_unknown) and the approval / unavailable cases must surface on the
    envelope so nothing downstream mistakes a failed command for success.
    """
    base = tool_execution_result_to_envelope(invocation=invocation, result=result)
    if base.status == "error":
        return base
    capability_result = result.capability_result
    if (
        capability_result is not None
        and capability_result.is_error
        and capability_result.status in _POLICY_STEP_FAILURE_STATUSES
    ):
        detail_key = "resource_limit" if capability_result.status == "resource_exhausted" else "policy_failure"
        detail = {detail_key: capability_result.content}
        if capability_result.status == "result_processing_failed" and isinstance(capability_result.content, Mapping):
            detail = {key: capability_result.content.get(key) for key in ("policy_failure", "execution_receipt")}
        return ToolResultEnvelope(
            invocation_id=base.invocation_id,
            status="error",
            model_feedback=base.model_feedback,
            data={**dict(base.data or {}), **detail},
            events=list(base.events or []),
        )
    if capability_result is not None and capability_result.is_error:
        reason = str(capability_result.reason or capability_result.status or "tool_execution_failed")
        status = "unavailable" if reason in _UNAVAILABLE_CAPABILITY_REASONS else "error"
        return ToolResultEnvelope(
            invocation_id=base.invocation_id,
            status=status,
            model_feedback=base.model_feedback,
            data={**dict(base.data or {}), "code": reason},
            events=list(base.events or []),
        )
    if invocation.name == "open_music_search":
        execution = result.state_updates.get("capability_execution") or {}
        return ToolResultEnvelope(
            invocation_id=base.invocation_id,
            status="ok" if execution.get("status") == "succeeded" else "error",
            model_feedback=base.model_feedback,
            data={**dict(base.data or {}), "status": execution.get("status"), "code": execution.get("reason")},
            events=list(base.events or []),
        )
    if str(invocation.name or "").strip() not in EXEC_TOOL_SPEC_BY_ID:
        return base
    return ToolResultEnvelope(
        invocation_id=base.invocation_id,
        status=_exec_status_from_events(tool_type=str(invocation.name or "").strip(), events=_stream_events(result)),
        model_feedback=base.model_feedback,
        data=dict(base.data or {}),
        events=list(base.events or []),
    )


def _exec_status_from_events(*, tool_type: str, events: list[Any]) -> str:
    """Read a command's outcome from its own events; the first fact wins.

    Approval still outstanding reports ``ask``. A command that was cancelled, or
    an input session that is parked, counts as ok for the transport because the
    call itself was received -- the business outcome stays in the event and in
    ``capability_result``. Everything else that is not a success is an error.
    """
    for event in events:
        if not isinstance(event, Mapping):
            continue
        event_type = str(event.get("type") or "").strip()
        if event_type == "capability_approval_required":
            return "ask"
        if event_type != "capability_execution_result":
            continue
        inner = str(event.get("status") or "").strip()
        if inner == "unavailable":
            return "unavailable"
        if inner in {"completed", "running"}:
            return "ok"
        if tool_type == "cancel_task" and inner in {"cancelled", "already_ended"}:
            return "ok"
        if tool_type == "write_command_input" and inner in {"idle", "pending", "written"}:
            return "ok"
        return "error"
    return "ok"


def validation_result_to_envelope(
    *,
    invocation: ToolInvocation,
    validation: ValidationResult,
) -> ToolResultEnvelope:
    message = str(validation.message or validation.code or "tool_validation_failed").strip()
    return ToolResultEnvelope(
        invocation_id=invocation.id,
        status="error",
        model_feedback=f"<tool_use_error>{message}</tool_use_error>",
        data={
            "code": str(validation.code or "validation_failed"),
            "tool": str(invocation.name or ""),
            **({"validation": validation.details} if validation.details else {}),
        },
    )


def tool_execution_result_to_envelope(
    *,
    invocation: ToolInvocation,
    result: Any,
) -> ToolResultEnvelope:
    """Neutral receipt for one tool result.

    ``ok`` states that an execution result came back; it is not a claim that
    the action succeeded. The business outcome stays in ``capability_result``
    and the stream events, and an unrecognized object is an error rather than
    a silent success.
    """
    if result is None:
        return ToolResultEnvelope(
            invocation_id=invocation.id,
            status="error",
            model_feedback="<tool_use_error>工具执行没有返回结果。</tool_use_error>",
            data={"code": "empty_result", "tool": str(invocation.name or "")},
        )
    if not _declares_tool_result(result):
        # A foreign object is not evidence that the call succeeded, and nothing
        # about it can be reported as a tool fact.
        returned_type = type(result).__name__
        return ToolResultEnvelope(
            invocation_id=invocation.id,
            status="error",
            model_feedback=(
                "<tool_use_error>工具调用返回了系统无法识别的结果对象"
                f"（{returned_type}），不能据此认定这次调用成功或失败。"
                "请明确说明本次没有拿到可确认的结果。</tool_use_error>"
            ),
            data={
                "code": "unrecognized_tool_result",
                "tool": str(invocation.name or ""),
                "returned_type": returned_type,
            },
        )
    followup_envelope = getattr(result, "followup_envelope", None)
    followup = str(getattr(followup_envelope, "content", "") or getattr(result, "followup_context", "") or "").strip()
    followup_data: dict[str, Any] = {}
    if isinstance(followup_envelope, ToolFollowupEnvelope):
        followup_data = {
            "producer_bounded": bool(followup_envelope.producer_bounded),
            "complete": bool(followup_envelope.complete),
            "continuation": dict(followup_envelope.continuation or {}),
            "diagnostics": dict(followup_envelope.diagnostics or {}),
        }
    problems = _shape_problems(result)
    if problems:
        # Malformed facts are reported instead of being coerced into empty
        # events, empty updates, or a completion claim.
        followup = (followup + "\n" if followup else "") + (
            "宿主返回的结果里存在形状异常的字段："
            + json.dumps(problems, ensure_ascii=False, sort_keys=True)
            + "。这些字段没有被采信，不能据此认定对应动作已经完成。"
        )
    return ToolResultEnvelope(
        invocation_id=invocation.id,
        status="ok",
        model_feedback=followup,
        data={
            "tool_type": str(getattr(result, "tool_type", "") or invocation.name),
            "state_updates": _state_updates(result),
            **({"followup": followup_data} if followup_data else {}),
            **({"result_shape_problem": problems} if problems else {}),
        },
        events=_stream_events(result),
    )


def validation_failure_result(
    *,
    invocation: ToolInvocation,
    validation: ValidationResult,
) -> tuple[ToolExecutionResult, ToolResultEnvelope]:
    """Pair a failed admission with feedback for both legacy and native callers."""
    envelope = validation_result_to_envelope(invocation=invocation, validation=validation)
    status = "unavailable" if validation.code in {"not_available", "unknown_tool"} else "rejected"
    event = {
        "type": "capability_execution_result",
        "tool_type": invocation.name,
        "status": status,
        "reason": str(validation.code or "validation_failed"),
    }
    return (
        ToolExecutionResult(
            tool_type=invocation.name,
            stream_events=[event],
            followup_context=envelope.model_feedback,
            state_updates={
                "capability_execution": {
                    "tool_type": invocation.name,
                    "status": status,
                    "reason": str(validation.code or "validation_failed"),
                }
            },
        ),
        ToolResultEnvelope(
            invocation_id=envelope.invocation_id,
            status=envelope.status,
            model_feedback=envelope.model_feedback,
            data=dict(envelope.data or {}),
            events=[event],
        ),
    )


def broker_capability_result(
    *,
    status: str,
    reason: str = "",
    data: Mapping[str, Any],
) -> CapabilityResult:
    """Keep a broker's business payload independent of its model projection.

    The caller supplies the final authoritative outcome, including any failed
    artifact registration. Only confirmed success publishes a program value;
    failures and execution_unknown retain evidence without inventing success.
    Copy before presentation code can remove image bytes or add UI metadata.
    """
    payload = deepcopy(dict(data))
    succeeded = status == "succeeded"
    return CapabilityResult(
        is_error=not succeeded,
        status=status,
        reason=reason,
        content=payload,
        **({"value": payload} if succeeded else {}),
    )


def broker_constraint_result(
    *,
    invocation: ToolInvocation,
    broker_result: Any,
    server_local: bool = False,
) -> tuple[ToolExecutionResult, ToolResultEnvelope] | None:
    """Map shared policy/resource failures from either broker result contract."""
    if server_local:
        policy_failure = getattr(broker_result, "policy_failure", None)
        resource_limit = getattr(broker_result, "resource_limit", None)
    else:
        data = getattr(broker_result, "data", {}) or {}
        policy_failure = data.get("policy_failure")
        resource_limit = data.get("resource_limit")
        policy_failure = policy_failure if isinstance(policy_failure, dict) else None
        resource_limit = resource_limit if isinstance(resource_limit, dict) else None
    if policy_failure is not None:
        from companion_v01.execution.policies.results import policy_failure_tool_result

        result = policy_failure_tool_result(invocation.name, broker_result.status, broker_result.reason, policy_failure)
    elif resource_limit is not None:
        from companion_v01.execution.policies.limits import resource_limit_tool_result

        result = resource_limit_tool_result(invocation.name, resource_limit)
    else:
        return None
    return result, _final_exec_envelope(invocation=invocation, result=result)


def server_local_broker_result(
    *,
    invocation: ToolInvocation,
    broker_result: Any,
) -> tuple[Any | None, ToolResultEnvelope]:
    """Preserve ordinary capability outcomes and expose broker failures honestly."""
    constrained = broker_constraint_result(invocation=invocation, broker_result=broker_result, server_local=True)
    if constrained is not None:
        return constrained
    result = broker_result.result
    if broker_result.status != "succeeded" or result is None:
        reason = str(broker_result.reason or broker_result.status or "server_local_execution_failed")
        diagnostic = getattr(broker_result, "diagnostic", None)
        feedback = (
            f"<tool_use_error>工具执行没有得到可确认的结果（{reason}）。"
            "请明确说明结果未确认，不要重试可能产生重复副作用的动作。</tool_use_error>"
        )
        if diagnostic:
            feedback += "\n诊断：" + json.dumps(diagnostic, ensure_ascii=False, sort_keys=True)
        event = {
            "type": "capability_execution_result",
            "tool_type": invocation.name,
            "status": broker_result.status,
            "reason": reason,
        }
        failure_result = ToolExecutionResult(
            tool_type=invocation.name,
            stream_events=[event],
            followup_context=feedback,
            state_updates={
                "capability_execution": {
                    "tool_type": invocation.name,
                    "status": broker_result.status,
                    "reason": reason,
                }
            },
        )
        return failure_result, ToolResultEnvelope(
            invocation_id=invocation.id,
            status="error",
            model_feedback=feedback,
            data={"code": reason, "tool": invocation.name, "status": broker_result.status,
                  **({"diagnostic": diagnostic} if diagnostic else {})},
            events=[event],
        )
    envelope = _final_exec_envelope(invocation=invocation, result=result)
    if envelope.data.get("code") == "unrecognized_tool_result":
        # The callback ran, so its side effects are unknown. Return the typed
        # failure to the loop as well as the envelope; otherwise the normal
        # consumer discards the envelope and only sees a foreign object.
        event = {
            "type": "capability_execution_result", "tool_type": invocation.name,
            "status": "execution_unknown", "reason": "unrecognized_tool_result",
        }
        failure = ToolExecutionResult(
            tool_type=invocation.name, followup_context=envelope.model_feedback,
            stream_events=[event],
        )
        return failure, ToolResultEnvelope(
            invocation_id=envelope.invocation_id, status=envelope.status,
            model_feedback=envelope.model_feedback, data=dict(envelope.data), events=[event],
        )
    return result, envelope
