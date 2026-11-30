"""Map the existing environment, saved model profile and runtime field layouts."""
from __future__ import annotations

from typing import Any
from services.llm_client import normalize_api_protocol
from ..values import normalize_reasoning_effort, normalize_thinking_mode
from .contracts import ModelServiceSettings, SubagentModelSettings, DEFAULT_TIMEOUT_SECONDS
from .providers import infer_provider_id


def effective_settings_from_config(config_module: Any) -> ModelServiceSettings:
    base_url = str(getattr(config_module, "CHAT_BASE_URL", "") or "").strip()
    protocol = normalize_api_protocol(
        protocol=str(getattr(config_module, "CHAT_API_PROTOCOL", "auto") or "auto"),
        base_url=base_url,
    )
    provider_id = infer_provider_id(protocol=protocol, base_url=base_url)
    vision_model = str(getattr(config_module, "VISION_MODEL_NAME", "") or "").strip()
    api_key = str(getattr(config_module, "CHAT_API_KEY", "") or "").strip()
    chat_model = str(getattr(config_module, "CHAT_MODEL_NAME", "") or "").strip()
    chat_reasoning_effort = normalize_reasoning_effort(
        getattr(config_module, "LLM_CHAT_REASONING_EFFORT", "")
    )
    chat_max_output_tokens = max(
        0,
        int(getattr(config_module, "LLM_CHAT_MAX_OUTPUT_TOKENS", 0) or 0),
    )
    chat_request_timeout = max(
        5,
        min(
            600,
            int(
                round(
                    float(
                        getattr(config_module, "LLM_CHAT_REQUEST_TIMEOUT", DEFAULT_TIMEOUT_SECONDS)
                        or DEFAULT_TIMEOUT_SECONDS
                    )
                )
            ),
        ),
    )
    return ModelServiceSettings(
        provider_id=provider_id,
        protocol=protocol,
        base_url=base_url,
        api_key=api_key,
        chat_model=chat_model,
        use_for_vision=bool(getattr(config_module, "VISION_ENABLED", True) and vision_model),
        use_for_image_generation=bool(getattr(config_module, "IMAGE_GENERATION_ENABLED", False)),
        image_generation_api_key=str(getattr(config_module, "IMAGE_GENERATION_API_KEY", "") or "").strip(),
        image_generation_base_url=str(getattr(config_module, "IMAGE_GENERATION_BASE_URL", "") or "").strip(),
        image_generation_model=str(
            getattr(config_module, "IMAGE_GENERATION_MODEL", "gpt-image-2") or "gpt-image-2"
        ).strip(),
        vision_model=vision_model,
        vision_api_key=str(getattr(config_module, "VISION_API_KEY", "") or "").strip(),
        vision_base_url=str(getattr(config_module, "VISION_BASE_URL", "") or "").strip(),
        vision_api_protocol=str(getattr(config_module, "VISION_API_PROTOCOL", "") or "").strip(),
        standalone_vision=_vision_route_is_separate(config_module, prefix_style=True),
        timeout_seconds=chat_request_timeout,
        chat_thinking_mode=normalize_thinking_mode(getattr(config_module, "LLM_THINKING_MODE", "")),
        chat_reasoning_effort=chat_reasoning_effort,
        chat_max_output_tokens=chat_max_output_tokens,
        subagent=SubagentModelSettings(
            mode="inherit",
            provider_id=provider_id,
            protocol=protocol,
            base_url=base_url,
            api_key=api_key,
            model=chat_model,
            thinking_mode="",
            reasoning_effort=chat_reasoning_effort,
            max_output_tokens=chat_max_output_tokens,
            timeout_seconds=chat_request_timeout,
        ),
    )


