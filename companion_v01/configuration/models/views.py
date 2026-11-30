"""Project the original public profile and redact provider error details."""
from __future__ import annotations

from typing import Any

from companion_v01.credential_redaction import redact_credentials

from .contracts import ModelServiceSettings
from .providers import provider_presets_payload


def public_model_service_snapshot(
    settings: ModelServiceSettings,
    *,
    source: str,
    load_status: str = "ok",
) -> dict[str, Any]:
    sub = settings.subagent
    has_subagent_api_key = bool(sub.api_key) if sub.mode == "independent" else False
    return {
        "ok": True,
        "status": "configured" if settings.configured else "missing_config",
        "loadStatus": load_status,
        "source": source,
        "providerId": settings.provider_id,
        "protocol": settings.protocol,
        "baseUrl": settings.base_url,
        "hasApiKey": bool(settings.api_key),
        "chatModel": settings.chat_model,
        "useForVision": settings.use_for_vision,
        "visionModel": settings.vision_model,
        "visionConfigured": settings.vision_configured,
        "standaloneVision": settings.uses_standalone_vision,
        "hasVisionApiKey": bool(settings.vision_api_key),
        "visionBaseUrl": settings.vision_base_url,
        "visionApiProtocol": settings.vision_api_protocol,
        "useForImageGeneration": settings.use_for_image_generation,
        "hasImageGenerationApiKey": bool(settings.image_generation_api_key),
        "imageGenerationBaseUrl": settings.image_generation_base_url,
        "imageGenerationModel": settings.image_generation_model,
        "timeoutSeconds": settings.timeout_seconds,
        "chatThinkingMode": settings.chat_thinking_mode,
        "chatReasoningEffort": settings.chat_reasoning_effort,
        "chatMaxOutputTokens": settings.chat_max_output_tokens,
        "subagent": {
            "mode": sub.mode,
            "providerId": sub.provider_id,
            "protocol": sub.protocol,
            "baseUrl": sub.base_url,
            "hasApiKey": has_subagent_api_key,
            "model": sub.model,
            "thinkingMode": sub.thinking_mode,
            "reasoningEffort": sub.reasoning_effort,
            "maxOutputTokens": sub.max_output_tokens,
            "timeoutSeconds": sub.timeout_seconds,
            "configured": sub.configured,
        },
        "providers": provider_presets_payload(),
    }


def redact_provider_error(error: Exception, *, api_key: str | Any = "") -> str:
    text = str(error or "").strip() or error.__class__.__name__
    if isinstance(error, ValueError):
        text = {
            "model_service_api_key_non_ascii": "API Key 包含中文或其他非 ASCII 字符，请重新粘贴服务商提供的完整密钥。",
            "model_service_api_key_invalid_characters": "API Key 包含空白或控制字符，请重新粘贴服务商提供的完整密钥。",
        }.get(text, text)
    return redact_credentials(text, known_secrets=api_key, replacement="<redacted>")[:600]
