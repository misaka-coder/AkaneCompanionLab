"""Resolve the original independent/shared test targets without changing saved settings."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..values import normalize_reasoning_effort, normalize_thinking_mode
from .contracts import ModelServiceSettings
from .editing import reusable_vision_secret
from .parsing import settings_from_mapping, validate_model_service_settings


def resolve_subagent_candidate_settings(
    settings: ModelServiceSettings,
    *,
    require_model: bool = True,
) -> ModelServiceSettings:
    sub = settings.subagent
    if sub.mode == "inherit":
        validate_model_service_settings(settings, require_model=require_model)
        return settings
    if sub.mode == "shared_service":
        candidate = ModelServiceSettings(
            provider_id=settings.provider_id,
            protocol=settings.protocol,
            base_url=settings.base_url,
            api_key=settings.api_key,
            chat_model=sub.model,
            timeout_seconds=sub.timeout_seconds,
            chat_thinking_mode=sub.thinking_mode,
            chat_reasoning_effort=sub.reasoning_effort,
            chat_max_output_tokens=sub.max_output_tokens,
        )
        validate_model_service_settings(candidate, require_model=require_model)
        return candidate
    candidate = ModelServiceSettings(
        provider_id=sub.provider_id,
        protocol=sub.protocol,
        base_url=sub.base_url,
        api_key=sub.api_key,
        chat_model=sub.model,
        timeout_seconds=sub.timeout_seconds,
        chat_thinking_mode=sub.thinking_mode,
        chat_reasoning_effort=sub.reasoning_effort,
        chat_max_output_tokens=sub.max_output_tokens,
    )
    validate_model_service_settings(candidate, require_model=require_model)
    return candidate


def resolve_vision_candidate_settings(
    settings: ModelServiceSettings,
    *,
    require_model: bool = True,
) -> ModelServiceSettings:
    if not settings.use_for_vision:
        raise ValueError("model_service_vision_disabled")
    separate = settings.uses_standalone_vision
    candidate = ModelServiceSettings(
        provider_id=settings.provider_id,
        protocol=settings.vision_api_protocol if separate else settings.protocol,
        base_url=settings.vision_base_url if separate else settings.base_url,
        api_key=settings.vision_api_key if separate else settings.api_key,
        chat_model=settings.vision_model or ("" if separate else settings.chat_model),
        timeout_seconds=settings.timeout_seconds,
        chat_thinking_mode="" if separate else settings.chat_thinking_mode,
        chat_reasoning_effort="" if separate else settings.chat_reasoning_effort,
    )
    validate_model_service_settings(candidate, require_model=require_model)
    return candidate


def prepare_model_probe_settings(
    *,
    payload: dict[str, Any],
    target: str,
    existing_settings: ModelServiceSettings,
    existing: str,
    require_model: bool,
) -> tuple[ModelServiceSettings, ModelServiceSettings]:
    """Resolve the saved-profile edit and selected probe target once."""
    settings = settings_from_mapping(
        payload,
        existing_api_key=existing,
        existing_vision_api_key=reusable_vision_secret(payload, existing_settings),
        existing_subagent=existing_settings.subagent,
        require_model=require_model if target not in {"subagent", "vision"} else False,
        validate_primary=target not in {"subagent", "vision"},
    )
    if target == "subagent":
        target_settings = resolve_subagent_candidate_settings(
            settings, require_model=require_model
        )
    elif target == "vision":
        target_settings = resolve_vision_candidate_settings(
            settings, require_model=require_model
        )
    else:
        target_settings = settings
    return settings, target_settings


def apply_probe_runtime_defaults(
    *,
    settings: ModelServiceSettings,
    target_settings: ModelServiceSettings,
    target: str,
    config_module: Any,
) -> ModelServiceSettings:
    """Apply the original inherited chat controls only to applicable probes."""
    if target not in {"subagent", "vision"} or (
        target == "subagent" and settings.subagent.mode == "inherit"
    ):
        target_settings = replace(
            target_settings,
            chat_thinking_mode=target_settings.chat_thinking_mode
            or normalize_thinking_mode(
                getattr(config_module, "LLM_THINKING_MODE", "disabled")
            )
            or "disabled",
            chat_reasoning_effort=target_settings.chat_reasoning_effort
            or normalize_reasoning_effort(
                getattr(config_module, "LLM_REASONING_EFFORT", "")
            ),
        )
    return target_settings
