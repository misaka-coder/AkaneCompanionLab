"""Petdesk audio protocol adaptation over existing shared services."""
from __future__ import annotations

import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote

from companion_v01.voice.tts.providers import (
    GPT_SOVITS_PROVIDER_ID,
    _safe_tts_reason,
    resolve_tts_runtime_provider as _resolve_tts_runtime_provider,
    synthesize_tts_resolution,
    tts_resolution_failure,
)

from .contracts import (
    _looks_like_url,
    _normalize_route_prefix,
    clean_text,
    is_safe_petdesk_handle,
)

def add_petdesk_audio_resource(
    runtime_manifest: dict[str, Any],
    *,
    audio_handle: str,
    url: str,
    source: str = "akane_tts",
    route_prefix: str = "",
) -> bool:
    if not is_safe_petdesk_handle(audio_handle):
        return False
    normalized_url = normalize_petdesk_audio_url(url, route_prefix=route_prefix)
    if not normalized_url:
        return False

    audio_bucket = runtime_manifest.get("audio")
    if not isinstance(audio_bucket, dict):
        audio_bucket = {}
        runtime_manifest["audio"] = audio_bucket
    audio_bucket[audio_handle] = {
        "kind": "audio",
        "handle": audio_handle,
        "url": normalized_url,
        "source": clean_text(source) or "akane_tts",
    }

    metadata = runtime_manifest.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        runtime_manifest["metadata"] = metadata
    metadata["audioCount"] = len(audio_bucket)
    return True


def attach_petdesk_tts_audio(envelope: dict[str, Any], *, audio_handle: str) -> bool:
    if not is_safe_petdesk_handle(audio_handle):
        return False
    envelope["audio"] = {
        "tts": {
            "enabled": True,
            "audioHandle": audio_handle,
        }
    }
    return True


def normalize_petdesk_audio_url(raw_value: Any, *, route_prefix: str = "") -> str:
    value = clean_text(raw_value).replace("\\", "/")
    if not value or _looks_like_url(value) or re.match(r"^[A-Za-z]:", value):
        return ""
    if "?" in value or "#" in value or value.startswith("//"):
        return ""
    expected_prefix = f"{_normalize_route_prefix(route_prefix)}/audio/"
    if not value.startswith(expected_prefix):
        return ""
    path = value.lstrip("/")
    segments = path.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        return ""
    return "/" + "/".join(quote(segment, safe="-._~%") for segment in segments)


@dataclass(frozen=True)
class _PetdeskSynthesizedAudio:
    audio: bytes
    media_type: str


@dataclass(frozen=True)
class _PetdeskAudioItem:
    audio: bytes
    media_type: str
    created_at: float
    expires_at: float


class _PetdeskAudioRegistry:
    def __init__(self, *, ttl_seconds: int, max_items: int, route_prefix: str = "") -> None:
        self._ttl_seconds = ttl_seconds
        self._max_items = max_items
        self._route_prefix = "/" + str(route_prefix or "").strip("/") if str(route_prefix or "").strip("/") else ""
        self._items: dict[str, _PetdeskAudioItem] = {}
        self._lock = threading.Lock()

    def put(self, audio: bytes, *, media_type: str) -> tuple[str, str]:
        now = time.time()
        token = secrets.token_hex(16)
        item = _PetdeskAudioItem(
            audio=bytes(audio),
            media_type=_safe_audio_media_type(media_type),
            created_at=now,
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._prune_locked(now)
            self._items[token] = item
            self._prune_locked(now)
        return f"akane/tts/{token}", f"{self._route_prefix}/audio/petdesk/{token}"

    def get(self, token: str) -> _PetdeskAudioItem | None:
        if not _safe_audio_token(token):
            return None
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            return self._items.get(token)

    def _prune_locked(self, now: float) -> None:
        expired = [token for token, item in self._items.items() if item.expires_at <= now]
        for token in expired:
            self._items.pop(token, None)
        while len(self._items) > self._max_items:
            oldest = min(self._items, key=lambda token: self._items[token].created_at)
            self._items.pop(oldest, None)


def _safe_audio_token(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(text) and len(text) == 32 and all(ch in "0123456789abcdef" for ch in text)


def _safe_audio_media_type(value: Any) -> str:
    text = str(value or "").split(";", 1)[0].strip().lower()
    if "/" not in text or any(ch in text for ch in "\r\n"):
        return "audio/mpeg"
    if not text.startswith("audio/"):
        return "audio/mpeg"
    return text[:80]


async def synthesize_petdesk_audio(
    *,
    engine: Any,
    observe: Callable[..., None],
    log_event: Callable[..., None],
    envelope: dict[str, Any],
    akane_payload: dict[str, Any],
) -> _PetdeskSynthesizedAudio | None:
    text = clean_text(envelope.get("speech"))
    if not text:
        return None
    started_at = time.perf_counter()
    payload = {
        "text": text,
        "real_user_id": clean_text(akane_payload.get("real_user_id")),
        "profile_user_id": clean_text(akane_payload.get("real_user_id")),
        "user_id": clean_text(akane_payload.get("user_id")),
        "session_id": clean_text(akane_payload.get("user_id")),
        "client_mode": "desktop_pet",
        "character_pack_id": clean_text(akane_payload.get("character_pack_id")),
    }
    visual = envelope.get("visual") if isinstance(envelope.get("visual"), dict) else {}
    emotion = clean_text(visual.get("emotion"))
    if emotion:
        payload["emotion"] = emotion

    resolution = _resolve_tts_runtime_provider(
        engine=engine,
        payload=payload,
    )

    failure = tts_resolution_failure(resolution)
    if failure:
        observe("pet_tts", started_at=started_at, ok=False)
        log_event("petdesk_tts_skipped", reason=failure)
        return None

    try:
        synthesized = await synthesize_tts_resolution(
            resolution=resolution,
            text=text,
            payload=payload,
            default_media_type="audio/wav" if resolution["activeProviderId"] == GPT_SOVITS_PROVIDER_ID else "audio/mpeg",
        )
        audio, media_type = synthesized.audio, synthesized.media_type
    except Exception as exc:
        observe("pet_tts", started_at=started_at, ok=False)
        log_event(
            "petdesk_tts_failed",
            reason=_safe_tts_reason(getattr(exc, "reason", "tts_synthesis_failed")),
            text_length=len(text),
        )
        return None

    observe("pet_tts", started_at=started_at, ok=True)
    return _PetdeskSynthesizedAudio(audio=audio, media_type=media_type)
