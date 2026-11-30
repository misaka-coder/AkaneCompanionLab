"""Music snapshots and stable track identity data."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class MusicSource(str, Enum):
    QQ_MUSIC = "qq_music"
    NETEASE_MUSIC = "netease_music"
    SPOTIFY = "spotify"
    YOUTUBE_MUSIC = "youtube_music"
    APPLE_MUSIC = "apple_music"
    LOCAL_AKANE = "local_akane"
    SYSTEM_MEDIA_UNKNOWN = "system_media_unknown"
    EXTERNAL_UNKNOWN = "external_unknown"


class LyricConfidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


class ListeningPattern(str, Enum):
    REPEATING = "repeating"
    RANDOM = "random"
    PICKY = "picky"
    STEADY = "steady"
    UNKNOWN = "unknown"


class MusicControl(str, Enum):
    PLAY = "play"
    PAUSE = "pause"
    NEXT = "next"
    PREV = "prev"
    RECOMMEND = "recommend"


@dataclass(frozen=True)
class TrackIdentity:
    """Cross-source stable key for a track.

    The key always joins title_normalized, artist_normalized and album_hint;
    a missing album contributes an empty final component. It performs no
    collision lookup or fuzzy matching. See README.md#歌曲身份与共听.
    """

    title_normalized: str
    artist_normalized: str
    album_hint: str | None = None

    @property
    def key(self) -> str:
        return "|".join(
            (
                self.title_normalized,
                self.artist_normalized,
                self.album_hint or "",
            )
        )


@dataclass(frozen=True)
class TrackInfo:
    title: str = ""
    artist: str = ""
    album: str = ""


@dataclass(frozen=True)
class LyricLine:
    text: str
    start_seconds: float | None = None
    end_seconds: float | None = None


@dataclass(frozen=True)
class MusicContext:
    is_playing: bool
    source: MusicSource
    track: TrackInfo | None
    progress_seconds: float | None
    duration_seconds: float | None

    lyric_window: tuple[LyricLine, ...]
    lyric_confidence: LyricConfidence

    track_identity: TrackIdentity | None
    co_listen_count: int
    last_listened_together: datetime | None
    recent_co_listened: tuple[TrackIdentity, ...]

    user_session_pattern: ListeningPattern
    current_loop_count: int

    enabled_music_controls: frozenset[MusicControl]
    control_session_writable: bool


@dataclass(frozen=True)
class MusicTurnContext:
    """Prepared once per input; renderers only consume these music facts."""

    timeline_prompt: str = ""
    co_listen: MusicContext | None = None
