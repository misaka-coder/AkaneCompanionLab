"""Original per-profile lyric cache keys, parsing and atomic publication."""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any
from .provider import LYRICS_PROVIDER_SOURCE
from .lrc import MAX_LRC_SEGMENTS


LYRICS_CACHE_SCHEMA_VERSION = 1

LYRICS_CACHE_PATH_TEMPLATE = "users_data/<profile_user_id>/music/lyrics_cache/"

DEFAULT_NEGATIVE_CACHE_TTL_SECONDS = 3600
DEFAULT_LOW_CONFIDENCE_CACHE_TTL_SECONDS = 300

PROFILE_ID_SAFE_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def _safe_profile_id(profile_user_id: str) -> str:
    raw = str(profile_user_id or "").strip() or "default"
    safe = "".join(ch if ch in PROFILE_ID_SAFE_CHARS else "_" for ch in raw)
    safe = safe.strip("._-") or "default"
    return safe[:120]


def _normalized_cache_part(value: str) -> str:
    return " ".join(str(value or "").casefold().split())


def _cache_key(*, title: str, artist: str, album: str, provider: str) -> str:
    material = "\n".join(
        [
            _normalized_cache_part(title),
            _normalized_cache_part(artist),
            _normalized_cache_part(album),
            _normalized_cache_part(provider),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


class OnlineLyricsCacheMixin:
    """Use the service-owned base directory and clock for its original cache."""

    def _cache_path(
        self,
        *,
        profile_user_id: str,
        title: str,
        artist: str,
        album: str,
        provider: str,
    ) -> Path | None:
        if self.base_dir is None:
            return None
        root = self.base_dir
        profile = _safe_profile_id(profile_user_id)
        key = _cache_key(title=title, artist=artist, album=album, provider=provider)
        path = (root / profile / "music" / "lyrics_cache" / f"{key}.json").resolve()
        if root not in path.parents:
            return None
        return path

    def _negative_cache_ttl_seconds(self, status: str) -> float:
        if status == "low-confidence":
            configured = getattr(self, "low_confidence_cache_ttl_seconds", None)
            if configured is None:
                configured = getattr(
                    getattr(self, "config_module", None),
                    "MUSIC_ONLINE_LYRICS_LOW_CONFIDENCE_CACHE_TTL_SECONDS",
                    DEFAULT_LOW_CONFIDENCE_CACHE_TTL_SECONDS,
                )
        else:
            configured = getattr(self, "negative_cache_ttl_seconds", None)
            if configured is None:
                configured = getattr(
                    getattr(self, "config_module", None),
                    "MUSIC_ONLINE_LYRICS_NEGATIVE_CACHE_TTL_SECONDS",
                    DEFAULT_NEGATIVE_CACHE_TTL_SECONDS,
                )
        try:
            value = float(configured)
        except (TypeError, ValueError):
            return float(
                DEFAULT_LOW_CONFIDENCE_CACHE_TTL_SECONDS
                if status == "low-confidence"
                else DEFAULT_NEGATIVE_CACHE_TTL_SECONDS
            )
        return max(0.0, value)

    def _is_cache_entry_expired(self, data: dict[str, Any]) -> bool:
        status = str(data.get("status") or "").strip()
        if status == "ready":
            return False
        ttl = self._negative_cache_ttl_seconds(status)
        if ttl <= 0:
            return True
        raw_ts = data.get("updatedAt")
        if raw_ts is None:
            raw_ts = data.get("createdAt")
        try:
            updated_at = float(raw_ts)
        except (TypeError, ValueError):
            return True
        if updated_at <= 0:
            return True
        age = float(self.clock()) - updated_at
        return age < 0 or age >= ttl

    def _read_cache(self, path: Path | None) -> dict[str, Any] | None:
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or int(data.get("schemaVersion") or 0) != LYRICS_CACHE_SCHEMA_VERSION:
            return None
        status = str(data.get("status") or "").strip()
        if status not in {"ready", "not-found", "low-confidence"}:
            return None
        if self._is_cache_entry_expired(data):
            return None
        return data

    def _write_cache(self, path: Path | None, payload: dict[str, Any]) -> None:
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as handle:
                tmp_path = Path(handle.name)
                handle.write(data)
                handle.write("\n")
            tmp_path.replace(path)
        except Exception:
            return

    def _cache_payload(
        self,
        result: dict[str, Any],
        *,
        title: str,
        artist: str,
        album: str,
        source: str,
    ) -> dict[str, Any]:
        now = int(self.clock())
        return {
            "schemaVersion": LYRICS_CACHE_SCHEMA_VERSION,
            "trackKey": str(result.get("trackKey") or "")[:220],
            "title": title,
            "artist": artist,
            "album": album,
            "requestSource": source,
            "provider": result.get("provider") or LYRICS_PROVIDER_SOURCE,
            "status": str(result.get("status") or ""),
            "reason": str(result.get("reason") or "")[:120],
            "confidence": str(result.get("confidence") or ""),
            "segments": list(result.get("segments") or [])[:MAX_LRC_SEGMENTS],
            "lineCount": int(result.get("lineCount") or 0),
            "createdAt": now,
            "updatedAt": now,
        }
