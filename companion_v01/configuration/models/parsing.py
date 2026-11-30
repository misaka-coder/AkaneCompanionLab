"""Parse and validate model profiles using the existing field and credential rules."""
from __future__ import annotations

from typing import Any
from services.gemini_native_client import gemini_thinking_config
from ..values import normalize_reasoning_effort, normalize_thinking_mode
from .contracts import ModelServiceSettings, SubagentModelSettings, DEFAULT_TIMEOUT_SECONDS
from .providers import PRESET_BY_ID, normalize_provider_model_id, _normalize_configured_base_url, normalize_model_connection, same_credential_endpoint


def settings_from_mapping(
    raw: dict[str, Any],
    *,
    existing_api_key: str = "",
    existing_image_generation_api_key: str = "",
    existing_vision_api_key: str = "",
    existing_subagent: SubagentModelSettings | None = None,
    require_model: bool = True,
    validate_primary: bool = True,
    validate_api_key_format: bool = True,
) -> ModelServiceSettings:
    provider_id = str(raw.get("providerId") or raw.get("provider_id") or "openai_compatible").strip()
    preset = PRESET_BY_ID.get(provider_id, PRESET_BY_ID["openai_compatible"])
    connection = normalize_model_connection(provider_id=provider_id,
        protocol=str(raw.get("protocol") or preset.protocol),
        base_url=str(raw.get("baseUrl") or raw.get("base_url") or preset.base_url))
    protocol, base_url = connection.protocol, connection.base_url
    api_key = str(raw.get("apiKey") or raw.get("api_key") or "").strip()
    if not api_key and not bool(raw.get("clearApiKey") or raw.get("clear_api_key")):
        api_key = str(existing_api_key or "").strip()
    chat_model = str(raw.get("chatModel") or raw.get("chat_model") or raw.get("model") or "").strip()
    use_for_vision = _bool_value(
        raw.get("useForVision", raw.get("use_for_vision")),
        True,
    )
    use_for_image_generation = _bool_value(
        raw.get("useForImageGeneration", raw.get("use_for_image_generation")),
        False,
    )
    image_generation_api_key = str(
        raw.get("imageGenerationApiKey") or raw.get("image_generation_api_key") or ""
    ).strip()
    if not image_generation_api_key and not bool(
        raw.get("clearImageGenerationApiKey") or raw.get("clear_image_generation_api_key")
    ):
        image_generation_api_key = str(existing_image_generation_api_key or "").strip()
    image_generation_base_url = _normalize_configured_base_url(
        str(
            raw.get("imageGenerationBaseUrl")
            or raw.get("image_generation_base_url")
            or base_url
        ),
        protocol="openai",
    )
    image_generation_model = str(
        raw.get("imageGenerationModel")
        or raw.get("image_generation_model")
        or "gpt-image-2"
    ).strip() or "gpt-image-2"
    vision_model = str(raw.get("visionModel") or raw.get("vision_model") or "").strip()
    vision_api_key = str(
        raw.get("visionApiKey") or raw.get("vision_api_key") or ""
    ).strip()
    if not vision_api_key and not bool(
        raw.get("clearVisionApiKey") or raw.get("clear_vision_api_key")
    ):
        vision_api_key = str(existing_vision_api_key or "").strip()
    vision_connection = normalize_model_connection(
        protocol=str(raw.get("visionApiProtocol") or raw.get("vision_api_protocol") or ""),
        base_url=str(raw.get("visionBaseUrl") or raw.get("vision_base_url") or ""))
    vision_api_protocol, vision_base_url = vision_connection.protocol, vision_connection.base_url
    timeout_seconds = _bounded_int(
        raw.get("timeoutSeconds", raw.get("timeout_seconds")),
        default=DEFAULT_TIMEOUT_SECONDS,
        minimum=5,
        maximum=600,
    )
    raw_chat_thinking_mode = str(raw.get("chatThinkingMode", raw.get("chat_thinking_mode", "")) or "").strip()
    chat_thinking_mode = normalize_thinking_mode(raw_chat_thinking_mode)
    if raw_chat_thinking_mode and not chat_thinking_mode:
        raise ValueError("model_service_chat_thinking_mode_invalid")
    raw_chat_reasoning_effort = str(
        raw.get("chatReasoningEffort", raw.get("chat_reasoning_effort", "")) or ""
    ).strip()
    chat_reasoning_effort = normalize_reasoning_effort(raw_chat_reasoning_effort)
    if raw_chat_reasoning_effort and not chat_reasoning_effort:
        raise ValueError("model_service_chat_reasoning_effort_invalid")
    chat_max_output_tokens = _bounded_int(
        raw.get("chatMaxOutputTokens", raw.get("chat_max_output_tokens")),
        default=0,
        minimum=0,
        maximum=131072,
    )

    subagent_raw = raw.get("subagent")
    if subagent_raw is None:
        if existing_subagent is not None:
            if existing_subagent.mode == "shared_service":
                subagent_settings = SubagentModelSettings(
                    mode="shared_service",
                    provider_id=provider_id if provider_id in PRESET_BY_ID else "openai_compatible",
                    protocol=protocol,
                    base_url=base_url,
                    api_key=api_key,
                    model=existing_subagent.model,
                    thinking_mode=existing_subagent.thinking_mode,
                    reasoning_effort=existing_subagent.reasoning_effort,
                    max_output_tokens=existing_subagent.max_output_tokens,
                    timeout_seconds=existing_subagent.timeout_seconds,
                )
            elif existing_subagent.mode == "inherit":
                subagent_settings = SubagentModelSettings(
                    mode="inherit",
                    provider_id=provider_id if provider_id in PRESET_BY_ID else "openai_compatible",
                    protocol=protocol,
                    base_url=base_url,
                    api_key=api_key,
                    model=chat_model,
                    thinking_mode="",
                    reasoning_effort=chat_reasoning_effort,
                    max_output_tokens=chat_max_output_tokens,
                    timeout_seconds=timeout_seconds,
                )
            else:
                subagent_settings = existing_subagent
        else:
            subagent_settings = SubagentModelSettings(
                mode="inherit",
                provider_id=provider_id if provider_id in PRESET_BY_ID else "openai_compatible",
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
                model=chat_model,
                thinking_mode="",
                reasoning_effort=chat_reasoning_effort,
                max_output_tokens=chat_max_output_tokens,
                timeout_seconds=timeout_seconds,
            )
    elif isinstance(subagent_raw, dict):
        raw_sub_mode = str(
            subagent_raw.get("mode") or (existing_subagent.mode if existing_subagent else "inherit")
        ).strip().lower()
        subagent_mode = raw_sub_mode if raw_sub_mode in {"inherit", "shared_service", "independent"} else "inherit"

        raw_sub_thinking = str(subagent_raw.get("thinkingMode") or subagent_raw.get("thinking_mode") or "").strip()
        subagent_thinking_mode = normalize_thinking_mode(raw_sub_thinking)
        if raw_sub_thinking and not subagent_thinking_mode:
            raise ValueError("model_service_subagent_thinking_mode_invalid")

        raw_sub_reasoning = str(subagent_raw.get("reasoningEffort") or subagent_raw.get("reasoning_effort") or "").strip()
        subagent_reasoning_effort = normalize_reasoning_effort(raw_sub_reasoning)
        if raw_sub_reasoning and not subagent_reasoning_effort:
            raise ValueError("model_service_subagent_reasoning_effort_invalid")

        subagent_max_tokens = _bounded_int(
            subagent_raw.get("maxOutputTokens", subagent_raw.get("max_output_tokens")),
            default=0,
            minimum=0,
            maximum=131072,
        )
        subagent_timeout = _bounded_int(
            subagent_raw.get("timeoutSeconds", subagent_raw.get("timeout_seconds")),
            default=DEFAULT_TIMEOUT_SECONDS,
            minimum=5,
            maximum=600,
        )
        subagent_model = normalize_provider_model_id(
            subagent_raw.get("model") or subagent_raw.get("chat_model") or ""
        )

        resolved_main_provider = provider_id if provider_id in PRESET_BY_ID else "openai_compatible"
        if subagent_mode == "inherit":
            subagent_settings = SubagentModelSettings(
                mode="inherit",
                provider_id=resolved_main_provider,
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
                model=chat_model,
                thinking_mode="",
                reasoning_effort=chat_reasoning_effort,
                max_output_tokens=chat_max_output_tokens,
                timeout_seconds=timeout_seconds,
            )
        elif subagent_mode == "shared_service":
            subagent_settings = SubagentModelSettings(
                mode="shared_service",
                provider_id=resolved_main_provider,
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
                model=subagent_model,
                thinking_mode=subagent_thinking_mode,
                reasoning_effort=subagent_reasoning_effort,
                max_output_tokens=subagent_max_tokens,
                timeout_seconds=subagent_timeout,
            )
        else:
            sub_provider_id = str(
                subagent_raw.get("providerId") or subagent_raw.get("provider_id") or "openai_compatible"
            ).strip()
            if sub_provider_id not in PRESET_BY_ID:
                sub_provider_id = "openai_compatible"
            sub_preset = PRESET_BY_ID.get(sub_provider_id, PRESET_BY_ID["openai_compatible"])
            sub_raw_url = str(subagent_raw.get("baseUrl") or subagent_raw.get("base_url") or sub_preset.base_url)
            sub_connection = normalize_model_connection(provider_id=sub_provider_id,
                protocol=str(subagent_raw.get("protocol") or sub_preset.protocol),
                base_url=sub_raw_url)
            sub_protocol, sub_base_url = sub_connection.protocol, sub_connection.base_url
            sub_api_key = str(subagent_raw.get("apiKey") or subagent_raw.get("api_key") or "").strip()
            if not sub_api_key and not bool(subagent_raw.get("clearApiKey") or subagent_raw.get("clear_api_key")):
                if existing_subagent and existing_subagent.mode == "independent":
                    if same_credential_endpoint(sub_raw_url, sub_protocol,
                            existing_subagent.base_url, existing_subagent.protocol):
                        sub_api_key = existing_subagent.api_key

            subagent_settings = SubagentModelSettings(
                mode="independent",
                provider_id=sub_provider_id,
                protocol=sub_protocol,
                base_url=sub_base_url,
                api_key=sub_api_key,
                model=subagent_model,
                thinking_mode=subagent_thinking_mode,
                reasoning_effort=subagent_reasoning_effort,
                max_output_tokens=subagent_max_tokens,
                timeout_seconds=subagent_timeout,
            )
    else:
        subagent_settings = SubagentModelSettings(mode="inherit")

    settings = ModelServiceSettings(
        provider_id=provider_id if provider_id in PRESET_BY_ID else "openai_compatible",
        protocol=protocol,
        base_url=base_url,
        api_key=api_key,
        chat_model=chat_model,
        use_for_vision=use_for_vision,
        use_for_image_generation=use_for_image_generation,
        image_generation_api_key=image_generation_api_key,
        image_generation_base_url=image_generation_base_url,
        image_generation_model=image_generation_model,
        vision_model=vision_model,
        vision_api_key=vision_api_key,
        vision_base_url=vision_base_url,
        vision_api_protocol=vision_api_protocol,
        standalone_vision=(
            _bool_value(raw.get("standaloneVision", raw.get("standalone_vision")), False)
            if raw.get("standaloneVision", raw.get("standalone_vision")) is not None else None
        ),
        timeout_seconds=timeout_seconds,
        chat_thinking_mode=chat_thinking_mode,
        chat_reasoning_effort=chat_reasoning_effort,
        chat_max_output_tokens=chat_max_output_tokens,
        subagent=subagent_settings,
    )
    if validate_primary:
        validate_model_service_settings(settings, require_model=require_model,
                                        validate_api_key_format=validate_api_key_format)
    return settings


def validate_model_service_settings(
    settings: ModelServiceSettings,
    *,
    require_model: bool = True,
    validate_api_key_format: bool = True,
) -> None:
    if settings.protocol not in {"openai", "responses", "anthropic", "gemini", "ollama"}:
        raise ValueError("model_service_protocol_invalid")
    if not settings.base_url.startswith(("http://", "https://")):
        raise ValueError("model_service_base_url_invalid")
    if settings.protocol != "ollama" and not settings.api_key:
        raise ValueError("model_service_api_key_missing")
    if validate_api_key_format:
        if not settings.api_key.isascii():
            raise ValueError("model_service_api_key_non_ascii")
        if any(char.isspace() or not char.isprintable() for char in settings.api_key):
            raise ValueError("model_service_api_key_invalid_characters")
    if require_model and not settings.chat_model:
        raise ValueError("model_service_model_missing")
    if settings.protocol == "gemini" and settings.chat_model:
        gemini_thinking_config(settings.chat_model, settings.chat_reasoning_effort)


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _bool_value(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True
    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False
    return default
