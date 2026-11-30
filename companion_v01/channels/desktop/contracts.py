"""Desktop client protocol declarations and ordinary error payloads."""
from __future__ import annotations

from typing import Any


DESKTOP_PET_CONTRACT_VERSION = "desktop_pet.v0.1"

DESKTOP_PET_RESOURCE_CONTRACT_VERSION = "desktop_pet_resource.v0.1"

DESKTOP_PET_CLIENT_MODE = "desktop_pet"

DESKTOP_PET_DEFAULT_OUTFIT = "猫娘"

DESKTOP_PET_DEFAULT_EMOTION = "正常"

DESKTOP_PET_CAPABILITIES = (
    "speech_segments",
    "speech_units_v1",
    "desktop_context",
    "screen_vision",
    "tts",
    "audio_playback",
    "static_sprite",
    "resource_manifest",
    "sessions",
    "asr",
    "workspace_summary",
    "care_runtime",
)

DESKTOP_PET_ENDPOINTS = {
    "health": "/desktop-pet/health",
    "resource_manifest": "/resource-manifest",
    "think": "/think",
    "think_once": "/think_once",
    "tts": "/tts",
    "asr": "/asr",
    "workspace_summary": "/desktop-pet/workspace/summary",
    "care_snapshot": "/desktop-pet/care/snapshot",
    "care_action": "/desktop-pet/care/action",
    "music_lyrics": "/capabilities/music/lyrics",
}


def build_desktop_pet_error_payload(
    *,
    error: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "status": "error",
        "contract_version": DESKTOP_PET_CONTRACT_VERSION,
        "error": str(error or "unknown_error"),
        "message": str(message or "请求失败。"),
        "retryable": bool(retryable),
    }
    if details:
        payload["details"] = details
    return payload
