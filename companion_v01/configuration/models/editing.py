"""Preserve unedited model fields and resolve credentials for the edited connection."""

from __future__ import annotations

from typing import Any

from .contracts import ModelServiceSettings
from .providers import PRESET_BY_ID, same_credential_endpoint


def reusable_main_secret(payload: dict[str, Any], existing: ModelServiceSettings) -> str:
    """A blank key may reuse the secret only for the same normalized endpoint."""
    requested_provider_id = str(
        payload.get("providerId") or payload.get("provider_id") or existing.provider_id
    ).strip()
    template = PRESET_BY_ID.get(requested_provider_id, PRESET_BY_ID["openai_compatible"])
    raw_url = str(payload.get("baseUrl") or payload.get("base_url") or template.base_url)
    same_endpoint = same_credential_endpoint(raw_url,
        str(payload.get("protocol") or template.protocol), existing.base_url, existing.protocol)
    return existing.api_key if same_endpoint else ""


def reusable_vision_secret(payload: dict[str, Any], existing: ModelServiceSettings) -> str:
    """Resolve a blank vision key against the same normalized vision endpoint."""
    requested_url = (
        str(
            payload.get(
                "visionBaseUrl",
                payload.get("vision_base_url", existing.vision_base_url),
            )
            or ""
        )
        .strip()
        .rstrip("/")
    )
    requested_protocol = str(
        payload.get(
            "visionApiProtocol",
            payload.get("vision_api_protocol", existing.vision_api_protocol),
        )
        or ""
    ).strip()
    if not same_credential_endpoint(requested_url, requested_protocol,
            existing.vision_base_url, existing.vision_api_protocol):
        return ""
    return existing.vision_api_key


MODEL_EDIT_FIELDS = {
    "providerId": "provider_id",
    "protocol": "protocol",
    "baseUrl": "base_url",
    "chatModel": "chat_model",
    "chatThinkingMode": "chat_thinking_mode",
    "chatReasoningEffort": "chat_reasoning_effort",
    "chatMaxOutputTokens": "chat_max_output_tokens",
    "timeoutSeconds": "timeout_seconds",
    "useForVision": "use_for_vision",
    "visionModel": "vision_model",
    "visionBaseUrl": "vision_base_url",
    "visionApiProtocol": "vision_api_protocol",
    "standaloneVision": "standalone_vision",
}


def _preserve_unedited_fields(
    payload: dict[str, Any], existing: ModelServiceSettings
) -> None:
    # Partial edits keep the unedited fields of the selected configuration.
    for public, internal in MODEL_EDIT_FIELDS.items():
        if public not in payload and internal not in payload:
            if (
                public in {"protocol", "baseUrl"}
                and str(
                    payload.get(
                        "providerId", payload.get("provider_id", existing.provider_id)
                    )
                )
                != existing.provider_id
            ):
                continue
            payload[public] = getattr(existing, internal)
