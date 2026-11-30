"""Parse original LRC timestamps and bounded lyric text."""
from __future__ import annotations

import re
from typing import Any


MAX_LRC_SEGMENTS = 1200

MAX_LRC_LINE_TEXT = 160

LRC_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")

LRC_METADATA_ONLY_RE = re.compile(r"^\[(?:ar|ti|al|by|offset|length|re|ve|tool|la|language):[^\]]*\]$", re.IGNORECASE)

LRC_METADATA_TAG_RE = re.compile(r"\[(?:ar|ti|al|by|offset|length|re|ve|tool|la|language):[^\]]*\]", re.IGNORECASE)

LRC_WORD_TIMESTAMP_RE = re.compile(r"<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>")


def parse_lrc_segments(
    value: Any,
    *,
    max_segments: int = MAX_LRC_SEGMENTS,
    line_text_limit: int = MAX_LRC_LINE_TEXT,
    default_line_duration: float = 5.0,
) -> list[dict[str, Any]]:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []

    raw_segments: list[dict[str, Any]] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line or LRC_METADATA_ONLY_RE.match(line):
            continue
        matches = list(LRC_TIMESTAMP_RE.finditer(line))
        if not matches:
            continue
        lyric_text = LRC_TIMESTAMP_RE.sub("", line)
        lyric_text = LRC_METADATA_TAG_RE.sub("", lyric_text)
        lyric_text = LRC_WORD_TIMESTAMP_RE.sub("", lyric_text)
        lyric_text = _safe_text(lyric_text, line_text_limit)
        if not lyric_text:
            continue
        for match in matches:
            start = _timestamp_match_seconds(match)
            if start is None:
                continue
            raw_segments.append({"start": start, "text": lyric_text})

    raw_segments.sort(key=lambda item: (float(item["start"]), str(item["text"])))
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[float, str]] = set()
    for segment in raw_segments:
        start = round(float(segment["start"]), 3)
        text_value = str(segment["text"] or "")
        key = (start, text_value)
        if key in seen:
            continue
        seen.add(key)
        deduped.append({"start": start, "text": text_value})
        if len(deduped) >= max(1, int(max_segments or MAX_LRC_SEGMENTS)):
            break

    segments: list[dict[str, Any]] = []
    for index, segment in enumerate(deduped):
        start = float(segment["start"])
        next_start = None
        for next_segment in deduped[index + 1 :]:
            candidate = float(next_segment["start"])
            if candidate > start:
                next_start = candidate
                break
        end = next_start if next_start is not None else start + max(0.5, float(default_line_duration or 5.0))
        segments.append(
            {
                "start": round(max(0.0, start), 3),
                "end": round(max(start, end), 3),
                "text": str(segment["text"] or ""),
            }
        )
    return segments


def _timestamp_match_seconds(match: re.Match[str]) -> float | None:
    try:
        minutes = int(match.group(1) or 0)
        seconds = int(match.group(2) or 0)
        if seconds > 59:
            return None
        fraction = str(match.group(3) or "")
        millis = int(fraction.ljust(3, "0")[:3]) if fraction else 0
        return minutes * 60 + seconds + millis / 1000
    except Exception:
        return None


def _safe_text(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split())
    if limit > 0 and len(text) > limit:
        return text[:limit]
    return text
