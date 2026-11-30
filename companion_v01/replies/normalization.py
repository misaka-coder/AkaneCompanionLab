"""Normalize one model reply and bind the existing host output services."""

from __future__ import annotations

from typing import Any

from companion_v01.characters import persona_cards
from companion_v01.prompts.history import dialogue as dialogue_history
from companion_v01.replies import fields as reply_fields
from companion_v01.tools.protocol.invocation import (
    NATIVE_TOOL_CALL_FIELD,
    NATIVE_TOOL_CALLS_FIELD,
    TOOL_CAPABILITY_SELECTION_FIELD,
)

from companion_v01.channels.protocol import ClientCapability, ClientMode, ClientProtocolContext
from companion_v01.characters.profiles import PERSONA
from charpack_core.resource_manifest import ResourceManifest
from ..text_utils import normalize_text
from ..tools.contracts import ToolExecutionResult
from .client_projection import OutputAdapterRegistry
from .fields import normalize_code_snippet, normalize_speech_payload
from companion_v01.care.prompt import normalize_state_request


def _project_reply_surface(
    result: dict[str, Any] | None,
    *,
    client_context: ClientProtocolContext,
    allow_deliberate_silence: bool,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Project the provider result into this reply's display and speech surface.

    Returns the projected provider result, the mutable normalized copy, and
    whether the model chose silence rather than the text being missing.
    """
    raw_result = result if isinstance(result, dict) else {}
    from .utterances import project_speech_units

    raw_result = project_speech_units(raw_result)
    if client_context.has_capability(ClientCapability.SCENE_PRESENTATION):
        from ..scene.presentation.model_contract import normalize_scene_model_output

        raw_result = normalize_scene_model_output(raw_result)
    else:
        raw_result = {key: value for key, value in raw_result.items() if key != "beats"}
    normalized = dict(raw_result or {})
    normalized.pop("_notification_suppressed", None)  # Host-only delivery decision.
    explicit_silence = (
        (
            client_context.effective_mode == ClientMode.QQ_TEXT
            or allow_deliberate_silence
            or raw_result.get("utterances") == []
        )
        and "speech" in raw_result
        and isinstance(raw_result.get("speech"), str)
        and not str(raw_result.get("speech") or "").strip()
    )
    return raw_result, normalized, explicit_silence


def _apply_tool_decision(
    normalized: dict[str, Any],
    raw_result: dict[str, Any],
    *,
    allow_tool_call: bool,
    capability_selection: Any,
) -> None:
    """Keep only the native tool carriers this caller allows, without JSON projection."""
    normalized.pop("tool_call", None)
    native_tool_call = raw_result.get(NATIVE_TOOL_CALL_FIELD)
    native_tool_calls = raw_result.get(NATIVE_TOOL_CALLS_FIELD)
    if allow_tool_call and isinstance(native_tool_calls, list):
        normalized_calls = [dict(call) for call in native_tool_calls if isinstance(call, dict) and call]
        if normalized_calls:
            normalized[NATIVE_TOOL_CALLS_FIELD] = normalized_calls
        else:
            normalized.pop(NATIVE_TOOL_CALLS_FIELD, None)
    else:
        normalized.pop(NATIVE_TOOL_CALLS_FIELD, None)
    if allow_tool_call and isinstance(native_tool_call, dict) and native_tool_call:
        normalized[NATIVE_TOOL_CALL_FIELD] = dict(native_tool_call)
    else:
        normalized.pop(NATIVE_TOOL_CALL_FIELD, None)
    if capability_selection is not None and (
        normalized.get(NATIVE_TOOL_CALL_FIELD)
        or normalized.get(NATIVE_TOOL_CALLS_FIELD)
    ):
        normalized[TOOL_CAPABILITY_SELECTION_FIELD] = capability_selection
    else:
        normalized.pop(TOOL_CAPABILITY_SELECTION_FIELD, None)


def _apply_reply_status(
    normalized: dict[str, Any],
    *,
    debug_enabled: bool,
    visual_defaults: dict[str, Any],
) -> None:
    """Reasoning text plus the reply status and emotion defaults."""
    if debug_enabled:
        thought = str(normalized.get("thought") or "").strip()
        normalized["thought"] = thought or PERSONA.final_fallback_thought
    else:
        normalized.pop("thought", None)
    normalized.setdefault("status", "final")
    normalized.setdefault("emotion", visual_defaults["emotion"])


def _apply_display_and_silence(normalized: dict[str, Any], *, explicit_silence: bool) -> None:
    """Display text, speech segments, the silence marker and host-owned delivery fields."""
    normalized.pop("activity", None)
    # utterances retain paired text/say/style. Legacy speech and segments
    # are display-text projections for clients that still consume them.
    normalized.pop("speech_segments", None)
    speech, speech_segments = normalize_speech_payload(
        speech=normalized.get("speech"),
        fallback_to_default=not explicit_silence and not bool(
            normalized.get(NATIVE_TOOL_CALL_FIELD)
            or normalized.get(NATIVE_TOOL_CALLS_FIELD)
        ),
    )
    normalized["speech"] = speech
    normalized["speech_segments"] = speech_segments
    if explicit_silence:
        # This is a host-derived terminal fact, not a second provider protocol.
        # Missing/wrong-typed speech and damaged JSON never reach this marker.
        normalized["_deliberate_silence"] = True
    else:
        normalized.pop("_deliberate_silence", None)
    # Delivery belongs to the trusted ingress settings, including when older
    # assistant history causes a provider to repeat the retired field.
    normalized.pop("reply_medium", None)
    normalized.pop("delivery", None)


def _apply_scene_client_fields(normalized: dict[str, Any], *, client_context: ClientProtocolContext) -> None:
    """Code snippets only exist for the scene clients."""
    if client_context.effective_mode in (ClientMode.SCENE_STATIC, ClientMode.SCENE_LIVE2D):
        normalized["code_snippet"] = normalize_code_snippet(normalized.get("code_snippet"))
    else:
        normalized.pop("code_snippet", None)


def _apply_memory_fields(normalized: dict[str, Any], *, engine: Any) -> None:
    """Memory annotation and care state-request fields."""
    from companion_v01.memcore_integration.writes.metadata import normalize_memory_metadata

    normalized["memory_metadata"] = normalize_memory_metadata(engine, normalized.get("memory_metadata"))
    normalized.pop("memory_tags", None)
    normalized["state_request"] = normalize_state_request(normalized.get("state_request"))


def _apply_choice_fields(
    normalized: dict[str, Any],
    *,
    engine: Any,
    client_context: ClientProtocolContext,
) -> None:
    """Choices only exist for clients that declare the capability."""
    if client_context.has_capability(ClientCapability.CHOICES):
        normalized["choices"] = engine._normalize_choices(normalized.get("choices"))
    else:
        normalized.pop("choices", None)


def _apply_persona_fields(
    normalized: dict[str, Any],
    raw_result: dict[str, Any],
    *,
    engine: Any,
    profile_user_id: str,
    session_id: str,
) -> None:
    """The persona the model asked for, plus the currently active card."""
    persona_request_present = "persona" in raw_result
    persona_request_active = ""
    raw_persona = raw_result.get("persona")
    if isinstance(raw_persona, dict):
        persona_request_active = str(raw_persona.get("active") or "").strip()
    elif persona_request_present:
        persona_request_active = str(raw_persona or "").strip()
    persona_service = engine._get_persona_card_service()
    current_persona_id = (
        persona_service.get_active_id(profile_user_id=profile_user_id, session_id=session_id)
        if persona_service is not None and profile_user_id and session_id
        else ""
    )
    normalized["persona"] = {
        "active": persona_request_active if persona_request_present else current_persona_id,
    }
    normalized["_persona_request"] = {
        "present": bool(persona_request_present),
        "active": persona_request_active,
    }


def _apply_visual_defaults(
    normalized: dict[str, Any],
    *,
    client_context: ClientProtocolContext,
    visual_defaults: dict[str, Any],
) -> None:
    """Character and scene fields fall back to the host's current visual state."""
    if not isinstance(normalized.get("character"), dict):
        normalized["character"] = {"outfit": visual_defaults["outfit"]}
    normalized["character"].setdefault("outfit", visual_defaults["outfit"])
    if client_context.effective_mode == ClientMode.DESKTOP_PET:
        # Desktop pet outfit is controlled by the local tray setting. The model
        # may choose an emotion, but should not silently change outfit.
        normalized["character"]["outfit"] = visual_defaults["outfit"]
    if not isinstance(normalized.get("scene"), dict):
        normalized["scene"] = {
            "major": visual_defaults["major"],
            "minor": visual_defaults["minor"],
            "background": visual_defaults["background"],
            "bgm": visual_defaults["bgm"],
        }
    normalized["scene"].setdefault("major", visual_defaults["major"])
    normalized["scene"].setdefault("minor", visual_defaults["minor"])
    normalized["scene"].setdefault("background", visual_defaults["background"])
    normalized["scene"].setdefault("bgm", visual_defaults["bgm"])


def _apply_manifest_defaults(
    normalized: dict[str, Any],
    *,
    client_context: ClientProtocolContext,
    manifest_service: Any,
) -> dict[str, Any]:
    """Hand the reply to the resource manifest that this client actually uses."""
    if not manifest_service:
        return normalized
    if client_context.effective_mode == ClientMode.QQ_TEXT:
        normalize_emotion = getattr(manifest_service, "normalize_emotion_output", None)
        if callable(normalize_emotion):
            return normalize_emotion(normalized)
        return normalized
    return manifest_service.normalize_visual_output(normalized)


def normalize_reply_output(
    engine: Any,
    *,
    result: dict[str, Any] | None,
    visual_defaults: dict[str, Any],
    profile_user_id: str = "",
    session_id: str = "",
    allow_tool_call: bool,
    debug_enabled: bool,
    client_context: ClientProtocolContext | None = None,
    resource_manifest: Any = None,
    user_message: str = "",
    domain_profile_id: str = "",
    capability_selection: Any = None,
    allow_deliberate_silence: bool = False,
) -> dict[str, Any]:
    client_context = client_context or engine._resolve_client_protocol_context({})
    manifest_service = (
        resource_manifest
        if client_context.effective_mode == ClientMode.QQ_TEXT
        else resource_manifest or engine.resource_manifest
    )
    # 1. Provider result -> display/speech surface, plus the silence fact.
    raw_result, normalized, explicit_silence = _project_reply_surface(
        result,
        client_context=client_context,
        allow_deliberate_silence=allow_deliberate_silence,
    )
    # 2. The tool decision this caller allows, then the reply status defaults.
    _apply_tool_decision(
        normalized,
        raw_result,
        allow_tool_call=allow_tool_call,
        capability_selection=capability_selection,
    )
    _apply_reply_status(normalized, debug_enabled=debug_enabled, visual_defaults=visual_defaults)
    # 3. Display text, the silence marker and host-owned delivery fields.
    _apply_display_and_silence(normalized, explicit_silence=explicit_silence)
    # 4. Fields only some clients accept, then the memory and persona facts.
    _apply_scene_client_fields(normalized, client_context=client_context)
    _apply_memory_fields(normalized, engine=engine)
    _apply_choice_fields(normalized, engine=engine, client_context=client_context)
    _apply_persona_fields(
        normalized,
        raw_result,
        engine=engine,
        profile_user_id=profile_user_id,
        session_id=session_id,
    )
    # 5. Local visual defaults, then the manifest and adapter this client uses.
    _apply_visual_defaults(normalized, client_context=client_context, visual_defaults=visual_defaults)
    normalized = _apply_manifest_defaults(
        normalized,
        client_context=client_context,
        manifest_service=manifest_service,
    )
    normalized = engine._get_output_adapter_registry().normalize(normalized, client_context)
    return normalized



class ReplyContextMixin:
    def _get_output_adapter_registry(self) -> OutputAdapterRegistry:
        registry = getattr(self, "output_adapters", None)
        if registry is None:
            registry = OutputAdapterRegistry()
            self.output_adapters = registry
        return registry

    def _normalize_choices(self, value: Any) -> list[dict[str, str]]:
        if not isinstance(value, list):
            return []

        normalized: list[dict[str, str]] = []
        seen_texts: set[str] = set()
        for index, item in enumerate(value, start=1):
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("label") or "").strip()
                choice_id = str(item.get("id") or "").strip()
            else:
                text = str(item or "").strip()
                choice_id = ""

            if not text:
                continue
            dedupe_key = normalize_text(text).lower()
            if dedupe_key in seen_texts:
                continue
            seen_texts.add(dedupe_key)
            normalized.append(
                {
                    "id": choice_id or f"choice_{index}",
                    "text": text[:40],
                }
            )
            if len(normalized) >= 4:
                break
        return normalized



