"""Provider-neutral child request, capabilities and final reply."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping


SUBAGENT_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})

# Who asked this run to happen. The host fills it from the real call context;
# a model can never claim another sender.
SUBAGENT_SENDER_KINDS = frozenset({"parent_model", "human", "host", "subagent"})


@dataclass(frozen=True, slots=True)
class SubagentProviderCapabilities:
    tool_filter: bool = False
    workspace: bool = False


@dataclass(frozen=True, slots=True)
class SubagentStartRequest:
    task: str
    child_session_id: str
    parent_profile_user_id: str
    parent_session_id: str
    label: str = ""
    working_directory: str = ""
    allowed_tools: tuple[str, ...] = ()
    model: str = ""
    reasoning_effort: str = ""
    execution_context: Mapping[str, str] = field(default_factory=dict)
    run_id: str = ""
    # Communication origin: the admitted message and the answer target. These
    # are host-issued identifiers, never model-authored identity claims.
    message_id: str = ""
    sender_kind: str = ""
    sender_id: str = ""
    reply_to: str = ""
    artifacts: tuple[Mapping[str, str], ...] = ()
    input_record: Mapping[str, Any] = field(default_factory=dict)
    conversation_ref: str = ""
    reply_delivery: Mapping[str, Any] = field(default_factory=dict)
    # Host-only in-memory execution context, excluded from request serializers.
    recovery_context: Mapping[str, Any] = field(default_factory=dict)
    execution_epoch: int = 0
    recovery_stage: Callable[[dict], dict] | None = None
    recovery_route: Callable[[Any], dict] | None = None
    recovery_success: Callable[[], None] | None = None
    recovery_admit: Callable[[], str] | None = None


@dataclass(frozen=True, slots=True)
class SubagentRunResult:
    status: str
    child_session_id: str
    summary: str = ""
    artifacts: tuple[dict[str, str], ...] = ()
    reason: str = ""
    model: str = ""
    usage: Mapping[str, int | float] = field(default_factory=dict)
    # Ordinary text reply; ``summary`` keeps the host's bounded receipt.
    reply_text: str = ""
    # Prepared file deliveries the child explicitly asked for. The channel
    # decides what can really be sent; nothing here is a sent receipt.
    deliveries: tuple[dict[str, str], ...] = ()
    model_recovery: Mapping[str, Any] = field(default_factory=dict)
    recovery_stage_receipt: Mapping[str, Any] = field(default_factory=dict)
    # True only after the shared memory/turn/coordinator/plugin scopes returned
    # normally. A durable stage alone never authorizes queued release.
    recovery_resources_released: bool = False
