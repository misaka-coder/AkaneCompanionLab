"""Lyric query normalization and a narrow caller for the selected plugin service."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable
from .lrc import _safe_text


LYRICS_PROVIDER_ID = "provider.music.lyrics.online"

LYRICS_PROVIDER_SOURCE = "syncedlyrics"
DEFAULT_LYRICS_PLUGIN_ID = "akane.lyrics.syncedlyrics"
LYRICS_SERVICE_ID = "music_lyrics"
MAX_LRC_CHARS = 256_000

DEFAULT_ONLINE_LYRICS_PROVIDERS = ("NetEase", "Lrclib")

LyricsSearchFunc = Callable[[str, list[str]], str | None]


def build_music_lyrics_provider_status(config_module: Any = None, *, services=()) -> dict[str, Any]:
    enabled = online_lyrics_enabled(config_module)
    selected = lyrics_provider_snapshot(services)
    if not enabled:
        status = "disabled"
        reason = "network_lyrics_disabled"
    elif selected.status != "ready":
        status = "unavailable"
        reason = selected.reason
    else:
        status = "ready"
        reason = ""
    return {
        "enabled": bool(enabled and selected.status == "ready"),
        "status": status,
        "reason": reason,
        "providers": online_lyrics_provider_names(config_module),
        "serviceProviderId": selected.plugin_id,
    }


def online_lyrics_enabled(config_module: Any = None) -> bool:
    return bool(getattr(config_module, "MUSIC_ONLINE_LYRICS_ENABLED", True))


def online_lyrics_provider_names(config_module: Any = None) -> list[str]:
    raw = getattr(config_module, "MUSIC_ONLINE_LYRICS_PROVIDERS", "")
    if isinstance(raw, str) and raw.strip():
        providers = [item.strip() for item in re.split(r"[,;\s]+", raw) if item.strip()]
    elif isinstance(raw, (list, tuple)):
        providers = [str(item or "").strip() for item in raw if str(item or "").strip()]
    else:
        providers = list(DEFAULT_ONLINE_LYRICS_PROVIDERS)
    return providers[:8]


@dataclass(frozen=True)
class LyricsProviderSnapshot:
    plugin_id: str = ""
    cache_source: str = LYRICS_PROVIDER_SOURCE
    status: str = "unavailable"
    reason: str = "lyrics_service_unavailable"
    accepted_input_fields: frozenset[str] = frozenset()


def lyrics_provider_snapshot(services) -> LyricsProviderSnapshot:
    service = next((item for item in services if item.get("service_id") == LYRICS_SERVICE_ID
                    and item.get("version") == 1), {})
    selected = service.get("selected_provider") or service.get("configured_provider") or ""
    source = LYRICS_PROVIDER_SOURCE if selected in ("", DEFAULT_LYRICS_PLUGIN_ID) else selected
    available = service.get("status") == "available" and bool(selected)
    methods = next((item.get("methods", ()) for item in service.get("providers", ())
                    if item.get("plugin_id") == selected), ())
    search_method = next((item for item in methods if item.get("name") == "search"), None)
    if available and search_method is not None:
        schema = search_method.get("input_schema") if isinstance(search_method, dict) else None
        props = schema.get("properties") if isinstance(schema, dict) else None
        accepted_fields = frozenset(str(key) for key in props) if isinstance(props, dict) else frozenset()
        return LyricsProviderSnapshot(selected, source, "ready", "", accepted_fields)
    return LyricsProviderSnapshot(selected, source)


class LyricsProviderError(RuntimeError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class LyricsPluginCaller:
    """Consume service discovery and invocation; own no registry or execution lane."""

    def __init__(self, *, list_services=None, call_service=None):
        self.list_services, self.call_service = list_services, call_service

    def snapshot(self) -> LyricsProviderSnapshot:
        try:
            services = self.list_services(LYRICS_SERVICE_ID) if self.list_services is not None else ()
        except Exception:
            return LyricsProviderSnapshot(reason="lyrics_service_discovery_failed")
        return lyrics_provider_snapshot(services)

    async def search(
        self,
        selected,
        query,
        provider_names,
        *,
        context,
        title: str = "",
        artist: str = "",
        duration_seconds: float | None = None,
    ):
        if selected.status != "ready" or self.call_service is None:
            raise LyricsProviderError("lyrics_service_unavailable")
        if context is None:
            raise LyricsProviderError("lyrics_service_context_required")
        arguments: dict[str, Any] = {"query": query, "providers": provider_names}
        accepted = getattr(selected, "accepted_input_fields", frozenset())
        if title and "title" in accepted:
            arguments["title"] = title
        if artist and "artist" in accepted:
            arguments["artist"] = artist
        if duration_seconds is not None and duration_seconds > 0 and "duration_seconds" in accepted:
            arguments["duration_seconds"] = round(float(duration_seconds), 3)
        response = await self.call_service(LYRICS_SERVICE_ID, "search",
            arguments, context=context, version=1)
        if response.cancellation_requested or (context.cancel_requested and context.cancel_requested()):
            raise LyricsProviderError("invocation_cancelled")
        if response.result.is_error or not response.result.has_value:
            raise LyricsProviderError("lyrics_provider_failed")
        if (response.origin.get("plugin_id") != selected.plugin_id
                or self.snapshot() != selected
                or (callable(response.delivery_allowed) and not response.delivery_allowed())):
            raise LyricsProviderError("lyrics_provider_changed")
        value = response.result.value
        if not isinstance(value, dict):
            raise LyricsProviderError("lyrics_provider_result_invalid")
        if value.get("status") == "unavailable":
            reason = value.get("reason")
            raise LyricsProviderError(reason if reason in {
                "syncedlyrics_missing", "syncedlyrics_search_missing", "lyrics_provider_failed",
                "lyrics_provider_result_invalid",
            } else "lyrics_provider_failed")
        text = value.get("lrc")
        if (value.get("status") not in {"ready", "not-found"} or not isinstance(text, str)
                or len(text) > MAX_LRC_CHARS):
            raise LyricsProviderError("lyrics_provider_result_invalid")
        return text


def _estimate_track_confidence(*, title: str, artist: str, album: str) -> str:
    if title and artist and album:
        return "high"
    if title and artist:
        return "medium"
    return "low"


def _search_query(*, title: str, artist: str) -> str:
    parts = [_normalize_title_for_search(title), _normalize_artist_for_search(artist)]
    return " ".join(part for part in parts if part).strip()


def _normalize_title_for_search(value: str) -> str:
    return _safe_text(_strip_title_suffix_noise(value), 160)


def _normalize_artist_for_search(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"\([^)]*\)|（[^）]*）|\[[^\]]*\]|【[^】]*】", " ", text)
    text = re.sub(r"\s*(?:/|／|,|，|;|；|&|＆|\+|、)\s*", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return _safe_text(text, 160)


_TITLE_BRACKET_NOISE_KEYWORDS = (
    r"(?<![a-z])official(?![a-z])|(?<![a-z])mv(?![a-z])|(?<![a-z])music\s*video(?![a-z])|"
    r"(?<![a-z])audio(?![a-z])|(?<![a-z])lyrics?(?![a-z])|歌词|完整版|纯享版?|高清|无损|高音质|"
    r"(?<![a-z])live(?![a-z])|现场版?|演唱会|巡演|(?<![a-z])concert(?![a-z])|"
    r"(?<![a-z])remaster(?:ed)?(?![a-z])|(?<![a-z])radio\s*edit(?![a-z])|"
    r"(?<![a-z])single\s*version(?![a-z])|(?<![a-z])album\s*version(?![a-z])|"
    r"重制版|原版|(?<![a-z])ost(?![a-z])|主题曲|片尾曲|片头曲|插曲|推广曲"
)
_TITLE_TRAILING_BRACKET_NOISE_RE = re.compile(
    rf"\s*(?:\([^)]*(?:{_TITLE_BRACKET_NOISE_KEYWORDS})[^)]*\)"
    rf"|（[^）]*(?:{_TITLE_BRACKET_NOISE_KEYWORDS})[^）]*）"
    rf"|\[[^\]]*(?:{_TITLE_BRACKET_NOISE_KEYWORDS})[^\]]*\]"
    rf"|【[^】]*(?:{_TITLE_BRACKET_NOISE_KEYWORDS})[^】]*】)\s*$",
    re.IGNORECASE,
)
_TITLE_TRAILING_DASH_NOISE_RE = re.compile(
    r"\s*[-–—]\s*(?:(?<![a-z])live(?![a-z])(?:\s*(?:版|at\b.*|in\b.*|\d{4}.*))?|现场版?|演唱会.*|"
    r"(?<![a-z])remaster(?:ed)?(?![a-z])(?:\s*\d{4})?|(?<![a-z])radio\s*edit(?![a-z])|"
    r"(?<![a-z])single\s*version(?![a-z])|(?<![a-z])album\s*version(?![a-z]))\s*$",
    re.IGNORECASE,
)


def _derive_title_artist(*, title: str, artist: str) -> tuple[str, str]:
    if artist or not title:
        return title, artist
    normalized = _strip_title_suffix_noise(title) or title.strip()
    separators = (" - ", " – ", " — ", " | ", " / ", "／")
    for separator in separators:
        if separator not in normalized:
            continue
        left, right = normalized.split(separator, 1)
        left = _safe_text(left, 160)
        right = _safe_text(_strip_title_suffix_noise(right), 160)
        if left and right and 1 <= len(right) <= 80:
            return left, right
    return title, artist


def _strip_title_suffix_noise(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\.(?:mp3|flac|wav|m4a|ogg|aac|opus|wma)$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*[-–—|/／]\s*(qq音乐|spotify|youtube|网易云音乐|酷狗音乐|酷我音乐)\s*$", "", text, flags=re.IGNORECASE)
    for _ in range(4):
        updated = _TITLE_TRAILING_BRACKET_NOISE_RE.sub("", text).strip()
        if not updated:
            updated = text
        updated2 = _TITLE_TRAILING_DASH_NOISE_RE.sub("", updated).strip()
        if not updated2:
            updated2 = updated
        if updated2 == text:
            break
        text = updated2
    return text.strip()
