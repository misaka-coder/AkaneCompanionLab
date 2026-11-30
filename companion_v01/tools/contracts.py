"""Shared tool-handler contract: context, result, metadata and base handler.

Owns cross-domain protocol types and the base handler interface. Canonical
ToolSpec/metadata tables belong to definitions; business handlers live in handlers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable, Mapping

from capcore import CapabilityResult
from ..agent.contracts import AgentSessionScope
from .results.continuation import FollowupDecision

@dataclass(frozen=True)
class TaskExecutionScope:
    """Host-owned execution coordinates; not a grant of filesystem permission."""

    working_directory: str
    task_id: str = ""
    pending_work: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ParentTaskScope:
    """Host-owned parent task scope for silent child jobs without altering reference scopes."""

    task_id: str
    pending_work: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ToolExecutionContext:
    profile_user_id: str
    session_id: str
    now_ts: int
    visual_payload: dict[str, Any]
    character_pack_id: str = ""
    current_user_source_id: str = ""
    client_mode: str = ""
    request_context: dict[str, Any] = field(default_factory=dict)
    execution_scope: TaskExecutionScope | None = None
    parent_task_scope: ParentTaskScope | None = field(default=None, compare=False, repr=False)
    working_directory: str | None = None
    invocation_id: str = ""
    capability_selection: Any = None
    dialogue_target: Any = field(default=None, compare=False, repr=False)
    # Invocation-local host control; never persisted or sent in plugin arguments.
    cancel_requested: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    # Chosen by the host caller, never supplied as a tool argument.
    result_consumer: str = "model"
    model_result_required: bool = False
    followup_default: str | None = None
    global_scope: bool = False
    agent_session: AgentSessionScope | None = None

    @property
    def memory_coordinates(self) -> dict[str, str]:
        if self.agent_session is not None:
            return self.agent_session.memory_coordinates
        return {"profile_user_id": self.profile_user_id, "session_id": self.session_id,
                "character_pack_id": self.character_pack_id}


@dataclass
class ToolFollowupEnvelope:
    """Model-facing tool evidence whose producer owns completeness and continuation."""

    content: str
    producer_bounded: bool = False
    complete: bool = True
    continuation: Mapping[str, Any] | None = None
    diagnostics: Mapping[str, Any] | None = None

    def with_content(self, content: Any) -> "ToolFollowupEnvelope":
        return ToolFollowupEnvelope(
            content=str(content or ""),
            producer_bounded=bool(self.producer_bounded),
            complete=bool(self.complete),
            continuation=dict(self.continuation or {}) or None,
            diagnostics=dict(self.diagnostics or {}) or None,
        )


@dataclass
class ToolExecutionResult:
    tool_type: str
    raw_turns: list[dict[str, Any]] = field(default_factory=list)
    stream_events: list[dict[str, Any]] = field(default_factory=list)
    followup_context: str = ""
    followup_envelope: ToolFollowupEnvelope | None = None
    state_updates: dict[str, Any] = field(default_factory=dict)
    # Optional compact navigation/retention record chosen by the producer.
    # MemCore stores it beside, never instead of, the complete model-visible
    # followup_context so the same observation remains available across turns.
    trace_receipt: Mapping[str, Any] | None = None
    # Internal-only provider image blocks. Never copy this field into prompt
    # text, stream events, logs, memcore, or public final output.
    model_image_inputs: list[dict[str, Any]] = field(default_factory=list)
    # Trusted host postlude, not model arguments and never a tool-result schema dump.
    tool_instruction_documents: list[dict[str, Any]] = field(default_factory=list)
    tool_instruction_client_mode: str = ""
    # Host diagnostics only: never part of model feedback or capability schema.
    execution_timing: dict[str, float] = field(default_factory=dict)
    # Bound by the host, separate from the plugin's result-level preference.
    followup: FollowupDecision | None = None
    # Canonical program result, separate from model previews and UI events.
    capability_result: CapabilityResult | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ToolExecutionAdmission:
    """Host-side admission result for a durable background invocation.

    ``call`` is the exact, normalized call that may be persisted and executed
    later.  ``result`` is an ordinary tool result when validation or approval
    stops submission in the foreground turn.
    """

    call: Mapping[str, Any] | None = None
    result: ToolExecutionResult | None = None

    @classmethod
    def allow(cls, call: Mapping[str, Any]) -> "ToolExecutionAdmission":
        return cls(call=dict(call))

    @classmethod
    def stop(cls, result: ToolExecutionResult) -> "ToolExecutionAdmission":
        return cls(result=result)


def tool_reason_token(value: Any, *, default: str = "tool_operation_failed") -> str:
    """Normalize a failure reason into the short token error envelopes expect."""

    token = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "").strip())[:120].strip("_")
    return token or default


def operation_tool_result(
    *,
    tool_type: str,
    operation_result: Any,
    success_events: list[dict[str, Any]] | None = None,
    state_updates: dict[str, Any] | None = None,
) -> ToolExecutionResult:
    """Map a service operation into one honest model-facing tool result.

    Generated-file and media services return dictionaries with ``ok`` plus a
    human-readable ``followup_context``.  Older handlers copied only the text,
    so ``ok=false`` with no stream event looked successful to the orchestration
    loop.  Keep successful payloads unchanged, but make every explicit failure
    observable and safe to append to the current MemCore turn.
    """

    payload = dict(operation_result) if isinstance(operation_result, Mapping) else {}
    followup = str(payload.get("followup_context") or "").strip()
    is_plain_text = isinstance(operation_result, str)
    explicit_failure = (
        (not isinstance(operation_result, Mapping) and not is_plain_text)
        or payload.get("ok") is False
    )

    # Program consumers must never have to parse the model-facing follow-up
    # text. Keep the operation payload as the value, but remove the transport
    # prose and give text-only operations one honest, typed escape hatch.
    program_payload = {
        key: value for key, value in payload.items() if key != "followup_context"
    }
    business_keys = set(program_payload) - {"ok", "status", "reason", "error"}
    if not business_keys and followup:
        program_payload["text"] = followup
    if is_plain_text:
        program_payload = {"text": operation_result}
    elif not isinstance(operation_result, Mapping):
        program_payload = {"text": str(operation_result or "")}

    if not explicit_failure:
        return ToolExecutionResult(
            tool_type=tool_type,
            stream_events=[
                dict(event)
                for event in list(success_events or [])
                if isinstance(event, Mapping)
            ],
            followup_context=followup,
            state_updates=dict(state_updates or {}),
            capability_result=CapabilityResult(
                is_error=False,
                status=str(payload.get("status") or "ok"),
                content=program_payload,
                value=program_payload,
            ),
        )

    raw_reason = str(
        payload.get("error")
        or payload.get("reason")
        or payload.get("status")
        or "operation_failed"
    ).strip()
    reason = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw_reason)[:120] or "operation_failed"
    failure_event = {
        "type": "tool_execution_failed",
        "tool_type": str(tool_type or "unknown"),
        "status": "failed",
        "reason": reason,
    }
    if not followup:
        followup = f"工具 {tool_type} 没有完成（{reason}）。"
    if "<tool_use_error>" not in followup:
        followup = (
            f"<tool_use_error>{followup} "
            "请基于这个真实失败结果自然告诉用户；不要声称已经完成，也不要虚构产物句柄。"
            "</tool_use_error>"
        )
    return ToolExecutionResult(
        tool_type=tool_type,
        # A failed service response may still contain partial/stale artifact
        # fields. Never project success events from those fields alongside the
        # failure terminal state.
        stream_events=[failure_event],
        followup_context=followup,
        state_updates={
            **dict(state_updates or {}),
            "operation_failure": {
                "tool_type": str(tool_type or "unknown"),
                "reason": reason,
            },
        },
        capability_result=CapabilityResult(
            is_error=True,
            status=str(payload.get("status") or "failed"),
            reason=reason,
            content=program_payload,
        ),
    )


@dataclass(frozen=True)
class ToolMetadata:
    family: str = "general"
    operation: str = "mixed"
    risk: str = "medium"
    default_round_budget: int = 3
    background: bool = False
    aliases: tuple[str, ...] = ()
    input_schema: Mapping[str, Any] | None = None
    requires_confirmation: bool = False

    @property
    def is_read_only(self) -> bool:
        return str(self.operation or "").strip().lower() == "read"


class BaseToolHandler:
    tool_type: str = ""

    def tool_spec(self):
        """M66-C: Return the canonical ToolSpec for this tool. Handlers with an
        explicit override take precedence; all others resolve via TOOL_SPEC_BY_TYPE."""
        from .definitions.builtins import TOOL_SPEC_BY_TYPE
        return TOOL_SPEC_BY_TYPE.get(str(self.tool_type or "").strip())

    def tool_metadata(self) -> ToolMetadata:
        from .definitions.builtins import _project_tool_metadata_from_spec
        spec = self.tool_spec()
        return _project_tool_metadata_from_spec(spec) if spec is not None else ToolMetadata()

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        raise NotImplementedError

    def call_arguments(self, call):
        """Business input of a normalized flat legacy call, without its discriminator."""
        return {key: value for key, value in call.items() if key != "type" and not key.startswith("_tool_")}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        raise NotImplementedError

    def admit_execution(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolExecutionAdmission:
        """Validate and normalize a call before an execution is committed."""

        del context
        return ToolExecutionAdmission.allow(call)

    def execute_admitted(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolExecutionResult:
        """Execute a call already admitted by :meth:`admit_execution`."""

        return self.execute(call=call, context=context)

    def background_job_policy(self) -> tuple[str, str]:
        """Return host completion and memory modes for a detached invocation."""

        return "agent", "timeline"