class ReplyFormattingMixin:
    def _normalize_model_output(
        self,
        *,
        result: dict[str, Any] | None,
        visual_defaults: dict[str, Any],
        profile_user_id: str = "",
        session_id: str = "",
        allow_tool_call: bool,
        debug_enabled: bool,
        client_context: ClientProtocolContext | None = None,
        resource_manifest: ResourceManifest | None = None,
        user_message: str = "",
        domain_profile_id: str = "",
        capability_selection: Any = None,
        allow_deliberate_silence: bool = False,
    ) -> dict[str, Any]:
        return normalize_reply_output(
            self,
            result=result,
            visual_defaults=visual_defaults,
            profile_user_id=profile_user_id,
            session_id=session_id,
            allow_tool_call=allow_tool_call,
            debug_enabled=debug_enabled,
            client_context=client_context,
            resource_manifest=resource_manifest,
            user_message=user_message,
            domain_profile_id=domain_profile_id,
            capability_selection=capability_selection,
            allow_deliberate_silence=allow_deliberate_silence,
        )

    def _normalize_speech_payload(
        self,
        *,
        speech: Any,
        fallback_to_default: bool = True,
    ) -> tuple[str, list[str]]:
        return reply_fields.normalize_speech_payload(
            speech=speech,
            fallback_to_default=fallback_to_default,
        )

    def _apply_persona_state_to_final_output(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        final_output: dict[str, Any],
        now_ts: int,
        source_id: str = "",
        tool_result: ToolExecutionResult | None = None,
    ) -> dict[str, Any]:
        return persona_cards.apply_persona_state_to_final_output(
            self,
            profile_user_id=profile_user_id,
            session_id=session_id,
            final_output=final_output,
            now_ts=now_ts,
            source_id=source_id,
            tool_result=tool_result,
        )

    def _normalize_code_snippet(self, value: Any) -> str:
        return reply_fields.normalize_code_snippet(value)

    def _normalize_activity_action(self, value: Any) -> dict[str, Any] | None:
        return reply_fields.normalize_activity_action(value)

    def _build_assistant_dialogue_turn(self, speech: Any, *, speaker_name: str | None = None) -> dict[str, str] | None:
        return dialogue_history.build_assistant_dialogue_turn(speech, speaker_name=speaker_name)

    def _build_dialogue_turns(
        self,
        *,
        preface_turn: dict[str, str] | list[dict[str, str]] | None,
        npc_turns: list[dict[str, Any]],
        final_speech: Any,
        final_speech_segments: Any = None,
        speaker_name: str | None = None,
    ) -> list[dict[str, str]]:
        return dialogue_history.build_dialogue_turns(
            preface_turn=preface_turn,
            npc_turns=npc_turns,
            final_speech=final_speech,
            final_speech_segments=final_speech_segments,
            speaker_name=speaker_name,
        )


class ReplyOutputMixin(ReplyContextMixin, ReplyFormattingMixin):
    """Shared reply formatting and existing client projection access."""
