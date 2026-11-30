"""Native provider identities and explicit host-internal invocation bridges.

The dict bridge is a business-handler representation, not a model-body protocol.
Provider source and pairing IDs come from the actual native extraction boundary;
host-created typed invocations may leave source empty without claiming a provider.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any


# Provider identities are never inferred from JSON body contents.
NATIVE_OPENAI = "native_openai"
NATIVE_ANTHROPIC = "native_anthropic"
TOOL_SOURCE_FIELD = "_tool_source"
TOOL_INVOCATION_ID_FIELD = "_tool_invocation_id"
TOOL_MODEL_NAME_FIELD = "_tool_model_name"
TOOL_MODEL_ARGUMENTS_FIELD = "_tool_model_arguments"
TOOL_PARSE_ERROR_FIELD = "_tool_parse_error"
TOOL_RAW_ARGUMENTS_FIELD = "_tool_raw_arguments"
NATIVE_TOOL_CALL_FIELD = "_native_tool_call"
NATIVE_TOOL_CALLS_FIELD = "_native_tool_calls"
# Provider-private reasoning that must accompany a DeepSeek assistant tool call
# when the same open turn is replayed. This is an in-process wire sidecar, not
# durable conversation content and not a MemCore record field.
NATIVE_REASONING_CONTENT_FIELD = "_native_reasoning_content"
TOOL_EXECUTION_RECEIPT_FIELD = "_tool_execution_receipt"
TOOL_EXECUTION_RECEIPTS_FIELD = "_tool_execution_receipts"
# M66-C: Frozen round — carry the per-turn CapabilitySelection from prepare_context
# through _prepare_tool_round_decisions so normalize/validate/execute do not
# re-resolve tool handlers a second time for the same round.
TOOL_CAPABILITY_SELECTION_FIELD = "_tool_capability_selection"


@dataclass
class ToolInvocation:
    """A single tool call, independent of how the model expressed it."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    id: str = ""
    execution_receipt: dict[str, Any] = field(default_factory=dict)
    parse_error: str = ""
    raw_arguments: Any = None
    # Provider wire values are preserved separately from prepared business args.
    model_name: str = ""
    model_arguments: Any = None
    capability_selection: Any = field(default=None, compare=False, repr=False)
    background: bool = False
    scheduling_error: str = ""

    def __post_init__(self) -> None:
        from .names import canonical_tool_name
        name = canonical_tool_name(self.name)
        if name != self.name:
            self.model_name = self.model_name or self.name
            if self.model_arguments is None:
                self.model_arguments = dict(self.arguments)
            self.name = name
        if not str(self.id or "").strip():
            self.id = f"call_{uuid.uuid4().hex[:16]}"


@dataclass
class ValidationResult:
    """Outcome of validating a ToolInvocation against a tool's contract.

    On failure, `message` is model-facing (fed back verbatim so the model can
    self-correct) and `code` is machine-readable for logging/metrics
    (e.g. "unknown_tool", "bad_args", "not_available").
    """

    ok: bool
    message: str = ""
    code: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls) -> "ValidationResult":
        return cls(ok=True)

    @classmethod
    def fail(cls, code: str, message: str, *, details: dict[str, Any] | None = None) -> "ValidationResult":
        return cls(ok=False, code=str(code or ""), message=str(message or ""), details=dict(details or {}))


@dataclass
class ToolResultEnvelope:
    """Provider-agnostic result shape for future tool feedback plumbing.

    The live path still consumes ToolExecutionResult today. This envelope is
    introduced alongside ToolInvocation so later slices can move execution
    results to the same provider-neutral boundary without inventing another
    shape.
    """

    invocation_id: str
    status: str
    model_feedback: str
    data: dict[str, Any] | None = None
    events: list[dict[str, Any]] = field(default_factory=list)


def invocation_from_call(
    tool_call: Any,
    *,
    source: str,
    invocation_id: str = "",
    capability_selection: Any = None,
) -> ToolInvocation | None:
    """Rebuild a host-internal handler call with its explicitly supplied origin.

    This bridge is not an ingress parser. Native carrier admission is owned by
    parse_tool_call; handler normalization supplies the already-known source/ID.
    """
    if not isinstance(tool_call, dict):
        return None
    name = str(tool_call.get("type") or "").strip()
    if not name:
        return None
    embedded_id = str(tool_call.get(TOOL_INVOCATION_ID_FIELD) or "").strip()
    embedded_receipt = tool_call.get(TOOL_EXECUTION_RECEIPT_FIELD)
    embedded_parse_error = str(tool_call.get(TOOL_PARSE_ERROR_FIELD) or "").strip()
    embedded_raw_arguments = tool_call.get(TOOL_RAW_ARGUMENTS_FIELD)
    embedded_model_name = str(tool_call.get(TOOL_MODEL_NAME_FIELD) or "").strip()
    embedded_model_arguments = tool_call.get(TOOL_MODEL_ARGUMENTS_FIELD)
    embedded_selection = tool_call.get(TOOL_CAPABILITY_SELECTION_FIELD)
    arguments = {key: value for key, value in tool_call.items() if key != "type" and not str(key).startswith("_tool_")}
    return ToolInvocation(
        name=name,
        arguments=arguments,
        source=source,
        id=invocation_id or embedded_id,
        execution_receipt=dict(embedded_receipt) if isinstance(embedded_receipt, dict) else {},
        parse_error=embedded_parse_error,
        raw_arguments=embedded_raw_arguments,
        model_name=embedded_model_name,
        model_arguments=embedded_model_arguments,
        capability_selection=capability_selection if capability_selection is not None else embedded_selection,
        background=tool_call.get("_tool_background") is True,
        scheduling_error=str(tool_call.get("_tool_scheduling_error") or ""),
    )


def invocation_to_call(
    invocation: ToolInvocation,
    *,
    include_metadata: bool = False,
) -> dict[str, Any]:
    """Project a typed invocation to the host's handler business mapping.

    Metadata is optional for business handlers and retained for host dispatch;
    this representation is never a model-body tool protocol.
    """
    tool_call = {"type": invocation.name, **dict(invocation.arguments or {})}
    if include_metadata:
        tool_call[TOOL_INVOCATION_ID_FIELD] = str(invocation.id or "")
        if invocation.background:
            tool_call["_tool_background"] = True
        if invocation.scheduling_error:
            tool_call["_tool_scheduling_error"] = invocation.scheduling_error
    if include_metadata and invocation.source:
        tool_call[TOOL_SOURCE_FIELD] = str(invocation.source or "")
        tool_call[TOOL_INVOCATION_ID_FIELD] = str(invocation.id or "")
    if include_metadata and invocation.execution_receipt:
        tool_call[TOOL_EXECUTION_RECEIPT_FIELD] = dict(invocation.execution_receipt)
    if include_metadata and invocation.model_name:
        tool_call[TOOL_MODEL_NAME_FIELD] = str(invocation.model_name)
    if include_metadata and invocation.model_arguments is not None:
        tool_call[TOOL_MODEL_ARGUMENTS_FIELD] = (
            dict(invocation.model_arguments)
            if isinstance(invocation.model_arguments, dict)
            else invocation.model_arguments
        )
    if include_metadata and invocation.parse_error:
        tool_call[TOOL_PARSE_ERROR_FIELD] = str(invocation.parse_error)
        tool_call[TOOL_RAW_ARGUMENTS_FIELD] = invocation.raw_arguments
    if include_metadata and invocation.capability_selection is not None:
        tool_call[TOOL_CAPABILITY_SELECTION_FIELD] = invocation.capability_selection
    return tool_call
