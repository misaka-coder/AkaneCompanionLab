"""Assemble current playback and reuse the original co-listen state."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from .listening import repository as co_listen_store
from .models import MusicControl, MusicContext, MusicSource, TrackIdentity, TrackInfo, ListeningPattern, LyricConfidence
from .tracks import strip_artist_suffix, normalize_title, normalize_artist, normalize_album_hint
from .activity import _is_local_akane_activity, infer_music_source, _to_lyric_lines, infer_lyric_confidence, _coerce_optional_float, _is_playing


class MusicContextAssembler:
    """Assemble a `MusicContext` from a desktop activity payload.

    The assembler is owned lazily by MusicFeature. It coordinates the activity
    payload (from the desktop frontend) with `co_listen_store` for the
    cross-source history fields.
    """

    def __init__(
        self,
        *,
        store: Any,
        controls_provider: Callable[[str], frozenset[MusicControl]] | None = None,
        min_listen_seconds: float = 30.0,
        repeat_cooldown_seconds: float = 300.0,
        recent_limit: int = 5,
    ) -> None:
        self.store = store
        self.controls_provider = controls_provider
        self.min_listen_seconds = float(min_listen_seconds)
        self.repeat_cooldown_seconds = float(repeat_cooldown_seconds)
        self.recent_limit = int(recent_limit)
        self._schema_ready = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def assemble(
        self,
        *,
        activity: Mapping[str, Any] | None,
        profile_user_id: str,
        enabled_controls: frozenset[MusicControl] | None = None,
        now_ts: int | None = None,
    ) -> MusicContext | None:
        if not isinstance(activity, Mapping):
            return None
        activity_type = str(activity.get("type") or "").strip().lower()
        if activity_type != "audio_playback":
            return None

        artist = str(activity.get("artist") or "").strip()
        album = str(activity.get("album") or "").strip()
        raw_title = strip_artist_suffix(
            str(activity.get("title") or "").strip(),
            artist,
        )
        if not raw_title and not artist:
            return None

        is_local_akane = _is_local_akane_activity(activity)
        has_system_media = bool(activity.get("system_media")) or str(
            activity.get("source_kind") or activity.get("sourceKind") or ""
        ).strip().lower() == "system_media"
        source = infer_music_source(
            source_kind=str(activity.get("source_kind") or activity.get("sourceKind") or ""),
            source_app=str(activity.get("source_app") or activity.get("sourceApp") or ""),
            has_system_media=has_system_media,
            is_local_akane=is_local_akane,
        )

        identity: TrackIdentity | None = None
        title_norm = normalize_title(raw_title)
        artist_norm = normalize_artist(artist)
        if title_norm or artist_norm:
            identity = TrackIdentity(
                title_normalized=title_norm,
                artist_normalized=artist_norm,
                album_hint=normalize_album_hint(album),
            )

        lyric_window = _to_lyric_lines(activity)
        lyric_confidence = infer_lyric_confidence(
            raw_confidence=str(activity.get("lyric_confidence") or activity.get("lyricConfidence") or ""),
            lyric_status=str(activity.get("lyric_status") or activity.get("lyricStatus") or ""),
            lyric_current=str(activity.get("lyric_current") or activity.get("lyricCurrent") or ""),
            lyric_next=str(activity.get("lyric_next") or activity.get("lyricNext") or ""),
        )
        # When confidence is low / none we strip the lyric text — the prompt
        # layer should not see lyric content we don't trust.
        if lyric_confidence in {LyricConfidence.LOW, LyricConfidence.NONE}:
            lyric_window = ()

        progress_seconds = _coerce_optional_float(activity.get("progress_seconds"))
        duration_seconds = _coerce_optional_float(activity.get("duration_seconds"))
        is_playing = _is_playing(activity)
        timestamp = int(now_ts if now_ts is not None else time.time())

        co_listen_count = 0
        last_listened_together: datetime | None = None
        recent_co_listened: tuple[TrackIdentity, ...] = ()
        if identity is not None and profile_user_id:
            summary = self._record_and_summarize(
                profile_user_id=profile_user_id,
                identity=identity,
                source=source,
                progress_seconds=progress_seconds or 0.0,
                is_playing=is_playing,
                display_title=raw_title,
                display_artist=artist,
                now_ts=timestamp,
            )
            if summary is not None:
                co_listen_count = summary.co_listen_count
                if summary.last_listened_at:
                    last_listened_together = datetime.fromtimestamp(
                        summary.last_listened_at, tz=timezone.utc
                    )
            recent_co_listened = self._fetch_recent_identities(
                profile_user_id=profile_user_id,
                exclude_identity_key=identity.key,
            )

        if enabled_controls is not None:
            controls = enabled_controls
        elif self.controls_provider is not None:
            controls = self.controls_provider(profile_user_id)
        else:
            controls = frozenset({
                MusicControl.PAUSE,
                MusicControl.NEXT,
                MusicControl.PREV,
                MusicControl.RECOMMEND,
            })
        control_session_writable = source != MusicSource.EXTERNAL_UNKNOWN and bool(activity.get("system_media") or is_local_akane)

        track = TrackInfo(title=raw_title, artist=artist, album=album)

        return MusicContext(
            is_playing=is_playing,
            source=source,
            track=track if (track.title or track.artist) else None,
            progress_seconds=progress_seconds,
            duration_seconds=duration_seconds,
            lyric_window=lyric_window,
            lyric_confidence=lyric_confidence,
            track_identity=identity,
            co_listen_count=co_listen_count,
            last_listened_together=last_listened_together,
            recent_co_listened=recent_co_listened,
            user_session_pattern=ListeningPattern.UNKNOWN,
            current_loop_count=0,
            enabled_music_controls=controls,
            control_session_writable=control_session_writable,
        )

    # ------------------------------------------------------------------
    # Co-listen persistence helpers
    # ------------------------------------------------------------------

    def _ensure_schema(self, connection: Any) -> None:
        if self._schema_ready:
            return
        co_listen_store.ensure_schema(connection)
        self._schema_ready = True

    def _record_and_summarize(
        self,
        *,
        profile_user_id: str,
        identity: TrackIdentity,
        source: MusicSource,
        progress_seconds: float,
        is_playing: bool,
        display_title: str,
        display_artist: str,
        now_ts: int,
    ) -> co_listen_store.CoListenSummary | None:
        store = self.store
        if store is None:
            return None
        connect = getattr(store, "_connect", None)
        if connect is None:
            return None
        try:
            with connect() as connection:
                self._ensure_schema(connection)
                if is_playing:
                    return co_listen_store.record_co_listen_event(
                        connection,
                        profile_user_id=profile_user_id,
                        identity_key=identity.key,
                        title_normalized=identity.title_normalized,
                        artist_normalized=identity.artist_normalized,
                        album_hint=identity.album_hint or "",
                        display_title=display_title,
                        display_artist=display_artist,
                        source=source.value,
                        progress_seconds=progress_seconds,
                        now_ts=now_ts,
                        min_listen_seconds=self.min_listen_seconds,
                        repeat_cooldown_seconds=self.repeat_cooldown_seconds,
                    )
                return co_listen_store.get_co_listen_summary(
                    connection,
                    profile_user_id=profile_user_id,
                    identity_key=identity.key,
                )
        except Exception:
            return None

    def _fetch_recent_identities(
        self,
        *,
        profile_user_id: str,
        exclude_identity_key: str,
    ) -> tuple[TrackIdentity, ...]:
        store = self.store
        if store is None:
            return ()
        connect = getattr(store, "_connect", None)
        if connect is None:
            return ()
        try:
            with connect() as connection:
                self._ensure_schema(connection)
                entries = co_listen_store.list_recent_co_listened(
                    connection,
                    profile_user_id=profile_user_id,
                    limit=self.recent_limit,
                    exclude_identity_key=exclude_identity_key,
                )
        except Exception:
            return ()
        result: list[TrackIdentity] = []
        for entry in entries:
            parts = entry.identity_key.split("|")
            title_norm = parts[0] if len(parts) > 0 else ""
            artist_norm = parts[1] if len(parts) > 1 else ""
            album_hint = parts[2] if len(parts) > 2 else ""
            result.append(
                TrackIdentity(
                    title_normalized=title_norm,
                    artist_normalized=artist_norm,
                    album_hint=album_hint or None,
                )
            )
        return tuple(result)
