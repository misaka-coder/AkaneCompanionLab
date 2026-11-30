"""Request targets and result contracts shared by the model runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .failures import ModelFailure


class _CompletionPayload(dict):
    """Wire fields plus request-local source positions, never sent as JSON keys."""

    history_message_indexes: tuple[tuple[int, int], ...] = ()
    persistent_message_indexes: tuple[int, ...] = ()
    provider_session_id: str = ""
    current_user_prompt: str = ""


def _apply_document_structure(result: Any) -> None:
    """Attach one document's structural facts where its raw text is known.

    Every caller that builds a call result — the two provider transports, the
    offline fixtures and tests — gets the same reading of the wire text, so
    later delivery decisions never have to re-derive it from the raw string.
    Imported here rather than at module scope because the parser itself is
    part of this package and must not be imported while it is loading.
    """

    from .parsing import json_structure_facts
    from ..replies.streaming.markup import looks_like_character_markup

    if looks_like_character_markup(result.raw_text):
        result.external_text = False
        return
    facts = json_structure_facts(result.raw_text)
    result.external_text = facts.external_text


@dataclass
class ModelBundle:
    client: Any
    model: str


@dataclass(frozen=True)
class ModelExecutionTarget:
    """Immutable per-turn model routing decision.

    Captured once per user turn so concurrent conversations never share or
    mutate each other's model selection.  ``bundle`` already carries the
    resolved client and provider model id; ``role`` marks which route was
    chosen and ``reason`` records the routing evidence for audit.
    """

    role: str
    bundle: ModelBundle
    model: str
    reason: str

    @property
    def protocol(self) -> str:
        client = getattr(self.bundle, "client", self.bundle)
        return str(getattr(client, "_akane_protocol", getattr(client, "protocol", "")) or "").strip().lower()

    def to_public(self) -> dict[str, str]:
        return {
            "role": str(self.role or "").strip(),
            "model": str(self.model or "").strip(),
            "reason": str(self.reason or "").strip(),
            "protocol": self.protocol,
        }


@dataclass(frozen=True)
class ProviderToolProfile:
    supports_native_tools: bool = False
    native_call_shape: str = "openai_tool_calls"
    verified: bool = False
    notes: str = ""


@dataclass
class NDJSONCallResult:
    events: list[dict[str, Any]]
    event_timings: list[dict[str, Any]]
    elapsed_ms: float
    stopped_early: bool
    completed_stream: bool
    stop_event_type: str
    error: str
    failure: ModelFailure | None = None


@dataclass
class ChatJSONResult:
    parsed: dict[str, Any]
    raw_text: str
    error: str = ""
    fallback_used: bool = False
    metadata_status: str = "missing"
    metadata_present: bool = False
    finish_reason: str = ""
    native_finish_reason: str = ""
    request_attempts: int = 1
    failure: ModelFailure | None = None
    provider_continuation: dict[str, Any] = field(default_factory=dict, repr=False)
    # Structure of this document, attached by the parse layer.
    external_text: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        _apply_document_structure(self)


@dataclass
class ChatJSONStreamResult:
    parsed: dict[str, Any]
    raw_text: str
    elapsed_ms: float
    error: str
    latest_emotion: str
    latest_speech: str
    native_preface_text: str = ""
    fallback_used: bool = False
    metadata_status: str = "missing"
    metadata_present: bool = False
    finish_reason: str = ""
    native_finish_reason: str = ""
    failure: ModelFailure | None = None
    partial_tool_arguments: bool = False
    provider_continuation: dict[str, Any] = field(default_factory=dict, repr=False)
    # Structure of this document, attached by the parse layer.
    external_text: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        _apply_document_structure(self)


@dataclass
class ChatTextResult:
    """Raw model text from a plain-text completion (no JSON requirement)."""

    text: str
    raw_text: str
    error: str = ""
    failure: ModelFailure | None = None


@dataclass
class ChatAgentResult:
    """One working request: ordinary assistant text plus native tool calls.

    This is the result contract of an agent loop that does not force a final
    JSON report. The body is plain assistant text; actions stay native tool
    calls. Provider facts (finish reason, truncation, failure, retry count) keep
    the same meaning as in :class:`ChatJSONResult`.
    """

    text: str = ""
    raw_text: str = ""
    native_tool_calls: list[dict[str, Any]] = field(default_factory=list)
    reasoning_content: str = ""
    continuation: dict[str, Any] = field(default_factory=dict, repr=False)
    error: str = ""
    failure: ModelFailure | None = None
    finish_reason: str = ""
    native_finish_reason: str = ""
    request_attempts: int = 1
    truncated: bool = False
