"""Own the original timeline instance and background preparation lifecycle."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any
import config
from .sources import MusicTimelineSourcesMixin, TIMELINE_QUALITY_VOCAL, TIMELINE_QUALITY_MIXED
from .transcripts import MusicTimelineTranscriptsMixin
from .views import MusicTimelineViewsMixin
from companion_v01.prompts.context.music import render_timeline_prompt


class DesktopMusicTimelineService(MusicTimelineSourcesMixin, MusicTimelineTranscriptsMixin, MusicTimelineViewsMixin):
    """Reuse the original store, material service, background lane and plugin callbacks."""

    def __init__(
        self,
        *,
        store: Any,
        generated_file_service: Any,
        background_tasks: Any | None = None,
        vocal_preparer: Any | None = None,
        transcriber: Any | None = None,
    ) -> None:
        self.store = store
        self.generated_file_service = generated_file_service
        self.background_tasks = background_tasks
        self.vocal_preparer = vocal_preparer
        self.transcriber = transcriber

    def prepare_timeline(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        activity: dict[str, Any] | None,
    ) -> dict[str, Any]:
        source = self._resolve_activity_source(
            profile_user_id=profile_user_id,
            session_id=session_id,
            activity=activity,
        )
        if source is None:
            return {"ok": False, "error": "source_not_found", "timeline": None}

        source_id = source["source_id"]
        source_path = Path(source["absolute_path"])
        source_size, source_mtime_ns = self._source_fingerprint(source_path)
        now_ts = int(time.time())
        existing = self.store.get_desktop_music_timeline_by_source(
            profile_user_id=profile_user_id,
            session_id=session_id,
            source_id=source_id,
        )
        if self._timeline_matches_source(existing, source_size=source_size, source_mtime_ns=source_mtime_ns):
            status = str(existing.get("status") or "")
            recently_touched = now_ts - int(existing.get("updated_at") or 0) < 600
            if status == "ready" or (status in {"pending", "processing"} and recently_touched):
                return {"ok": True, "timeline": self._public_timeline(existing), "scheduled": False}

        timeline = self.store.upsert_desktop_music_timeline(
            profile_user_id=profile_user_id,
            session_id=session_id,
            source_id=source_id,
            source_kind=self._timeline_source_kind(source, quality="pending"),
            source_handle=str(source.get("handle") or source_id),
            title=str(source.get("title") or source_id),
            status="pending",
            segments=[],
            rolling_summary="",
            ready_until_seconds=0,
            error_message="",
            source_size=source_size,
            source_mtime_ns=source_mtime_ns,
            timestamp=now_ts,
        )

        if bool(getattr(config, "DESKTOP_TIMELINE_REUSE_TRANSCRIPT", False)):
            existing_transcript = self._load_existing_transcript_segments(
                profile_user_id=profile_user_id,
                session_id=session_id,
                source=source,
            )
            if existing_transcript.get("segments"):
                ready = self._mark_timeline_ready(
                    timeline_id=str(timeline.get("timeline_id") or ""),
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    segments=list(existing_transcript["segments"]),
                    transcript_generated=existing_transcript.get("generated"),
                )
                return {"ok": True, "timeline": self._public_timeline(ready or timeline), "scheduled": False}

        scheduled = self._schedule_timeline_build(
            profile_user_id=profile_user_id,
            session_id=session_id,
            timeline_id=str(timeline.get("timeline_id") or ""),
            source=source,
        )
        return {"ok": True, "timeline": self._public_timeline(timeline), "scheduled": scheduled}

    def build_prompt_projection(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        activity: dict[str, Any] | None,
    ) -> str:
        return render_timeline_prompt(
            self,
            profile_user_id=profile_user_id,
            session_id=session_id,
            activity=activity,
        )

    def _schedule_timeline_build(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        timeline_id: str,
        source: dict[str, Any],
    ) -> bool:
        if not self.background_tasks:
            return False
        try:
            self.background_tasks.submit(
                lane="timeline",
                name=f"desktop_music_timeline:{source.get('handle') or source.get('source_id')}",
                fn=self._build_timeline_from_asr,
                kwargs={
                    "profile_user_id": profile_user_id,
                    "session_id": session_id,
                    "timeline_id": timeline_id,
                    "source": dict(source),
                },
            )
            return True
        except Exception:
            return False

    def _build_timeline_from_asr(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        timeline_id: str,
        source: dict[str, Any],
    ) -> None:
        self.store.update_desktop_music_timeline(
            profile_user_id=profile_user_id,
            session_id=session_id,
            timeline_id=timeline_id,
            status="processing",
            error_message="",
        )
        try:
            transcript = self._transcribe_source(source, profile_user_id=profile_user_id, session_id=session_id)
            if transcript.get("status") != "ready":
                self._mark_timeline_failed(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    timeline_id=timeline_id,
                    error_message=str(transcript.get("error") or "转写失败"),
                )
                return
            segments = self._normalize_segments(transcript.get("segments"))
            self._mark_timeline_ready(
                timeline_id=timeline_id,
                profile_user_id=profile_user_id,
                session_id=session_id,
                segments=segments,
                quality=str(transcript.get("quality") or TIMELINE_QUALITY_MIXED),
            )
        except Exception as exc:
            self._mark_timeline_failed(
                profile_user_id=profile_user_id,
                session_id=session_id,
                timeline_id=timeline_id,
                error_message=str(exc)[:240],
            )

    def _transcribe_source(self, source, *, profile_user_id="", session_id=""):
        if self._source_is_instrumental_stem(source):
            return {"status": "failed", "error": "instrumental_has_no_lyrics", "segments": []}
        if not callable(self.transcriber):
            return {"status": "failed", "error": "transcription_plugin_unavailable"}
        source_id = str(source.get("source_id") or source.get("handle") or "")
        scope = {"profile_user_id": profile_user_id, "session_id": session_id}
        options = {
            "model_size": str(getattr(config, "DESKTOP_TIMELINE_WHISPER_MODEL_SIZE", "auto")),
            "device": str(getattr(config, "DESKTOP_TIMELINE_WHISPER_DEVICE", "auto")),
            "compute_type": str(getattr(config, "DESKTOP_TIMELINE_WHISPER_COMPUTE_TYPE", "auto")),
            "language": str(getattr(config, "DESKTOP_TIMELINE_LANGUAGE", "zh")),
            "vad_filter": bool(getattr(config, "DESKTOP_TIMELINE_VAD_FILTER", False)),
        }

        def transcribe(handle, quality):
            try:
                result = self.transcriber(**scope, source_id=handle, options=options)
                return {**result, "quality": quality}
            except Exception:
                return {"status": "failed", "error": "transcription_binding_failed", "quality": quality}

        if self._source_is_vocal_stem(source):
            return transcribe(source_id, TIMELINE_QUALITY_VOCAL)
        prepared = {"status": "unavailable", "reason": "separation_plugin_unavailable"}
        if callable(self.vocal_preparer):
            try:
                prepared = self.vocal_preparer(**scope, source_id=source_id)
            except Exception:
                prepared = {"status": "failed", "reason": "separation_binding_failed"}
        if prepared.get("status") == "ready" and prepared.get("handle"):
            transcript = transcribe(prepared["handle"], TIMELINE_QUALITY_VOCAL)
            if transcript.get("status") == "ready" and self._transcript_has_segments(transcript):
                return transcript
        result = transcribe(source_id, TIMELINE_QUALITY_MIXED)
        return {**result, "separation_reason": prepared.get("reason") or "vocal_asr_empty"}

    def _mark_timeline_ready(
        self,
        *,
        timeline_id: str,
        profile_user_id: str,
        session_id: str,
        segments: list[dict[str, Any]],
        transcript_generated: dict[str, Any] | None = None,
        quality: str = TIMELINE_QUALITY_MIXED,
    ) -> dict[str, Any] | None:
        normalized_segments = self._normalize_segments(segments)
        ready_until = self._estimate_ready_until(normalized_segments)
        existing = self.store.get_desktop_music_timeline(timeline_id=timeline_id)
        source_kind = self._source_kind_with_quality(existing, quality=quality)
        return self.store.update_desktop_music_timeline(
            profile_user_id=profile_user_id,
            session_id=session_id,
            timeline_id=timeline_id,
            source_kind=source_kind,
            status="ready",
            segments=normalized_segments,
            rolling_summary=self._build_rolling_summary(normalized_segments),
            ready_until_seconds=ready_until,
            transcript_generated_id=str((transcript_generated or {}).get("generated_id") or ""),
            transcript_generated_handle=str((transcript_generated or {}).get("generated_handle") or ""),
            error_message="",
        )

    def _mark_timeline_failed(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        timeline_id: str,
        error_message: str,
    ) -> None:
        self.store.update_desktop_music_timeline(
            profile_user_id=profile_user_id,
            session_id=session_id,
            timeline_id=timeline_id,
            status="failed",
            error_message=str(error_message or "timeline_failed")[:240],
        )
