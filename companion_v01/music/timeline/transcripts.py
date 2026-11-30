"""Read and normalize existing transcripts and timestamped segments."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


class MusicTimelineTranscriptsMixin:
    """Read and normalize existing transcripts and timestamped segments."""

    def _load_existing_transcript_segments(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        source: dict[str, Any],
    ) -> dict[str, Any]:
        source_keys = {
            str(source.get("source_id") or "").strip(),
            str(source.get("handle") or "").strip(),
            str(source.get("internal_source_id") or "").strip(),
        }
        source_keys = {item for item in source_keys if item}
        try:
            generated_files = self.store.list_generated_files(
                profile_user_id=profile_user_id,
                session_id=session_id,
                statuses=["ready"],
                limit=50,
            )
        except Exception:
            return {}

        for item in generated_files:
            producer = str(item.get("created_by_tool") or "")
            is_plugin_json = producer == "akane.file-transcription.run.v1" and item.get("output_format") == "json"
            if producer != "transcribe_media" and not is_plugin_json:
                continue
            item_source_ids = {str(value or "").strip() for value in list(item.get("source_ids") or [])}
            if not is_plugin_json and not (item_source_ids & source_keys):
                continue
            path = self.generated_file_service.absolute_path(item)
            segments = self._parse_transcript_file(
                path, output_format=str(item.get("output_format") or ""),
                source_keys=source_keys if is_plugin_json else None,
            )
            if segments:
                return {"segments": segments, "generated": item}
        return {}

    def _parse_transcript_file(self, path: Path, *, output_format: str, source_keys=None) -> list[dict[str, Any]]:
        if not path.exists() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
        if str(output_format or "").lower() == "json":
            try:
                payload = json.loads(text)
            except Exception:
                payload = {}
            transcripts = payload.get("transcripts") if isinstance(payload, dict) else []
            segments: list[dict[str, Any]] = []
            for transcript in (transcripts if isinstance(transcripts, list) else []):
                if not isinstance(transcript, dict):
                    continue
                if source_keys is not None:
                    origin = transcript.get("source")
                    if not isinstance(origin, dict) or str(origin.get("handle") or "") not in source_keys:
                        continue
                segments.extend(self._normalize_segments((transcript or {}).get("segments")))
            return segments
        return self._parse_timestamped_text(text)

    def _parse_timestamped_text(self, text: str) -> list[dict[str, Any]]:
        segments: list[dict[str, Any]] = []
        for index, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip().lstrip("-").strip()
            match = re.match(r"^\[(?P<start>[^\]]+?)\s*-\s*(?P<end>[^\]]+?)\]\s*(?P<text>.+)$", stripped)
            if not match:
                match = re.match(r"^(?P<start>\d+:\d\d(?::\d\d)?[,.]?\d*)\s+-->\s+(?P<end>\d+:\d\d(?::\d\d)?[,.]?\d*)\s*(?P<text>.*)$", stripped)
            if not match:
                continue
            segment_text = str(match.group("text") or "").strip()
            if not segment_text:
                continue
            segments.append(
                {
                    "index": len(segments) + 1,
                    "start": self._parse_time_label(match.group("start")),
                    "end": self._parse_time_label(match.group("end")),
                    "text": segment_text,
                }
            )
            if index > 5000:
                break
        return self._normalize_segments(segments)

    def _normalize_segments(self, raw_segments: Any) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for raw in list(raw_segments or []):
            if not isinstance(raw, dict):
                continue
            text = " ".join(str(raw.get("text") or "").split()).strip()
            if not text:
                continue
            start = self._safe_seconds(raw.get("start"))
            end = self._safe_seconds(raw.get("end"))
            if end < start:
                end = start
            normalized.append(
                {
                    "index": len(normalized) + 1,
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "text": text[:500],
                }
            )
        return normalized

    def _transcript_has_segments(self, transcript: dict[str, Any]) -> bool:
        return bool(self._normalize_segments(transcript.get("segments")))

    def _safe_seconds(self, value: Any) -> float:
        try:
            return max(0.0, float(value or 0))
        except Exception:
            return 0.0

    def _format_time(self, seconds: float) -> str:
        total = max(0, int(round(seconds)))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def _parse_time_label(self, value: Any) -> float:
        text = str(value or "").strip().replace(",", ".")
        parts = text.split(":")
        try:
            if len(parts) == 3:
                return max(0.0, int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
            if len(parts) == 2:
                return max(0.0, int(parts[0]) * 60 + float(parts[1]))
            return max(0.0, float(text))
        except Exception:
            return 0.0
