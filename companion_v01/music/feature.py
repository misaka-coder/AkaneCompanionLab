"""In-process music composition and one-time input preparation.

The host supplies its existing store, materials, caller and background runner.
Rendering consumes MusicTurnContext and never starts work or records a listen.
"""
from __future__ import annotations

from functools import partial
from typing import Any

from companion_v01.channels.protocol import ClientCapability, ClientMode
from . import preferences
from .context import MusicContextAssembler
from .models import MusicControl, MusicTurnContext
from .timeline.preparation import prepare_timeline_transcript, prepare_timeline_vocals
from .timeline.service import DesktopMusicTimelineService


class MusicFeature:
    """Own only music services; scheduling and persistence stay with the host."""

    def __init__(self, *, store, materials, caller, background_tasks) -> None:
        self.store = store
        self._assembler: MusicContextAssembler | None = None
        self.timeline = DesktopMusicTimelineService(
            store=store,
            generated_file_service=materials,
            background_tasks=background_tasks,
            vocal_preparer=partial(prepare_timeline_vocals, caller, materials),
            transcriber=partial(prepare_timeline_transcript, caller, materials),
        ) if store is not None and materials is not None else None

    def prepare_timeline(self, *, profile_user_id, session_id, activity):
        if self.timeline is None:
            return {"ok": False, "error": "timeline_service_unavailable", "timeline": None}
        return self.timeline.prepare_timeline(
            profile_user_id=profile_user_id, session_id=session_id, activity=activity)

    def _controls(self, profile_user_id: str) -> frozenset[MusicControl]:
        default = frozenset({MusicControl.PAUSE, MusicControl.NEXT, MusicControl.PREV, MusicControl.RECOMMEND})
        if not profile_user_id:
            return default
        try:
            with self.store._connect() as connection:
                preferences.ensure_schema(connection)
                names = preferences.get_enabled_controls(connection, profile_user_id=profile_user_id)
        except Exception:
            return default
        valid = {control.value for control in MusicControl}
        return frozenset(MusicControl(name) for name in names if name in valid)

    def prepare_turn(self, payload: dict[str, Any], client_context) -> MusicTurnContext:
        if (client_context is None or client_context.effective_mode != ClientMode.DESKTOP_PET
                or not client_context.has_capability(ClientCapability.AUDIO_PLAYBACK)):
            return MusicTurnContext()
        activity = payload.get("desktop_activity") or payload.get("current_activity")
        if not isinstance(activity, dict):
            return MusicTurnContext()
        activity_type = str(activity.get("type") or "").strip().lower()
        if activity_type not in {"audio_playback", "vocal_performance"}:
            return MusicTurnContext()
        session_id = str(payload.get("user_id") or payload.get("session_id") or "default_session")
        profile_user_id = str(payload.get("real_user_id") or payload.get("profile_user_id") or session_id)
        timeline_prompt = ""
        has_lyrics = any(activity.get(key) for key in ("lyric_current", "lyricCurrent", "lyric_next", "lyricNext"))
        external = (str(activity.get("source_kind") or activity.get("sourceKind") or "").strip().lower()
                    == "system_media" or activity.get("system_media") is True)
        if not has_lyrics and not external and self.timeline is not None:
            from companion_v01.channels.desktop.inbound.context import safe_activity_seconds
            status = str(activity.get("status") or "").strip().lower()
            if status in {"running", "paused", "interrupted"} or safe_activity_seconds(activity.get("progress_seconds")) > 0:
                try:
                    self.prepare_timeline(profile_user_id=profile_user_id, session_id=session_id, activity=activity)
                except Exception:
                    pass  # Existing optional preparation failure still permits the read projection.
            timeline_prompt = self.timeline.build_prompt_projection(
                profile_user_id=profile_user_id, session_id=session_id, activity=activity)
        co_listen = None
        if activity_type == "audio_playback" and self.store is not None:
            try:
                if self._assembler is None:
                    self._assembler = MusicContextAssembler(store=self.store, controls_provider=self._controls)
                co_listen = self._assembler.assemble(activity=activity, profile_user_id=profile_user_id)
            except Exception:
                pass  # Cross-source history remains optional, as before this component move.
        return MusicTurnContext(timeline_prompt=timeline_prompt, co_listen=co_listen)
