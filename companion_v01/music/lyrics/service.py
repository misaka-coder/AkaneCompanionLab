"""Resolve lyrics through the original single service and scoped cache."""
from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path
from typing import Any, Callable, Mapping
from .provider import (
    LyricsSearchFunc, LYRICS_PROVIDER_SOURCE, LyricsPluginCaller, LyricsProviderSnapshot, LyricsProviderError,
    online_lyrics_provider_names, online_lyrics_enabled,
    _derive_title_artist, _normalize_title_for_search, _normalize_artist_for_search,
    _estimate_track_confidence, _search_query,
)
from .lrc import _safe_text, parse_lrc_segments, MAX_LRC_SEGMENTS
from .cache import OnlineLyricsCacheMixin


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off", "disabled"}
    return bool(value)


def _coerce_duration_seconds(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric <= 0 or numeric > 86_400:
        return None
    return round(numeric, 3)


class OnlineLyricsService(OnlineLyricsCacheMixin):
    """Own the existing base_dir, config_module, search_func and clock."""

    def __init__(
        self,
        *,
        base_dir: Path | str | None,
        config_module: Any = None,
        search_func: LyricsSearchFunc | None = None,
        provider: LyricsPluginCaller | None = None,
        clock: Callable[[], float] | None = None,
        negative_cache_ttl_seconds: float | None = None,
        low_confidence_cache_ttl_seconds: float | None = None,
    ) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else None
        self.config_module = config_module
        self.search_func = search_func
        self.provider = provider or LyricsPluginCaller()
        self.clock = clock or time.time
        self.negative_cache_ttl_seconds = negative_cache_ttl_seconds
        self.low_confidence_cache_ttl_seconds = low_confidence_cache_ttl_seconds

    def resolve_lyrics(self, *, profile_user_id: str, payload: Mapping[str, Any] | None) -> dict[str, Any]:
        """Synchronous consumer compatibility; HTTP uses the cancellable async entry."""
        return asyncio.run(self.resolve_lyrics_async(profile_user_id=profile_user_id, payload=payload))

    async def resolve_lyrics_async(self, *, profile_user_id: str, payload: Mapping[str, Any] | None,
                                  context=None) -> dict[str, Any]:
        request = payload if isinstance(payload, Mapping) else {}
        track_key = _safe_text(request.get("trackKey") or request.get("track_key"), 220)
        title = _safe_text(request.get("title"), 160)
        artist = _safe_text(request.get("artist"), 160)
        album = _safe_text(request.get("album"), 160)
        duration_seconds = _coerce_duration_seconds(
            request.get("durationSeconds") if "durationSeconds" in request else request.get("duration_seconds")
        )
        force_refresh = _coerce_bool(
            request.get("forceRefresh") if "forceRefresh" in request else request.get("force_refresh", False)
        )
        title, artist = _derive_title_artist(title=title, artist=artist)
        lookup_title = _normalize_title_for_search(title) or title
        lookup_artist = _normalize_artist_for_search(artist) or artist
        source = _safe_text(request.get("source"), 40) or "system_media"
        provider_names = online_lyrics_provider_names(self.config_module)

        if not online_lyrics_enabled(self.config_module):
            return self._failure(
                status="disabled",
                reason="network_lyrics_disabled",
                track_key=track_key,
                provider_names=provider_names,
            )
        if not title:
            return self._failure(
                status="invalid_request",
                reason="track_title_required",
                track_key=track_key,
                provider_names=provider_names,
            )

        confidence = _estimate_track_confidence(title=lookup_title, artist=lookup_artist, album=album)
        selected = LyricsProviderSnapshot() if self.search_func is not None else self.provider.snapshot()
        provider_source = selected.cache_source
        cache_path = self._cache_path(
            profile_user_id=profile_user_id,
            title=lookup_title,
            artist=lookup_artist,
            album=album,
            provider=provider_source,
        )
        if not force_refresh:
            cached = self._read_cache(cache_path)
            if cached:
                return self._public_cache_result(
                    cached,
                    track_key=track_key,
                    cache_hit=True,
                    provider_names=provider_names,
                )

        if confidence == "low":
            result = self._failure(
                status="low-confidence",
                reason="ambiguous_track_metadata",
                track_key=track_key,
                provider_names=provider_names,
                confidence=confidence,
                provider_source=provider_source,
            )
            self._write_cache(cache_path, self._cache_payload(result, title=title, artist=artist, album=album, source=source))
            return result

        if self.search_func is None and selected.status != "ready":
            return self._failure(
                status="unavailable",
                reason=selected.reason,
                track_key=track_key,
                provider_names=provider_names,
                confidence=confidence,
                provider_source=provider_source,
            )

        try:
            query = _search_query(title=title, artist=artist)
            if self.search_func is not None:
                lrc_text = await asyncio.to_thread(self.search_func, query, provider_names)
            else:
                lrc_text = await self.provider.search(
                    selected,
                    query,
                    provider_names,
                    context=context,
                    title=lookup_title,
                    artist=artist or lookup_artist,
                    duration_seconds=duration_seconds,
                )
        except Exception as exc:
            return self._failure(
                status="unavailable",
                reason=exc.reason if isinstance(exc, LyricsProviderError) else "lyrics_provider_failed",
                track_key=track_key,
                provider_names=provider_names,
                confidence=confidence,
                provider_source=provider_source,
            )

        segments = parse_lrc_segments(lrc_text)
        if not segments:
            result = self._failure(
                status="not-found",
                reason="lyrics_not_found",
                track_key=track_key,
                provider_names=provider_names,
                confidence=confidence,
                provider_source=provider_source,
            )
            self._write_cache(cache_path, self._cache_payload(result, title=title, artist=artist, album=album, source=source))
            return result
        if len(segments) < 2:
            result = self._failure(
                status="low-confidence",
                reason="insufficient_synced_lines",
                track_key=track_key,
                provider_names=provider_names,
                confidence=confidence,
                provider_source=provider_source,
            )
            self._write_cache(cache_path, self._cache_payload(result, title=title, artist=artist, album=album, source=source))
            return result

        now = int(self.clock())
        result = {
            "ok": True,
            "status": "ready",
            "reason": "",
            "trackKey": track_key,
            "source": provider_source,
            "provider": provider_source,
            "confidence": confidence,
            "segments": segments,
            "lineCount": len(segments),
            "cached": False,
            "updatedAt": now,
            "providers": provider_names,
        }
        self._write_cache(cache_path, self._cache_payload(result, title=title, artist=artist, album=album, source=source))
        return {**result, "segments": self._public_segments(segments)}

    def _public_cache_result(
        self,
        cache_payload: dict[str, Any],
        *,
        track_key: str,
        cache_hit: bool,
        provider_names: list[str] | None = None,
    ) -> dict[str, Any]:
        status = str(cache_payload.get("status") or "not-found")
        segments = list(cache_payload.get("segments") or []) if status == "ready" else []
        updated_at = int(cache_payload.get("updatedAt") or cache_payload.get("createdAt") or 0)
        result = {
            "ok": status == "ready",
            "status": status,
            "reason": str(cache_payload.get("reason") or "")[:120],
            "trackKey": track_key,
            "source": cache_payload.get("provider") or LYRICS_PROVIDER_SOURCE,
            "provider": cache_payload.get("provider") or LYRICS_PROVIDER_SOURCE,
            "confidence": str(cache_payload.get("confidence") or ""),
            "segments": self._public_segments(segments[:MAX_LRC_SEGMENTS]),
            "lineCount": len(segments) if segments else int(cache_payload.get("lineCount") or 0),
            "cached": bool(cache_hit),
            "updatedAt": updated_at,
        }
        if provider_names is not None:
            result["providers"] = list(provider_names)
        return result

    @staticmethod
    def _public_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # The desktop timeline reader consumes time_seconds. Keep start/end
        # for existing API consumers, and adapt legacy caches at this boundary.
        return [{**segment, "time_seconds": segment["start"]} for segment in segments]

    def _failure(
        self,
        *,
        status: str,
        reason: str,
        track_key: str,
        provider_names: list[str],
        confidence: str = "",
        provider_source: str = LYRICS_PROVIDER_SOURCE,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "status": status,
            "reason": reason,
            "trackKey": track_key,
            "source": provider_source,
            "provider": provider_source,
            "confidence": confidence,
            "segments": [],
            "lineCount": 0,
            "cached": False,
            "providers": provider_names,
        }
