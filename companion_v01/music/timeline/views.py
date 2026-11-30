"""Select original nearby evidence and expose timeline data views."""
from __future__ import annotations

from typing import Any
import config


class MusicTimelineViewsMixin:
    """Select original nearby evidence and expose timeline data views."""

    def _nearby_segments(self, segments: list[dict[str, Any]], *, progress_seconds: float) -> list[dict[str, Any]]:
        window_before = float(getattr(config, "DESKTOP_TIMELINE_PROMPT_BEFORE_SECONDS", 8) or 8)
        window_after = float(getattr(config, "DESKTOP_TIMELINE_PROMPT_AFTER_SECONDS", 10) or 10)
        lower = max(0.0, progress_seconds - window_before)
        upper = max(progress_seconds + window_after, lower + 1)
        limit = int(getattr(config, "DESKTOP_TIMELINE_PROMPT_SEGMENT_LIMIT", 3) or 3)
        limit = max(1, limit)
        candidates = [
            segment
            for segment in segments
            if self._safe_seconds(segment.get("end")) >= lower and self._safe_seconds(segment.get("start")) <= upper
        ]
        if not candidates and segments:
            previous = [segment for segment in segments if self._safe_seconds(segment.get("end")) <= progress_seconds]
            return previous[-min(3, limit):]

        def distance_from_progress(segment: dict[str, Any]) -> tuple[float, float]:
            start = self._safe_seconds(segment.get("start"))
            end = self._safe_seconds(segment.get("end"))
            if start <= progress_seconds <= end:
                distance = 0.0
            else:
                distance = min(abs(start - progress_seconds), abs(end - progress_seconds))
            return distance, start

        selected = sorted(candidates, key=distance_from_progress)[:limit]
        return sorted(selected, key=lambda segment: self._safe_seconds(segment.get("start")))

    def _build_rolling_summary(self, segments: list[dict[str, Any]]) -> str:
        if not segments:
            return ""
        snippets = []
        for segment in segments[:6]:
            text = " ".join(str(segment.get("text") or "").split()).strip()
            if text:
                snippets.append(text[:40])
        if not snippets:
            return ""
        return ("前面大致听到过：" + " / ".join(snippets))[:360]

    def _clean_summary_for_prompt(self, summary: str) -> str:
        text = " ".join(str(summary or "").split()).strip()
        legacy_prefix = "已根据前文转写片段建立轻量线索："
        if text.startswith(legacy_prefix):
            text = "前面大致听到过：" + text[len(legacy_prefix):].strip()
        text = text.replace("转写片段", "听歌线索").replace("转写稿", "歌词线索")
        return text[:360]

    def _estimate_ready_until(self, segments: list[dict[str, Any]]) -> float:
        if not segments:
            return 0.0
        return max(self._safe_seconds(segment.get("end")) for segment in segments)

    def _public_timeline(self, timeline: dict[str, Any] | None) -> dict[str, Any] | None:
        if not timeline:
            return None
        segments = list(timeline.get("segments") or [])
        return {
            "timeline_id": timeline.get("timeline_id"),
            "source_id": timeline.get("source_id"),
            "status": timeline.get("status"),
            "quality": self._timeline_quality(timeline),
            "ready_until_seconds": timeline.get("ready_until_seconds"),
            "transcript_generated_handle": timeline.get("transcript_generated_handle"),
            "updated_at": timeline.get("updated_at"),
            "segment_count": len(segments),
            "segments": segments[:1200] if str(timeline.get("status") or "") == "ready" else [],
        }
