"""Resolve the current client, prompt policy and host resources."""
from __future__ import annotations

from typing import Any
from dataclasses import replace

import config as mod_config

from companion_v01.channels.protocol import ClientCapability, ClientMode, ClientProtocolContext
from companion_v01.prompts.domains import DomainProfileRegistry, build_domain_profile_prompt
from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.characters.profiles import PERSONA
from charpack_core.resource_manifest import ResourceManifest
from ..builder import PromptBuilder
from ..contracts import ContextEnvironment, ContextRequest
from ..profiles import PromptModule, PromptProfileRegistry, configure_qq_conversation_prompt
from ..harness import request_harness_prompt


def resolve_environment(engine: Any, request: ContextRequest) -> ContextEnvironment:
    harness_prompt = request_harness_prompt(getattr(request, "request_projection_state", None))
    resource_manifest = request.resource_manifest
    client_context = request.client_context or engine._resolve_client_protocol_context({})
    care_status_getter = getattr(engine, "care_feature_status", None)
    care_status = care_status_getter() if callable(care_status_getter) else {"enabled": True}
    care_enabled = bool(care_status.get("enabled", True))
    care_context_resolver = getattr(engine, "care_enabled_for_context", None)
    if care_enabled and callable(care_context_resolver):
        care_enabled = bool(
            care_context_resolver(
                character_pack_id=request.character_pack_id,
                client_context=client_context,
            )
        )
    prompt_builder = engine._get_prompt_builder()
    prompt_profile = engine._get_prompt_profile_registry().resolve(client_context, care_enabled=care_enabled)
    prompt_profile = configure_qq_conversation_prompt(
        prompt_profile, session_id=request.session_id,
        current_actor_relation=request.current_actor_relation,
    )
    from companion_v01.prompts.context.speech import configure_speech_prompt

    if harness_prompt is not None:
        # The experiment supplies action selection; retain the actual client contract.
        from ..blocks import build_system_prompt
        blocks = tuple(key for key in prompt_profile.system_block_ids if key != "tool_execution_intent")
        # Adapters such as QQ and scene insert or append their own contract.
        # Remove only the text of the identified decision block, preserving those additions.
        override = prompt_profile.system_prompt_override
        if "tool_execution_intent" in prompt_profile.system_block_ids:
            override = override.replace(build_system_prompt("tool_execution_intent"), "", 1)
        prompt_profile = replace(prompt_profile, system_block_ids=blocks,
                                 system_prompt_override=override)
    prompt_profile = configure_speech_prompt(engine, request.character_pack_id, client_context, prompt_profile)
    domain_profile = DomainProfileRegistry().get(
        request.domain_profile_id if prompt_profile.includes(PromptModule.DOMAIN_PROFILE) else ""
    )
    domain_profile_context = build_domain_profile_prompt(domain_profile)
    tool_capability_available = bool(
        prompt_profile.includes(PromptModule.TOOLS) and client_context.has_capability(ClientCapability.TOOL_ACTIONS)
    )
    effective_allow_tool_call = bool(request.allow_tool_call and tool_capability_available)
    requested_debug_enabled = bool(
        getattr(mod_config, "FINAL_DEBUG", False)
        if request.final_debug_enabled is None
        else request.final_debug_enabled
    )
    debug_enabled = bool(requested_debug_enabled and prompt_profile.supports_thought_debug)
    desktop_pet_character_only = client_context.effective_mode == ClientMode.DESKTOP_PET
    character_pack_persona_enabled = client_context.effective_mode in {ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT}
    agent_config = getattr(request, "agent_config", None)
    if agent_config is not None:
        # Identity and output format are adapters; tool and memory policies stay shared.
        care_enabled = False
        debug_enabled = False
        resource_manifest = manifest = None
        character_pack_persona_enabled = False
        prompt_profile = replace(prompt_profile, modules=(PromptModule.EXTRA_CONTEXT.value, PromptModule.TOOLS.value),
            system_block_ids=(), system_prompt_override=(agent_config.identity_prompt
                if harness_prompt is not None and agent_config.identity_prompt is not None
                else agent_config.system_prompt),
            fast_mode_prompt="Reply in ordinary text; actions use native tool calls.",
            debug_mode_prompt="Reply in ordinary text; actions use native tool calls.", supports_thought_debug=False)
    else:
        if client_context.effective_mode != ClientMode.QQ_TEXT:
            resource_manifest = resource_manifest or engine.resource_manifest
        manifest = resource_manifest.refresh() if resource_manifest else None
    return ContextEnvironment(
        client_context=client_context,
        care_enabled=care_enabled,
        prompt_builder=prompt_builder,
        prompt_profile=prompt_profile,
        domain_profile=domain_profile,
        domain_profile_context=domain_profile_context,
        tool_capability_available=tool_capability_available,
        effective_allow_tool_call=effective_allow_tool_call,
        debug_enabled=debug_enabled,
        resource_manifest=resource_manifest,
        manifest=manifest,
        desktop_pet_character_only=desktop_pet_character_only,
        character_pack_persona_enabled=character_pack_persona_enabled,
        harness_prompt=harness_prompt,
    )



