"""Explicit request, prompt and memory state shared by turn stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, TYPE_CHECKING

from companion_v01.channels.protocol import ClientProtocolContext
from charpack_core.resource_manifest import ResourceManifest

if TYPE_CHECKING:
    from ..conversation.private.scope import PrivateTurnScope


@dataclass(frozen=True)
class AgentSessionScope:
    """Host-bound working identity, separate from its human delivery conversation.

    The parent coordinates retain the actual caller's grants and channel target.
    The stable Agent ID owns its memory, project selection and control state.
    This object is supplied by the driver, never reconstructed from model text.
    """

    agent_id: str
    label: str
    parent_profile_user_id: str
    parent_session_id: str
    parent_character_pack_id: str
    conversation_ref: str = ""
    working_directory: str = ""
    run_id: str = ""
    activity_kind: str = ""  # Historical tool completions only; never starts an activity Agent.

    @property
    def memory_coordinates(self) -> dict[str, str]:
        return {"profile_user_id": self.agent_id, "session_id": self.agent_id, "character_pack_id": ""}

    @property
    def parent_coordinates(self) -> dict[str, str]:
        return {
            "profile_user_id": self.parent_profile_user_id,
            "session_id": self.parent_session_id,
            "character_pack_id": self.parent_character_pack_id,
        }


@dataclass(frozen=True)
class AgentSessionConfig:
    """Per-run presentation and model adapter; execution stays in run_turn."""

    scope: AgentSessionScope
    model_client: Any
    execution_target: Any
    system_prompt: str
    recovery_context: Mapping[str, Any] = field(default_factory=dict)
    recovery_turn_id: str = ""
    recovery_route_ref: str = ""
    recovery_stage: Callable[[dict], dict] | None = None
    recovery_success: Callable[[], None] | None = None
    recovery_admit: Callable[[], str] | None = None
    identity_prompt: str | None = None
    project_prompt: str = ""
    execution_epoch: int = 0


@dataclass(frozen=True)
class TurnIdentity:
    session_id: str
    profile_user_id: str
    character_pack_id: str
    domain_profile_id: str
    actor_stable_id: str
    actor_display_name: str
    trace_id: str


@dataclass(frozen=True)
class TurnRequest:
    mode: str
    payload: dict[str, Any]
    client_context: ClientProtocolContext
    user_message: str
    now_ts: int
    date_label: str
    time_of_day: str
    prompt_scope: str
    turn_control_id: str
    plugin_external_event: dict[str, Any] | None

    @property
    def streaming(self) -> bool:
        return str(self.mode or "").strip() == "stream"

    @property
    def external_event_turn(self) -> bool:
        return self.plugin_external_event is not None


@dataclass(frozen=True)
class TurnPersistence:
    transient_user_turn: bool
    current_input_transient: bool
    externally_managed_memcore_turn: bool
    persist_assistant_turn: bool
    speculative_voice_candidate: bool
    private_scope: PrivateTurnScope | None
    memory_channel: str


@dataclass
class TurnPromptState:
    resource_manifest: ResourceManifest | None
    chat_model_override: str
    extra_user_context: str
    user_images: list[dict[str, Any]]
    execution_target: Any
    final_debug_enabled: bool | None
    recent_raw: list[dict[str, Any]]
    confirmed_snippets: list[str]
    exclude_source_ids: list[str]
    request_projection_state: dict[str, Any]
    stable_extra_context: str = ""


@dataclass
class TurnMemoryState:
    user_record: dict[str, Any]
    source_id: str
    turn_id: str
    failure: dict[str, Any] | None


@dataclass(frozen=True)
class TurnDiagnostics:
    router_output: dict[str, Any]
    router_timing: dict[str, Any]
    retrieval_result: dict[str, Any]
    verifier_output: dict[str, Any]
    verifier_timing: dict[str, Any]


@dataclass(frozen=True)
class PreparedTurn:
    identity: TurnIdentity
    request: TurnRequest
    persistence: TurnPersistence
    prompt: TurnPromptState
    memory: TurnMemoryState
    diagnostics: TurnDiagnostics
    agent_session: AgentSessionScope | None = None


@dataclass(frozen=True)
class DeferredTurn:
    """Preparation ended before opening or writing a dialogue turn."""

    output: dict[str, Any]
