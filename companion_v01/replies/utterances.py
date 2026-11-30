"""Display/spoken-text adapter; memory and sentence segmentation stay generic.

One utterance owns a voice style, not a TTS request. Both streams use MemCore's
sentence parser. Only display text is projected into the legacy speech field.
"""
from __future__ import annotations

import re
from typing import Any

from memcore import segment_speech

from ..prompts.history.assistant import ARCHIVED_SAY

PROTOCOL = "speech_units_v1"
CONTINUOUS_VOICE_MAX_CHARS = 120


def _hidden_say(value: Any) -> bool:
    return isinstance(value, str) and value.strip() in (ARCHIVED_SAY, "[archived]")


def normalize_unit_emotion(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return value if len(value) <= 80 and not re.search(r"[\x00-\x1f\x7f]", value) else ""


def _emotion_metadata(value: Any) -> dict[str, str]:
    emotion = normalize_unit_emotion(value)
    return {"emotion": emotion} if emotion else {}


def continuous_voice_chunks(text: str) -> list[str]:
    """Bound synthesis length while keeping neighbouring sentences together."""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    if len(text) <= CONTINUOUS_VOICE_MAX_CHARS:
        return [text]
    chunks, current = [], ""
    for sentence in segment_speech(text, min_chars=1, max_chars=CONTINUOUS_VOICE_MAX_CHARS, max_segments=None):
        # Protected quotes may exceed the segmenter's soft limit. The synthesis
        # limit still applies, without dropping their remaining text.
        for start in range(0, len(sentence), CONTINUOUS_VOICE_MAX_CHARS):
            piece = sentence[start:start + CONTINUOUS_VOICE_MAX_CHARS]
            if current and len(current) + len(piece) > CONTINUOUS_VOICE_MAX_CHARS:
                chunks.append(current)
                current = ""
            current += piece
    if current:
        chunks.append(current)
    return chunks


def normalize_utterances(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    units = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        # Missing say is deliberately silent. Never guess a translation or read
        # stage directions through a voice configured for another language.
        say = item.get("say")
        style = item.get("style") if isinstance(item.get("style"), str) else ""
        style = style.strip()
        unit: dict[str, Any] = {
            "text": item["text"],
            "say": say if isinstance(say, str) else None,
            "style": style if len(style) <= 120 and not re.search(r"[\x00-\x1f\x7f]", style) else "",
            **_emotion_metadata(item.get("emotion")),
        }
        raw_attrs = item.get("attrs")
        if isinstance(raw_attrs, dict) and raw_attrs:
            unit["attrs"] = {str(k): str(v) for k, v in raw_attrs.items() if isinstance(k, str) and k}
        units.append(unit)
    return units


def project_speech_units(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload.get("utterances"), list):
        return payload
    units = normalize_utterances(payload["utterances"])
    return {**payload, "utterances": units, "speech_protocol": PROTOCOL,
            "speech": "".join(unit["text"] for unit in units)}


def voice_segments(units: Any, *, default_emotion: str = "") -> list[dict[str, Any]]:
    result = []
    emotion = normalize_unit_emotion(default_emotion)
    for unit_index, unit in enumerate(normalize_utterances(units)):
        emotion = unit.get("emotion") or emotion
        if _hidden_say(unit["say"]):
            continue
        for text in segment_speech(unit["say"] or "", min_chars=1,
                                   max_chars=180, max_segments=None):
            result.append({"type": "voice_segment", "index": len(result), "unit_index": unit_index,
                           "text": text, "display_text": unit["text"], "style": unit["style"],
                           **_emotion_metadata(emotion)})
    return result
