"""Read existing co-listen history without recording a play."""
from __future__ import annotations

import time
from typing import Any
from . import repository as co_listen_store
from ..models import TrackIdentity
from ..tracks import strip_artist_suffix, normalize_title, normalize_artist, normalize_album_hint
from ..activity import _is_local_akane_activity, infer_music_source


def _format_friendly_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "刚刚"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} 小时前"
    days = hours // 24
    if days < 7:
        return f"{days} 天前"
    weeks = days // 7
    if weeks < 5:
        return f"{weeks} 周前"
    months = days // 30
    if months < 12:
        return f"{months} 个月前"
    years = days // 365
    return f"{years} 年前"


def summarize_listening_together(
    *,
    store: Any,
    profile_user_id: str,
    title: str,
    artist: str = "",
    album: str = "",
    source_kind: str = "",
    source_app: str = "",
    system_media: bool = False,
    recent_limit: int = 5,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Read-only projection for the control-center "我们的共听" card.

    Does NOT record a co-listen event — this is the UI read path, not the
    prompt-time write path. Returns a JSON-friendly dict with keys
    `ok` / `now` / `recent` so the route layer can pass it through.
    """

    profile_user_id = str(profile_user_id or "").strip()
    if not profile_user_id:
        return {"ok": False, "status": "missing_profile", "now": None, "recent": []}

    now_int = int(now_ts if now_ts is not None else time.time())
    raw_title = strip_artist_suffix(str(title or "").strip(), str(artist or "").strip())
    title_norm = normalize_title(raw_title)
    artist_norm = normalize_artist(str(artist or ""))
    album_hint = normalize_album_hint(str(album or ""))

    identity: TrackIdentity | None = None
    if title_norm or artist_norm:
        identity = TrackIdentity(
            title_normalized=title_norm,
            artist_normalized=artist_norm,
            album_hint=album_hint,
        )

    has_system_media = bool(system_media) or str(source_kind or "").strip().lower() == "system_media"
    fake_activity_for_source = {
        "system_media": has_system_media,
        "source_kind": source_kind,
        "source_app": source_app,
        "handle": "" if has_system_media else "workspace:placeholder",
    }
    is_local_akane = _is_local_akane_activity(fake_activity_for_source)
    source = infer_music_source(
        source_kind=source_kind,
        source_app=source_app,
        has_system_media=has_system_media,
        is_local_akane=is_local_akane,
    )

    now_block: dict[str, Any] | None = None
    recent_block: list[dict[str, Any]] = []

    connect = getattr(store, "_connect", None)
    if connect is None:
        return {"ok": False, "status": "store_unavailable", "now": None, "recent": []}

    try:
        with connect() as connection:
            co_listen_store.ensure_schema(connection)
            if identity is not None:
                summary = co_listen_store.get_co_listen_summary(
                    connection,
                    profile_user_id=profile_user_id,
                    identity_key=identity.key,
                )
                now_block = {
                    "title": raw_title,
                    "artist": str(artist or ""),
                    "album": str(album or ""),
                    "source": source.value,
                    "co_listen_count": summary.co_listen_count if summary else 0,
                    "last_listened_at": summary.last_listened_at if summary else 0,
                    "last_listened_label": _format_friendly_duration(
                        max(0, now_int - summary.last_listened_at)
                    )
                    if summary and summary.last_listened_at
                    else "",
                    "is_first_listen": summary is None or (summary.co_listen_count or 0) == 0,
                }

            entries = co_listen_store.list_recent_co_listened(
                connection,
                profile_user_id=profile_user_id,
                limit=max(1, int(recent_limit)),
                exclude_identity_key=identity.key if identity else "",
            )
            for entry in entries:
                recent_block.append(
                    {
                        "title": entry.display_title,
                        "artist": entry.display_artist,
                        "source": entry.last_source,
                        "co_listen_count": entry.co_listen_count,
                        "last_listened_at": entry.last_listened_at,
                        "last_listened_label": _format_friendly_duration(
                            max(0, now_int - entry.last_listened_at)
                        )
                        if entry.last_listened_at
                        else "",
                    }
                )
    except Exception as exc:
        return {
            "ok": False,
            "status": "query_failed",
            "reason": str(exc)[:200],
            "now": None,
            "recent": [],
        }

    return {
        "ok": True,
        "status": "ready",
        "now": now_block,
        "recent": recent_block,
    }
