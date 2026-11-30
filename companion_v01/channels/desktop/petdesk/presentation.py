"""Adapt shared replies to Petdesk display envelopes and SSE content."""
from __future__ import annotations

import copy
import json
from typing import Any

from .contracts import PETDESK_BRIDGE_VERSION, PET_DISPLAY_SCHEMA_VERSION, clean_text
from .resources import PetdeskResourceBundle, resolve_static_asset_handle


_ALLOWED_MOTIONS = {"idle", "thinking", "speaking", "interrupted", "local_reaction"}


def build_petdesk_display_envelope(
    frame: dict[str, Any] | None,
    *,
    bundle: PetdeskResourceBundle,
    resource_manifest: Any = None,
    turn_id: str = "",
    fallback_speech: str = "我在，petdesk runtime 已连接。",
) -> dict[str, Any]:
    source = frame if isinstance(frame, dict) else {}
    normalized = _normalize_frame_visual(source, resource_manifest=resource_manifest)
    character = normalized.get("character") if isinstance(normalized.get("character"), dict) else {}
    outfit = clean_text(character.get("outfit") or bundle.defaults.get("outfit") or "default") or "default"
    emotion = clean_text(normalized.get("emotion") or bundle.defaults.get("emotion") or "normal") or "normal"
    speech = clean_text(source.get("speech"))
    segments = normalize_speech_segments(source.get("speech_segments"), speech=speech)
    if not speech and segments:
        speech = "".join(segment["text"] for segment in segments)
    if not speech:
        speech = fallback_speech
        segments = [{"id": "seg_1", "text": fallback_speech}]
    elif not segments:
        segments = [{"id": "seg_1", "text": speech}]

    asset_handle = resolve_static_asset_handle(bundle, outfit=outfit, emotion=emotion)
    warnings: list[str] = []
    if not asset_handle:
        warnings.append("petdesk_static_asset_missing")

    envelope: dict[str, Any] = {
        "schemaVersion": PET_DISPLAY_SCHEMA_VERSION,
        "clientMode": "desktop",
        "speech": speech,
        "segments": segments,
        "visual": {
            "renderer": "static_portrait",
            "emotion": emotion,
            "outfit": outfit,
            "motion": resolve_motion(source, has_speech=bool(speech)),
        },
        "actions": [],
        "safety": {
            "status": "warning" if warnings else "ok",
            "warnings": warnings,
        },
        "metadata": {
            "source": "akane",
            "bridgeVersion": PETDESK_BRIDGE_VERSION,
            "characterPackId": bundle.character_pack_id,
        },
    }
    if turn_id:
        envelope["turnId"] = clean_text(turn_id)[:160]
    if asset_handle:
        envelope["visual"]["assetHandle"] = asset_handle

    status = clean_text(source.get("status"))
    if status:
        envelope["metadata"]["akaneStatus"] = status
    trace_id = clean_text(source.get("trace_id"))
    if trace_id:
        envelope["metadata"]["traceId"] = trace_id[:160]
    return envelope


def serialize_petdesk_sse(event: str, payload: Any) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


def normalize_speech_segments(value: Any, *, speech: str = "") -> list[dict[str, str]]:
    segments: list[dict[str, str]] = []
    if isinstance(value, list):
        for index, item in enumerate(value, start=1):
            if isinstance(item, dict):
                text = clean_text(item.get("text") or item.get("speech"))
                segment_id = clean_text(item.get("id")) or f"seg_{index}"
            else:
                text = clean_text(item)
                segment_id = f"seg_{index}"
            if text:
                segments.append({"id": segment_id[:160], "text": text[:20000]})
    if not segments and speech:
        segments.append({"id": "seg_1", "text": speech[:20000]})
    return segments[:80]


def resolve_motion(frame: dict[str, Any], *, has_speech: bool) -> str:
    candidates: list[Any] = [frame.get("motion")]
    for key in ("pet", "visual", "live2d"):
        section = frame.get(key)
        if isinstance(section, dict):
            candidates.append(section.get("motion"))
    for candidate in candidates:
        motion = clean_text(candidate)
        if motion in _ALLOWED_MOTIONS:
            return motion
    return "speaking" if has_speech else "idle"


def _normalize_frame_visual(frame: dict[str, Any], *, resource_manifest: Any = None) -> dict[str, Any]:
    normalized = copy.deepcopy(frame)
    normalizer = getattr(resource_manifest, "normalize_visual_output", None)
    if not callable(normalizer):
        return normalized
    try:
        return normalizer(normalized)
    except Exception:
        return normalized