def effective_settings_from_runtime_settings(settings: Any) -> ModelServiceSettings:
    base_url = str(getattr(settings, "chat_base_url", "") or "").strip()
    protocol = normalize_api_protocol(
        protocol=str(getattr(settings, "chat_api_protocol", "auto") or "auto"),
        base_url=base_url,
    )
    provider_id = infer_provider_id(protocol=protocol, base_url=base_url)
    api_key = str(getattr(settings, "chat_api_key", "") or "").strip()
    chat_model = str(getattr(settings, "chat_model_name", "") or "").strip()
    vision_model = str(getattr(settings, "vision_model_name", "") or "").strip()
    timeout_seconds = max(
        5,
        min(
            600,
            int(
                round(
                    float(
                        getattr(settings, "chat_request_timeout", DEFAULT_TIMEOUT_SECONDS)
                        or DEFAULT_TIMEOUT_SECONDS
                    )
                )
            ),
        ),
    )
    chat_reasoning_effort = normalize_reasoning_effort(
        getattr(settings, "llm_chat_reasoning_effort", "")
    )
    chat_max_output_tokens = max(
        0,
        int(getattr(settings, "llm_chat_max_output_tokens", 0) or 0),
    )
    return ModelServiceSettings(
        provider_id=provider_id,
        protocol=protocol,
        base_url=base_url,
        api_key=api_key,
        chat_model=chat_model,
        use_for_vision=bool(
            getattr(settings, "vision_enabled", True)
            and getattr(settings, "vision_api_key", "")
            and getattr(settings, "vision_base_url", "")
            and vision_model
        ),
        use_for_image_generation=bool(getattr(settings, "image_generation_enabled", False)),
        image_generation_api_key=str(getattr(settings, "image_generation_api_key", "") or "").strip(),
        image_generation_base_url=str(getattr(settings, "image_generation_base_url", "") or "").strip(),
        image_generation_model=str(
            getattr(settings, "image_generation_model", "gpt-image-2") or "gpt-image-2"
        ).strip(),
        vision_model=vision_model,
        vision_api_key=str(getattr(settings, "vision_api_key", "") or "").strip(),
        vision_base_url=str(getattr(settings, "vision_base_url", "") or "").strip(),
        vision_api_protocol=str(getattr(settings, "vision_api_protocol", "") or "").strip(),
        standalone_vision=_vision_route_is_separate(settings),
        timeout_seconds=timeout_seconds,
        chat_thinking_mode=normalize_thinking_mode(getattr(settings, "llm_thinking_mode", "")),
        chat_reasoning_effort=chat_reasoning_effort,
        chat_max_output_tokens=chat_max_output_tokens,
        subagent=SubagentModelSettings(
            mode="inherit",
            provider_id=provider_id,
            protocol=protocol,
            base_url=base_url,
            api_key=api_key,
            model=chat_model,
            thinking_mode="",
            reasoning_effort=chat_reasoning_effort,
            max_output_tokens=chat_max_output_tokens,
            timeout_seconds=timeout_seconds,
        ),
    )


def _vision_route_is_separate(settings: Any, *, prefix_style: bool = False) -> bool:
    def value(role: str, field: str) -> str:
        name = f"{role}_{field}".upper() if prefix_style else f"{role}_{field}".lower()
        return str(getattr(settings, name, "") or "").strip().rstrip("/")
    return bool(value("vision", "base_url")) and any(
        value("vision", field) != value("chat", field)
        for field in ("base_url", "api_protocol", "api_key")
    )


def apply_model_service_settings(config_module: Any, settings: ModelServiceSettings) -> None:
    for prefix in ("TEXT", "AUX", "CHAT"):
        setattr(config_module, f"{prefix}_API_KEY", settings.api_key)
        setattr(config_module, f"{prefix}_BASE_URL", settings.base_url)
        setattr(config_module, f"{prefix}_MODEL_NAME", settings.chat_model)
        setattr(config_module, f"{prefix}_API_PROTOCOL", settings.protocol)
    setattr(config_module, "LLM_CHAT_REASONING_EFFORT", settings.chat_reasoning_effort)
    setattr(config_module, "LLM_CHAT_REQUEST_TIMEOUT", float(settings.timeout_seconds))
    if settings.chat_thinking_mode:
        setattr(config_module, "LLM_THINKING_MODE", settings.chat_thinking_mode)
    setattr(config_module, "LLM_CHAT_MAX_OUTPUT_TOKENS", settings.chat_max_output_tokens)
    setattr(config_module, "IMAGE_GENERATION_ENABLED", settings.use_for_image_generation)
    setattr(config_module, "IMAGE_GENERATION_API_KEY", settings.image_generation_api_key)
    setattr(config_module, "IMAGE_GENERATION_BASE_URL", settings.image_generation_base_url)
    setattr(config_module, "IMAGE_GENERATION_MODEL", settings.image_generation_model)

    setattr(config_module, "VISION_ENABLED", settings.use_for_vision)
    if settings.use_for_vision:
        if settings.uses_standalone_vision:
            # 独立视觉 provider：chat 与 vision 走不同服务商时，
            # 视觉路由使用自己的 key/base_url/protocol，不再复用 chat。
            setattr(config_module, "VISION_API_KEY", settings.vision_api_key)
            setattr(config_module, "VISION_BASE_URL", settings.vision_base_url)
            setattr(config_module, "VISION_MODEL_NAME", settings.vision_model)
            setattr(config_module, "VISION_API_PROTOCOL", settings.vision_api_protocol or settings.protocol)
        else:
            setattr(config_module, "VISION_API_KEY", settings.api_key)
            setattr(config_module, "VISION_BASE_URL", settings.base_url)
            setattr(config_module, "VISION_MODEL_NAME", settings.vision_model or settings.chat_model)
            setattr(config_module, "VISION_API_PROTOCOL", settings.protocol)
    else:
        # The visible model-service settings own the runtime VISION_* route.
        # Leaving previous values in place silently keeps an old provider alive
        # (for example a stale DashScope key) even though the UI says vision is off.
        setattr(config_module, "VISION_API_KEY", "")
        setattr(config_module, "VISION_BASE_URL", "")
        setattr(config_module, "VISION_MODEL_NAME", "")
        setattr(config_module, "VISION_API_PROTOCOL", settings.protocol)
