"""Resolve existing scoped sources, audio roles, versions and quality."""
from __future__ import annotations

from pathlib import Path
from typing import Any


TIMELINE_BUILD_VERSION = "music_timeline_vocal_v1"

TIMELINE_QUALITY_VOCAL = "vocal_asr"

TIMELINE_QUALITY_MIXED = "mixed_asr"


class MusicTimelineSourcesMixin:
    """Resolve existing scoped sources, audio roles, versions and quality."""

    def _resolve_activity_source(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        activity: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(activity, dict):
            return None
        candidates = []
        for key in ("source_id", "generated_handle", "generated_id", "attachment_id", "attachment_handle", "handle"):
            value = str(activity.get(key) or "").strip()
            if value and value not in candidates:
                candidates.append(value)
        for target in candidates:
            try:
                source = self.generated_file_service._resolve_media_source(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    target=target,
                )
            except Exception:
                source = None
            if not source:
                continue
            source_path = Path(source.get("absolute_path") or "")
            if not source_path.exists() or not source_path.is_file():
                continue
            source_id = str(source.get("handle") or target).strip()
            return {
                **source,
                "source_id": source_id,
                "internal_source_id": str(source.get("source_id") or "").strip(),
                "absolute_path": source_path,
                "title": str(activity.get("title") or source.get("title") or source_id).strip(),
                "role": self._normalize_audio_role(
                    activity.get("role")
                    or activity.get("stem_role")
                    or source.get("role")
                    or source.get("stem_role")
                    or self._infer_audio_role_from_source(source)
                ),
            }
        return None

    def _find_timeline_for_activity(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        activity: dict[str, Any],
    ) -> dict[str, Any] | None:
        timeline_id = str(activity.get("timeline_id") or "").strip()
        if timeline_id:
            timeline = self.store.get_desktop_music_timeline(timeline_id=timeline_id)
            if timeline and str(timeline.get("profile_user_id")) == str(profile_user_id) and str(timeline.get("session_id")) == str(session_id):
                return timeline
        for key in ("source_id", "generated_handle", "generated_id", "attachment_id", "attachment_handle"):
            value = str(activity.get(key) or "").strip()
            if not value:
                continue
            timeline = self.store.get_desktop_music_timeline_by_source(
                profile_user_id=profile_user_id,
                session_id=session_id,
                source_id=value,
            )
            if timeline:
                return timeline
        return None

    def _source_is_vocal_stem(self, source: dict[str, Any]) -> bool:
        return self._normalize_audio_role(
            source.get("role")
            or source.get("stem_role")
            or self._infer_audio_role_from_source(source)
        ) == "vocals"

    def _source_is_instrumental_stem(self, source: dict[str, Any]) -> bool:
        return self._normalize_audio_role(
            source.get("role")
            or source.get("stem_role")
            or self._infer_audio_role_from_source(source)
        ) == "instrumental"

    def _infer_audio_role_from_source(self, source: dict[str, Any]) -> str:
        content_card = source.get("content_card") if isinstance(source.get("content_card"), dict) else {}
        separation = content_card.get("separation") if isinstance(content_card.get("separation"), dict) else {}
        explicit = self._normalize_audio_role(
            separation.get("stem_role")
            or source.get("stem_role")
            or source.get("role")
        )
        if explicit:
            return explicit

        title = str(source.get("title") or "").strip().lower()
        summary = str(source.get("summary") or "").strip().lower()
        text = f"{title} {summary}"
        if any(token in text for token in ("instrumental", "accompaniment", "no_vocals", "pure music", "纯音乐", "伴奏轨", "伴奏")):
            return "instrumental"
        if any(token in text for token in ("vocals", "vocal", "voice", "人声轨", "人声")):
            return "vocals"
        return ""

    def _normalize_audio_role(self, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in {"vocals", "vocal", "voice", "人声", "人声轨"}:
            return "vocals"
        if text in {"instrumental", "accompaniment", "no_vocals", "pure music", "纯音乐", "伴奏", "伴奏轨"}:
            return "instrumental"
        return ""

    def _timeline_matches_source(self, timeline: dict[str, Any] | None, *, source_size: int, source_mtime_ns: int) -> bool:
        if not timeline:
            return False
        source_kind = str(timeline.get("source_kind") or "")
        return (
            int(timeline.get("source_size") or 0) == int(source_size or 0)
            and int(timeline.get("source_mtime_ns") or 0) == int(source_mtime_ns or 0)
            and f"#{TIMELINE_BUILD_VERSION}" in source_kind
        )

    def _timeline_source_kind(self, source: dict[str, Any], *, quality: str) -> str:
        base = str(source.get("source_type") or "audio").strip() or "audio"
        return f"{base}#{TIMELINE_BUILD_VERSION}#{self._normalize_quality(quality)}"

    def _source_kind_with_quality(self, timeline: dict[str, Any] | None, *, quality: str) -> str:
        current = str((timeline or {}).get("source_kind") or "").strip()
        base = current.split("#", 1)[0].strip() if current else "audio"
        return f"{base or 'audio'}#{TIMELINE_BUILD_VERSION}#{self._normalize_quality(quality)}"

    def _timeline_quality(self, timeline: dict[str, Any] | None) -> str:
        if not timeline:
            return TIMELINE_QUALITY_MIXED
        raw_quality = str(timeline.get("quality") or "").strip().lower()
        if raw_quality:
            return self._normalize_quality(raw_quality)
        source_kind = str(timeline.get("source_kind") or "").strip().lower()
        for item in source_kind.split("#"):
            if item in {TIMELINE_QUALITY_VOCAL, TIMELINE_QUALITY_MIXED}:
                return item
        return TIMELINE_QUALITY_MIXED

    def _normalize_quality(self, quality: str) -> str:
        normalized = str(quality or "").strip().lower()
        if normalized == TIMELINE_QUALITY_VOCAL:
            return TIMELINE_QUALITY_VOCAL
        if normalized == TIMELINE_QUALITY_MIXED:
            return TIMELINE_QUALITY_MIXED
        return "pending"

    def _source_fingerprint(self, path: Path) -> tuple[int, int]:
        try:
            stat = path.stat()
            return int(stat.st_size), int(getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)))
        except Exception:
            return 0, 0
