"""Interpret existing playback activity and lyric confidence."""
from __future__ import annotations

from typing import Any, Mapping
from .models import MusicSource, LyricConfidence, LyricLine


_SOURCE_APP_HINTS: tuple[tuple[tuple[str, ...], MusicSource], ...] = (
    (("qqmusic", "qq_music", "qq music"), MusicSource.QQ_MUSIC),
    (("cloudmusic", "netease", "网易云"), MusicSource.NETEASE_MUSIC),
    (("spotify",), MusicSource.SPOTIFY),
    (("youtube music", "ytmdesktop", "youtubemusic"), MusicSource.YOUTUBE_MUSIC),
    (("apple music", "applemusic", "itunes"), MusicSource.APPLE_MUSIC),
)

_LOCAL_AKANE_SOURCE_KINDS = frozenset(
    {"local_file", "attachment", "generated", "workspace", "vocal_performance"}
)

_LOCAL_AKANE_HANDLE_PREFIXES = (
    "workspace:",
    "file:",
    "audio:",
    "gen:",
    "attachment:",
    "generated:",
)


def infer_music_source(
    *,
    source_kind: str,
    source_app: str,
    has_system_media: bool,
    is_local_akane: bool,
) -> MusicSource:
    if is_local_akane:
        return MusicSource.LOCAL_AKANE
    if not has_system_media:
        return MusicSource.EXTERNAL_UNKNOWN
    app = str(source_app or "").strip().lower()
    if app:
        for needles, source in _SOURCE_APP_HINTS:
            if any(needle in app for needle in needles):
                return source
    return MusicSource.SYSTEM_MEDIA_UNKNOWN


def infer_lyric_confidence(
    *,
    raw_confidence: str,
    lyric_status: str,
    lyric_current: str,
    lyric_next: str,
) -> LyricConfidence:
    """Map the frontend's `lyric_*` fields to a single confidence enum."""
    confidence = str(raw_confidence or "").strip().lower()
    if confidence in {"high", "medium", "low"}:
        return LyricConfidence(confidence)

    status = str(lyric_status or "").strip().lower()
    if status in {"low-confidence", "ambiguous", "ambiguous_match"}:
        return LyricConfidence.LOW
    if status in {"not-found", "disabled", "unavailable"}:
        return LyricConfidence.NONE

    has_any_line = bool(str(lyric_current or "").strip()) or bool(str(lyric_next or "").strip())
    if status == "ready" and has_any_line:
        return LyricConfidence.MEDIUM
    if has_any_line:
        return LyricConfidence.MEDIUM
    return LyricConfidence.NONE


def _to_lyric_lines(activity: Mapping[str, Any]) -> tuple[LyricLine, ...]:
    lines: list[LyricLine] = []
    prev_text = str(activity.get("lyric_previous") or activity.get("lyricPrevious") or "").strip()
    if prev_text:
        lines.append(LyricLine(text=prev_text[:200]))
    current_text = str(activity.get("lyric_current") or activity.get("lyricCurrent") or "").strip()
    if current_text:
        lines.append(LyricLine(text=current_text[:200]))
    next_text = str(activity.get("lyric_next") or activity.get("lyricNext") or "").strip()
    if next_text:
        lines.append(LyricLine(text=next_text[:200]))
    return tuple(lines)


def _coerce_optional_float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result < 0:
        return None
    return result


def _is_local_akane_activity(activity: Mapping[str, Any]) -> bool:
    if activity.get("system_media") is True:
        return False
    source_kind = str(activity.get("source_kind") or activity.get("sourceKind") or "").strip().lower()
    if source_kind == "system_media":
        return False
    if source_kind in _LOCAL_AKANE_SOURCE_KINDS:
        return True
    handle = str(activity.get("handle") or "").strip().lower()
    if handle.startswith("system_media"):
        return False
    if handle.startswith(_LOCAL_AKANE_HANDLE_PREFIXES):
        return True
    return False


def _is_playing(activity: Mapping[str, Any]) -> bool:
    status = str(activity.get("status") or "").strip().lower()
    return status == "running"
