"""Request and attempt state shared by one generation and its recovery paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from companion_v01.channels.protocol import ClientProtocolContext
from charpack_core.resource_manifest import ResourceManifest


@dataclass(frozen=True)
class GenerationRequest:
    """Keep routing, output identity, and projection tied to one generation."""

    generation_context: dict[str, Any]
    profile_user_id: str
    session_id: str
    user_message: str
    client_context: ClientProtocolContext | None
    resource_manifest: ResourceManifest | None
    domain_profile_id: str
    request_projection_state: dict[str, Any] | None
    user_images: list[dict[str, Any]] | None
    chat_model_override: str
    execution_target: Any
    request_observer: Any
    allow_tool_call: bool
    failure_output: dict[str, Any] | None = None

    @property
    def agent_config(self):
        from ..contracts import AgentSessionConfig
        config = (self.request_projection_state or {}).get("_agent_config")
        return config if isinstance(config, AgentSessionConfig) else None

    @property
    def is_character_markup(self) -> bool:
        return self.agent_config is None and str(
            (self.generation_context or {}).get("assistant_output_format") or ""
        ).strip() == "character_markup"

    @property
    def expect_voice_output(self) -> bool:
        return bool((self.generation_context or {}).get("voice_output_enabled"))

    def output_inputs(self) -> dict[str, Any]:
        return {
            "generation_context": self.generation_context,
            "profile_user_id": self.profile_user_id,
            "session_id": self.session_id,
            "client_context": self.client_context,
            "resource_manifest": self.resource_manifest,
            "user_message": self.user_message,
            "domain_profile_id": self.domain_profile_id,
        }

    @property
    def provider_session_scope(self) -> str:
        """Private stable scope for provider session routing; never prompt content."""
        return "\0".join((str(self.profile_user_id or "").strip(), str(self.session_id or "").strip()))

    def provider_inputs(self, *, prompt_cache_key: str, retry_note: str) -> dict[str, Any]:
        return {
            "generation_context": self.generation_context,
            "request_projection_state": self.request_projection_state,
            "user_images": self.user_images,
            "chat_model_override": self.chat_model_override,
            "execution_target": self.execution_target,
            "prompt_cache_key": prompt_cache_key,
            "provider_session_id": self.provider_session_scope,
            "retry_note": retry_note,
            "request_observer": self.request_observer,
            "allow_tool_call": self.allow_tool_call,
        }

    def recovery_inputs(self, *, prompt_cache_key: str) -> dict[str, Any]:
        return {
            **self.output_inputs(),
            "request_projection_state": self.request_projection_state,
            "user_images": self.user_images,
            "chat_model_override": self.chat_model_override,
            "execution_target": self.execution_target,
            "request_observer": self.request_observer,
            "prompt_cache_key": prompt_cache_key,
            "provider_session_id": self.provider_session_scope,
        }


@dataclass
class GenerationStreamState:
    """Mutable delivery and failure state owned by one streaming request."""

    normalized: dict[str, Any] = field(default_factory=dict)
    delivered_segments: list[str] = field(default_factory=list)
    delivered_utterances: list[dict[str, Any]] = field(default_factory=list)
    had_speech_units: bool = False
    stream_error: str = ""
    stream_partial: dict[str, str] = field(default_factory=dict)
    provider_output_raw: str = ""
    retry_feedback: str = ""
    transport_failures: int = 0
    attempts_made: int = 0
    nonstream_transport_failure: bool = False
    terminal_accepted: bool = False
    # Structural facts of the last attempt's own document, from the parse layer.
    external_text: bool = False


@dataclass(frozen=True)
class GenerationStreamAttempt:
    result: Any
    had_speech_chunk: bool
    delivered_utterances: list[dict[str, Any]] = field(default_factory=list)
    had_speech_units: bool = False
    speech_text: str = ""


@dataclass(frozen=True)
class GenerationJSONAttempt:
    result: Any
    parsed: Any
    error: str
    provider_output_raw: str
    parse_fallback: bool
    transport_failure: bool


@dataclass(frozen=True)
class GenerationStreamFallback:
    normalized: dict[str, Any]
    provider_output_raw: str
    transport_failure: bool
    recovered: bool
    failure_output: dict[str, Any] | None = None
    external_text: bool = False
