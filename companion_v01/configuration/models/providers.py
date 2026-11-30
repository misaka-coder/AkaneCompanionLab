"""Original provider presets and opaque model/endpoint identifiers."""
from __future__ import annotations

from typing import Any
from dataclasses import dataclass
from services.llm_client import normalize_api_protocol
from .contracts import ModelProviderPreset


PROVIDER_MODEL_ID_MAX_LENGTH = 180

PROVIDER_PRESETS: tuple[ModelProviderPreset, ...] = (
    ModelProviderPreset(
        id="pinai",
        label="PinAI Responses",
        protocol="responses",
        base_url="https://api.pinaic.com/v1",
        api_key_required=True,
        description="PinAI 的 OpenAI Responses API 兼容接口。",
    ),
    ModelProviderPreset(
        id="openai",
        label="OpenAI",
        protocol="openai",
        base_url="https://api.openai.com/v1",
        api_key_required=True,
        description="OpenAI 官方接口。",
    ),
    ModelProviderPreset(
        id="deepseek",
        label="DeepSeek",
        protocol="openai",
        base_url="https://api.deepseek.com/v1",
        api_key_required=True,
        description="DeepSeek 官方 OpenAI 兼容接口。",
    ),
    ModelProviderPreset(
        id="gemini",
        label="Google Gemini",
        protocol="gemini",
        base_url="https://generativelanguage.googleapis.com",
        api_key_required=True,
        description="Google AI Studio / Gemini 原生 generateContent 接口。",
    ),
    ModelProviderPreset(
        id="anthropic",
        label="Anthropic Claude",
        protocol="anthropic",
        base_url="https://api.anthropic.com",
        api_key_required=True,
        description="Anthropic 官方 Messages API。",
    ),
    ModelProviderPreset(
        id="ollama",
        label="Ollama 本地模型",
        protocol="ollama",
        base_url="http://127.0.0.1:11434",
        api_key_required=False,
        description="本机 Ollama 的 OpenAI 兼容接口。",
    ),
    ModelProviderPreset(
        id="openai_compatible",
        label="其他 OpenAI 兼容服务",
        protocol="openai",
        base_url="",
        api_key_required=True,
        description="中转站、自部署网关或其他兼容 /v1 的服务。",
    ),
)

PRESET_BY_ID = {preset.id: preset for preset in PROVIDER_PRESETS}


@dataclass(frozen=True, slots=True)
class ModelConnectionIdentity:
    """Configuration identity only: no credentials, model id or wire URL."""

    provider_id: str
    protocol: str
    base_url: str


def normalize_model_connection(*, provider_id: str = "", protocol: str = "", base_url: str = "") -> ModelConnectionIdentity:
    """Normalize the configuration identity, independently of credential reuse.

    Normalize only forms already accepted by configuration parsing. Do not
    merge hosts, providers or protocols in this identity. Credential reuse has
    its own same-endpoint comparison below.
    """
    normalized_protocol = normalize_api_protocol(protocol=protocol, base_url=base_url)
    return ModelConnectionIdentity(str(provider_id or "").strip(), normalized_protocol,
        _normalize_configured_base_url(base_url, protocol=normalized_protocol))


def same_credential_endpoint(
    base_url: str, protocol: str, existing_base_url: str, existing_protocol: str
) -> bool:
    """Retain a selected source's key on the same URL, not merely the same host.

    Environment fallbacks may still contain a full endpoint. An unchanged raw
    URL remains the same destination when the protocol label changes, even if
    that label changes how the parser normalizes a terminal path. Otherwise use
    only the equivalent endpoint forms already recognized by the parser.
    """
    requested = str(base_url or "").strip().rstrip("/")
    current = str(existing_base_url or "").strip().rstrip("/")
    if not requested or not current:
        return False
    return requested == current or (
        normalize_model_connection(protocol=protocol, base_url=requested).base_url
        == normalize_model_connection(protocol=existing_protocol, base_url=current).base_url
    )


def normalize_provider_model_id(value: Any) -> str:
    """Keep a provider model id exact while rejecting unsafe transport text.

    OpenAI-compatible gateways may prefix model ids with routing labels such
    as ``[group]`` or use non-ASCII provider names.  Those are opaque API
    identifiers, not local paths or shell tokens, so an ASCII-only allowlist
    incorrectly hides valid models and rewrites user choices.  Preserve any
    compact printable identifier and reject only empty, oversized, whitespace,
    or control-character values.
    """

    text = str(value or "").strip()
    text = text.strip("`'\"“”‘’")
    text = text.rstrip("。!！?？,，;；").strip()
    if not text or len(text) > PROVIDER_MODEL_ID_MAX_LENGTH:
        return ""
    if any(char.isspace() or not char.isprintable() for char in text):
        return ""
    return text


def provider_presets_payload() -> list[dict[str, Any]]:
    return [
        {
            "id": preset.id,
            "label": preset.label,
            "protocol": preset.protocol,
            "baseUrl": preset.base_url,
            "apiKeyRequired": preset.api_key_required,
            "description": preset.description,
        }
        for preset in PROVIDER_PRESETS
    ]


def infer_provider_id(*, protocol: str, base_url: str) -> str:
    lowered = str(base_url or "").lower()
    if protocol == "gemini":
        return "gemini"
    if "api.pinaic.com" in lowered:
        return "pinai"
    if protocol == "ollama" or "11434" in lowered:
        return "ollama"
    if protocol == "anthropic" or "anthropic.com" in lowered:
        return "anthropic"
    if "api.openai.com" in lowered:
        return "openai"
    if "api.deepseek.com" in lowered:
        return "deepseek"
    if "generativelanguage.googleapis.com" in lowered:
        return "gemini"
    return "openai_compatible"


def _normalize_configured_base_url(base_url: str, *, protocol: str) -> str:
    normalized = str(base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].rstrip("/")
    if protocol == "anthropic" and normalized.endswith("/v1/messages"):
        normalized = normalized[: -len("/messages")]
    return normalized
