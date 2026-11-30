"""Normalize speech compatibility, code and activity fields."""
from __future__ import annotations

from typing import Any

from memcore import segment_speech

from companion_v01.characters.profiles import PERSONA


def normalize_speech_payload(
    *,
    speech: Any,
    fallback_to_default: bool = True,
) -> tuple[str, list[str]]:
    text = str(speech or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        if not fallback_to_default:
            return "", []
        text = PERSONA.final_fallback_speech
    return text, segment_speech(
        text,
        min_chars=1,
        max_chars=180,
        max_segments=None,
    )


def normalize_code_snippet(value: Any) -> str:
    text = str(value or "")
    if not text.strip():
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if normalized.startswith("```") and normalized.endswith("```"):
        lines = normalized.splitlines()
        if len(lines) >= 2:
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            normalized = "\n".join(lines).strip()
    return normalized[:4000]


def normalize_activity_action(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    action = str(value.get("action") or "").strip().lower()
    if action not in {"play", "pause", "resume", "stop", "previous", "next"}:
        return None
    target = str(value.get("target") or "current").strip()[:80] or "current"
    normalized: dict[str, Any] = {
        "action": action,
        "target": target,
    }
    source_id = str(value.get("source_id") or value.get("source") or value.get("handle") or "").strip()
    if source_id:
        normalized["source_id"] = source_id[:80]
    operation_id = str(value.get("operation_id") or value.get("operationId") or "").strip()
    if operation_id:
        normalized["operation_id"] = operation_id[:120]
    activity_type = str(value.get("type") or value.get("activity_type") or "").strip().lower()
    if activity_type in {"audio_playback", "vocal_performance"}:
        normalized["type"] = activity_type
    return normalized
