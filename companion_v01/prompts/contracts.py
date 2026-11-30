"""Request, resolved environment and material types for model input preparation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from companion_v01.channels.protocol import ClientProtocolContext
from companion_v01.prompts.domains import DomainProfile
from charpack_core.resource_manifest import ResourceManifest
from .contributions import MaterializedPromptContexts
from .profiles import PromptProfile

if TYPE_CHECKING:
    from ..agent.loop.room_deltas import RoomRoundDelivery


@dataclass(frozen=True)
class ContextRequest:
    """Inputs used by the model-context pipeline, local to one invocation."""

    session_id: str
    user_message: str
    recent_raw: list[dict[str, Any]]
    confirmed_snippets: list[str]
    now_ts: int
    profile_user_id: str
    current_visual_payload: Any = None
    extra_user_context: str = ""
    stable_extra_context: str = ""
    stable_system_context: str = ""
    client_context: ClientProtocolContext | None = None
    resource_manifest: ResourceManifest | None = None
    character_pack_id: str = ""
    allow_tool_call: bool = True
    final_debug_enabled: bool | None = None
    enable_native_tools: bool = False
    chat_model_override: str = ""
    execution_target: Any = None
    post_user_turns: list[dict[str, Any]] | None = None
    prompt_exclude_source_ids: list[str] | None = None
    domain_profile_id: str = ""
    prompt_scope: str = ""
    current_user_source_id: str = ""
    current_input_transient: bool = False
    current_actor_relation: str = ""
    authorization_profile_user_id: str = ""
    actor_stable_id: str = ""
    actor_profile_user_id: str = ""
    request_projection_state: dict[str, Any] | None = None
    native_user_images: list[dict[str, Any]] | None = None
    room_delivery: RoomRoundDelivery | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompt_scope", str(self.prompt_scope or "").strip().lower())
        if not isinstance(self.request_projection_state, dict):
            object.__setattr__(self, "request_projection_state", None)

    @property
    def agent_config(self):
        from ..agent.contracts import AgentSessionConfig
        config = (self.request_projection_state or {}).get("_agent_config")
        return config if isinstance(config, AgentSessionConfig) else None

    @property
    def tool_coordinates(self) -> dict[str, str]:
        if self.agent_config is not None:
            return self.agent_config.scope.parent_coordinates
        return {"profile_user_id": self.profile_user_id, "session_id": self.session_id,
                "character_pack_id": self.character_pack_id}


@dataclass(frozen=True)
class ContextEnvironment:
    """Resolved host policies and resources shared by the preparation stages."""

    client_context: ClientProtocolContext
    care_enabled: bool
    prompt_builder: Any
    prompt_profile: PromptProfile
    domain_profile: DomainProfile
    domain_profile_context: str
    tool_capability_available: bool
    effective_allow_tool_call: bool
    debug_enabled: bool
    resource_manifest: ResourceManifest | None
    manifest: Any
    desktop_pet_character_only: bool
    character_pack_persona_enabled: bool
    harness_prompt: Any = None


@dataclass(frozen=True)
class ExtraContextSections:
    materialized: MaterializedPromptContexts
    audit_sections: list[dict[str, Any]]
    stable: str
    volatile: str


@dataclass(frozen=True)
class ContextMaterials:
    """Prepared prompt contributions; budgeting only changes the history layer."""

    memory_text: str
    persona_context: dict[str, Any]
    current_visual_context: str
    resource_context: str
    visual_defaults: dict[str, Any]
    extra: ExtraContextSections
    mode_prompt_override: str
    system_prompt_override: str