class ContextEnvironmentMixin:
    def _get_prompt_builder(self) -> PromptBuilder:
        prompt_builder = getattr(self, "prompt_builder", None)
        if prompt_builder is None:
            prompt_builder = PromptBuilder(
                PERSONA,
                stable_system_blocks_provider=getattr(
                    self,
                    "stable_system_blocks_provider",
                    None,
                ),
            )
            self.prompt_builder = prompt_builder
        return prompt_builder

    def _get_mode_profile_registry(self) -> ModeProfileRegistry:
        registry = getattr(self, "mode_profile_registry", None)
        if registry is None:
            registry = ModeProfileRegistry()
            self.mode_profile_registry = registry
        return registry

    def _get_prompt_profile_registry(self) -> PromptProfileRegistry:
        registry = getattr(self, "prompt_profile_registry", None)
        if registry is None:
            registry = PromptProfileRegistry()
            self.prompt_profile_registry = registry
        return registry

    def _resolve_client_protocol_context(self, payload: dict[str, Any] | None) -> ClientProtocolContext:
        return self._get_mode_profile_registry().resolve_from_payload(payload)

    def _resolve_resource_manifest_for_client(
        self,
        *,
        client_mode: str = "",
        character_pack_id: str = "",
    ) -> ResourceManifest | None:
        raw_mode = client_mode.value if isinstance(client_mode, ClientMode) else str(client_mode or "").strip()
        character_pack_mode = raw_mode in {
            ClientMode.DESKTOP_PET.value,
            ClientMode.QQ_TEXT.value,
        }
        if not character_pack_mode:
            return self.resource_manifest

        service = getattr(self, "desktop_pet_character_resources", None)
        if service is None:
            return None if raw_mode == ClientMode.QQ_TEXT.value else self.resource_manifest
        manifest = service.get_manifest(character_pack_id) if character_pack_id else None
        if raw_mode == ClientMode.QQ_TEXT.value:
            return manifest
        return manifest or self.resource_manifest

    def _resolve_turn_resource_manifest(
        self,
        payload: dict[str, Any],
        client_context: ClientProtocolContext,
    ) -> ResourceManifest | None:
        from companion_v01.conversation.targets import is_service_domain
        if is_service_domain(self._resolve_payload_character_pack_id(payload)):
            return None
        if client_context.effective_mode not in {
            ClientMode.DESKTOP_PET,
            ClientMode.QQ_TEXT,
        }:
            return self.resource_manifest
        return self._resolve_resource_manifest_for_client(
            client_mode=client_context.effective_mode.value,
            character_pack_id=self._resolve_payload_character_pack_id(payload),
        )

    @staticmethod
    def _resolve_payload_character_pack_id(payload: dict[str, Any]) -> str:
        from ...agent.turns.context import resolve_payload_character_pack_id as _fn

        return _fn(payload)

    @staticmethod
    def _resolve_turn_actor(payload: dict[str, Any]) -> tuple[str, str]:
        from ...agent.turns.context import resolve_turn_actor as _fn

        return _fn(payload)

    @staticmethod
    def _resolve_turn_domain_profile(payload: dict[str, Any]) -> str:
        from companion_v01.prompts.domains import DomainProfileRegistry

        return DomainProfileRegistry().get(payload.get("domain_profile")).id

    def _resolve_turn_speaker_identity(
        self,
        client_context: ClientProtocolContext,
        character_pack_id: str,
    ) -> dict[str, str]:
        """Resolve display speaker identity for the current turn.

        DesktopPet / QQ text modes with a valid character pack  →  character pack identity.
        Other modes  →  persona_profiles.toml defaults (PERSONA).
        """
        from companion_v01.conversation.targets import is_service_domain, registry_for
        if is_service_domain(character_pack_id):
            registry = registry_for(self)
            target = registry.from_domain(character_pack_id)
            registry.validate(target)
            name = registry.service_persona(target).name
            return {"character_id": target.speaker_id, "assistant_name": name,
                    "user_label": "用户", "app_name": name, "pack_id": ""}
        if client_context is not None and client_context.effective_mode in {ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT}:
            service = getattr(self, "desktop_pet_character_resources", None)
            if service is not None and character_pack_id:
                identity_builder = getattr(service, "build_character_identity", None)
                if identity_builder is not None:
                    try:
                        identity = identity_builder(character_pack_id)
                    except Exception:
                        identity = {}
                    if identity:
                        return {
                            "character_id": str(identity.get("character_id") or identity.get("pack_id") or ""),
                            "assistant_name": str(identity.get("assistant_name") or ""),
                            "user_label": str(identity.get("user_label") or ""),
                            "app_name": str(identity.get("app_name") or ""),
                            "pack_id": str(identity.get("pack_id") or ""),
                        }

        return {
            "character_id": "",
            "assistant_name": PERSONA.assistant_name,
            "user_label": PERSONA.user_label,
            "app_name": PERSONA.assistant_name,
            "pack_id": "",
        }
