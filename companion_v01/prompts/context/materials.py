"""Resolve client policies, persona, visual resources and context contributions."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from companion_v01.channels.desktop.inbound.context import (
    sanitize_desktop_context_text,
)
from companion_v01.prompts.context.desktop import build_turn_extra_user_context, build_desktop_context_prompt
from ..blocks import merge_extra_user_context
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.care.prompt import strip_care_prompt_contract
from ..contracts import ContextEnvironment, ContextMaterials, ContextRequest, ExtraContextSections
from ..contributions import PromptContextContribution, PromptContextLifecycle, materialize_prompt_contexts
from ..profiles import PromptModule
from .memory_projection import MemoryProjectionView

logger = logging.getLogger("akane.response_builder")


@dataclass(frozen=True)
class _VisualInputs:
    attachment_service: Any
    current_visual_context_payload: Any
    persona_context: dict[str, Any]
    automatic_character_context: str
    visual_observation_sections: list[str]


def prepare_materials(
    engine: Any,
    request: ContextRequest,
    environment: ContextEnvironment,
    projection: MemoryProjectionView,
) -> ContextMaterials:
    memory_text = "\n\n".join(request.confirmed_snippets) if request.confirmed_snippets else ""
    visual = _prepare_visual_inputs(engine, request, environment)
    extra = _prepare_extra_context(engine, request, environment, projection, visual)
    resource_context, current_visual_context, visual_defaults = _prepare_visual_resources(
        engine,
        request,
        environment,
        visual,
    )
    mode_prompt_override = environment.prompt_profile.mode_prompt_override(debug_enabled=environment.debug_enabled)
    if not environment.care_enabled and not mode_prompt_override:
        mode_prompt_override = strip_care_prompt_contract(
            environment.prompt_builder.persona.final_debug_mode_prompt
            if environment.debug_enabled
            else environment.prompt_builder.persona.final_fast_mode_prompt
        )
    system_prompt_override = environment.prompt_profile.system_prompt_override
    return ContextMaterials(
        memory_text=memory_text,
        persona_context=visual.persona_context,
        current_visual_context=current_visual_context,
        resource_context=resource_context,
        visual_defaults=visual_defaults,
        extra=extra,
        mode_prompt_override=mode_prompt_override,
        system_prompt_override=system_prompt_override,
    )


def _prepare_visual_inputs(engine: Any, request: ContextRequest, environment: ContextEnvironment) -> _VisualInputs:
    attachment_service = engine._get_attachment_inbox_service()
    current_visual_context_payload = engine._resolve_current_visual_payload(
        session_id=request.session_id,
        current_visual_payload=request.current_visual_payload,
    )
    current_character = (
        current_visual_context_payload.get("character")
        if isinstance(current_visual_context_payload, dict)
        and isinstance(current_visual_context_payload.get("character"), dict)
        else {}
    )
    current_character_outfit = str(current_character.get("outfit") or "").strip()
    scene_observation_context = (
        engine.vision_service.build_scene_prompt_context(
            visual_payload=current_visual_context_payload,
        )
        if engine.vision_service is not None
        and environment.prompt_profile.includes(PromptModule.SCENE_OBSERVATION)
        and not environment.desktop_pet_character_only
        else ""
    )
    outfit_observation_context = (
        engine.vision_service.build_outfit_prompt_context(
            visual_payload=current_visual_context_payload,
        )
        if engine.vision_service is not None
        and environment.prompt_profile.includes(PromptModule.OUTFIT_OBSERVATION)
        and not environment.desktop_pet_character_only
        else ""
    )
    character_pack_persona_context = (
        engine._build_desktop_pet_character_pack_prompt_context(
            character_pack_id=request.character_pack_id,
            resource_manifest=environment.resource_manifest,
            client_mode=environment.client_context.effective_mode.value,
            preferred_outfit=current_character_outfit,
        )
        if environment.character_pack_persona_enabled and environment.prompt_profile.includes(PromptModule.PERSONA)
        else {"system_context": "", "reference_context": "", "active_id": ""}
    )
    automatic_character_context = ""
    if environment.character_pack_persona_enabled and request.character_pack_id:
        context_library_service = getattr(
            getattr(engine, "desktop_pet_character_resources", None),
            "context_libraries",
            None,
        )
        automatic_context_builder = getattr(
            context_library_service,
            "build_automatic_context",
            None,
        )
        if automatic_context_builder is not None:
            try:
                automatic_character_context = str(
                    automatic_context_builder(request.character_pack_id, request.user_message) or ""
                ).strip()
            except Exception as exc:
                logger.warning("automatic character context loading failed: %s", exc)
                automatic_character_context = ""
    persona_context = character_pack_persona_context
    visual_observation_sections = [
        text
        for text in [
            scene_observation_context,
            outfit_observation_context,
        ]
        if text
    ]
    return _VisualInputs(
        attachment_service=attachment_service,
        current_visual_context_payload=current_visual_context_payload,
        persona_context=persona_context,
        automatic_character_context=automatic_character_context,
        visual_observation_sections=visual_observation_sections,
    )


def _prepare_extra_context(
    engine: Any,
    request: ContextRequest,
    environment: ContextEnvironment,
    projection: MemoryProjectionView,
    visual: _VisualInputs,
) -> ExtraContextSections:
    extra_context = str(request.extra_user_context or "").strip()
    stable_extra_context = str(request.stable_extra_context or "").strip()
    # The last flag is a placement contract, not a Bot-specific exception:
    # per-turn transport/event material changes on every request and must stay
    # after append-only history, while durable runtime context can precede it.
    extra_context_contributions = [
        PromptContextContribution(
            name="session_stable_context",
            content=stable_extra_context if environment.prompt_profile.includes(PromptModule.EXTRA_CONTEXT) else "",
            lifecycle=PromptContextLifecycle.STABLE,
        ),
        PromptContextContribution(
            name="relationship",
            content=engine._build_memory_relationship_context(
                profile_user_id=request.profile_user_id,
                character_pack_id=request.character_pack_id,
                now_ts=request.now_ts,
            ) if request.agent_config is None else "",
            lifecycle=PromptContextLifecycle.STABLE,
            enabled=request.agent_config is None,
        ),
        PromptContextContribution(
            name="attachment_focus",
            content=lambda: visual.attachment_service.build_activity_prompt_context(
                profile_user_id=request.tool_coordinates["profile_user_id"],
                session_id=request.tool_coordinates["session_id"],
            ),
            lifecycle=_declared_activity_context_lifecycle(visual.attachment_service),
            enabled=bool(
                visual.attachment_service is not None
                and environment.prompt_profile.includes(PromptModule.EXTRA_CONTEXT)
                and environment.client_context.effective_mode in {ClientMode.QQ_TEXT, ClientMode.DESKTOP_PET}
            ),
        ),
        PromptContextContribution(
            name="plugin_observations",
            content=lambda: engine.plugin_observations_provider(
                profile_user_id=request.profile_user_id,
                session_id=request.session_id,
                character_pack_id=request.character_pack_id,
            ),
            enabled=callable(getattr(engine, "plugin_observations_provider", None))
            and environment.prompt_profile.includes(PromptModule.EXTRA_CONTEXT),
        ),
        PromptContextContribution(name="character_automatic_context", content=visual.automatic_character_context),
        # Active outfit/emotion ids change far less often than conversation
        # history. Keep them in their own stable pre-history block: ordinary
        # turns reuse them, while a real outfit/resource change invalidates the
        # prefix once without hiding any current resource from the model.
        PromptContextContribution(
            name="character_resources",
            content=str(visual.persona_context.get("resource_context") or "").strip(),
            lifecycle=PromptContextLifecycle.STABLE,
        ),
        PromptContextContribution(
            name="turn_extra_context",
            content=extra_context if environment.prompt_profile.includes(PromptModule.EXTRA_CONTEXT) else "",
        ),
        PromptContextContribution(
            name="output_protocol_ephemeral",
            content=str((request.request_projection_state or {}).get("_ephemeral_output_protocol_snapshot") or "").strip(),
        ),
        PromptContextContribution(
            name="goal_snapshot_ephemeral",
            content=str((request.request_projection_state or {}).get("_ephemeral_goal_snapshot") or "").strip(),
        ),
    ]
    materialized_contexts = materialize_prompt_contexts(
        extra_context_contributions,
        event_timeline_authoritative=projection.event_timeline_authoritative,
    )
    extra_context_audit_sections = engine._build_extra_context_audit_sections(
        [(name, text) for name, text, _volatile in materialized_contexts.sections]
    )
    volatile_names = {name for name, _text, volatile in materialized_contexts.sections if volatile}
    stable_extra_context_sections = [
        section["text"]
        for section in extra_context_audit_sections
        if str(section.get("name") or "") not in volatile_names
    ]
    volatile_extra_context_sections = [
        section["text"] for section in extra_context_audit_sections if str(section.get("name") or "") in volatile_names
    ]
    merged_extra_context = "\n\n".join(stable_extra_context_sections)
    merged_volatile_extra_context = "\n\n".join(volatile_extra_context_sections)
    return ExtraContextSections(
        materialized=materialized_contexts,
        audit_sections=extra_context_audit_sections,
        stable=merged_extra_context,
        volatile=merged_volatile_extra_context,
    )


def _prepare_visual_resources(
    engine: Any,
    request: ContextRequest,
    environment: ContextEnvironment,
    visual: _VisualInputs,
) -> tuple[str, str, dict[str, Any]]:
    visual_defaults = (
        environment.resource_manifest.build_runtime_manifest()["defaults"]
        if environment.manifest
        else {
            "major": "default",
            "minor": "default",
            "background": "evening_classroom",
            "bgm": "",
            "outfit": "default",
            "emotion": "normal",
        }
    )
    if environment.resource_manifest and visual.current_visual_context_payload:
        try:
            current_visual_defaults = environment.resource_manifest.normalize_visual_output(
                json.loads(json.dumps(visual.current_visual_context_payload)),
            )
            visual_defaults = dict(visual_defaults)
            if environment.desktop_pet_character_only:
                visual_defaults["outfit"] = str(
                    current_visual_defaults.get("character", {}).get("outfit") or visual_defaults["outfit"]
                )
                visual_defaults["emotion"] = str(current_visual_defaults.get("emotion") or visual_defaults["emotion"])
            else:
                current_scene = (
                    current_visual_defaults.get("scene") if isinstance(current_visual_defaults, dict) else {}
                )
                current_character = (
                    current_visual_defaults.get("character") if isinstance(current_visual_defaults, dict) else {}
                )
                if isinstance(current_scene, dict):
                    visual_defaults["major"] = str(current_scene.get("major") or visual_defaults["major"])
                    visual_defaults["minor"] = str(current_scene.get("minor") or visual_defaults["minor"])
                    visual_defaults["background"] = str(
                        current_scene.get("background") or visual_defaults["background"]
                    )
                    visual_defaults["bgm"] = str(current_scene.get("bgm") or visual_defaults["bgm"])
                if isinstance(current_character, dict):
                    visual_defaults["outfit"] = str(current_character.get("outfit") or visual_defaults["outfit"])
                visual_defaults["emotion"] = str(current_visual_defaults.get("emotion") or visual_defaults["emotion"])
        except Exception as exc:
            logger.warning("current visual defaults failed: %s", exc)
    if environment.client_context.effective_mode == ClientMode.QQ_TEXT:
        resource_context = "" if environment.resource_manifest else "当前角色包没有可用的表情图片清单。"
    elif environment.desktop_pet_character_only and str(visual.persona_context.get("resource_context") or "").strip():
        resource_context = ""
    else:
        resource_context = (
            (
                environment.resource_manifest.build_character_catalog_prompt_context()
                if environment.desktop_pet_character_only
                else environment.resource_manifest.build_prompt_context()
            )
            if environment.resource_manifest and environment.prompt_profile.includes(PromptModule.RESOURCE_MANIFEST)
            else "当前没有额外的视觉资源。"
        )
    current_visual_context = (
        engine._build_current_visual_context(
            session_id=request.session_id,
            current_visual_payload=request.current_visual_payload,
            visual_payload=visual.current_visual_context_payload,
            character_only=environment.desktop_pet_character_only,
            resource_manifest=environment.resource_manifest,
        )
        if environment.prompt_profile.includes(PromptModule.CURRENT_VISUAL_STATE)
        else ""
    )
    if visual.visual_observation_sections:
        current_visual_context = "\n\n".join(
            part for part in [current_visual_context, *visual.visual_observation_sections] if part
        )
    return resource_context, current_visual_context, visual_defaults


def _declared_activity_context_lifecycle(service: Any) -> PromptContextLifecycle:
    """Read a producer lifecycle declaration without feature-specific rules."""

    resolver = getattr(service, "activity_prompt_context_lifecycle", None)
    if not callable(resolver):
        return PromptContextLifecycle.TURN
    try:
        return PromptContextLifecycle.coerce(resolver())
    except Exception as exc:
        logger.warning("prompt context lifecycle declaration failed: %s", exc)
        return PromptContextLifecycle.TURN



class ContextMaterialsMixin:
    def _build_turn_extra_user_context(
        self,
        payload: dict[str, Any] | None,
        client_context: ClientProtocolContext | None,
        *,
        music_context=None,
    ) -> str:
        return build_turn_extra_user_context(
            payload,
            client_context,
            music_context=music_context,
        )

    def _merge_extra_user_context(self, *parts: Any) -> str:
        return merge_extra_user_context(*parts)

    def _build_desktop_context_prompt(
        self,
        desktop_context: Any,
        client_context: ClientProtocolContext | None,
    ) -> str:
        return build_desktop_context_prompt(desktop_context, client_context)

    def _sanitize_desktop_context_text(self, value: Any, limit: int) -> str:
        return sanitize_desktop_context_text(value, limit)

    @staticmethod
    def _build_extra_context_audit_sections(candidates: list[tuple[str, Any]]) -> list[dict[str, str]]:
        sections: list[dict[str, str]] = []
        for name, text in candidates:
            rendered_name = str(name or "").strip()
            rendered_text = str(text or "").strip()
            if rendered_name and rendered_text:
                sections.append({"name": rendered_name, "text": rendered_text})
        return sections
