"""Render existing co-listen memory and timeline evidence into the current prompt."""
from __future__ import annotations

import time
from typing import Any
from companion_v01.music.models import TrackIdentity, MusicContext, MusicSource, MusicControl
from companion_v01.music.listening.summary import _format_friendly_duration
from companion_v01.music.timeline.sources import TIMELINE_QUALITY_MIXED


def _display_for_identity(identity: TrackIdentity) -> str:
    title = identity.title_normalized.strip()
    artist = identity.artist_normalized.strip()
    if title and artist:
        return f"{title} - {artist}"
    return title or artist or "某首歌"


def build_co_listen_memory_prompt(
    context: MusicContext | None,
    *,
    now_ts: int | None = None,
) -> str:
    """Render the "我们的共听记忆" prompt block.

    Returns "" when there's nothing worth saying — first listen, missing
    identity, or all numbers zero. The block is meant to be *appended*
    after `build_desktop_activity_prompt`'s existing output, not to
    replace it.
    """

    if context is None or context.track_identity is None:
        return ""

    has_history = context.co_listen_count >= 1 or bool(context.recent_co_listened)
    if not has_history:
        return ""

    lines = ["【我们的共听记忆】"]

    if context.co_listen_count >= 2:
        suffix = ""
        if context.last_listened_together is not None:
            now = int(now_ts if now_ts is not None else time.time())
            delta = now - int(context.last_listened_together.timestamp())
            if delta > 0:
                suffix = f"，上次是{_format_friendly_duration(delta)}"
        lines.append(
            f"- 这首歌你们已经一起听过 {context.co_listen_count} 次{suffix}。"
        )
    elif context.co_listen_count == 1:
        if context.last_listened_together is not None:
            now = int(now_ts if now_ts is not None else time.time())
            delta = now - int(context.last_listened_together.timestamp())
            if delta > 600:
                lines.append(f"- 这首歌之前一起听过一次（{_format_friendly_duration(delta)}）。")
            else:
                lines.append("- 这首歌你们刚刚一起听到过。")
        else:
            lines.append("- 这首歌之前一起听过一次。")

    recent = [item for item in context.recent_co_listened if item is not None][:3]
    if recent:
        snippets = [_display_for_identity(item) for item in recent if (item.title_normalized or item.artist_normalized)]
        snippets = [s for s in snippets if s and s != "某首歌"]
        if snippets:
            lines.append("- 最近也一起听过：" + " / ".join(snippets) + "。")

    if context.source == MusicSource.EXTERNAL_UNKNOWN:
        lines.append("- 播放器：未知。")

    _all_known_controls = frozenset({
        MusicControl.PAUSE, MusicControl.NEXT,
        MusicControl.PREV, MusicControl.RECOMMEND,
    })
    allowed = sorted(control.value for control in _all_known_controls & context.enabled_music_controls)
    lines.append(f"- proactive_controls: {', '.join(allowed) if allowed else 'none'}")

    return "\n".join(lines)


def render_timeline_prompt(
    service,
    *,
    profile_user_id: str,
    session_id: str,
    activity: dict[str, Any] | None,
) -> str:
    if not isinstance(activity, dict):
        return ""
    timeline = service._find_timeline_for_activity(
        profile_user_id=profile_user_id,
        session_id=session_id,
        activity=activity,
    )
    if not timeline:
        return "\n".join(
            [
                "【当前音乐位置】",
                "- 这首歌的歌词线索还没准备好。",
            ]
        )

    status = str(timeline.get("status") or "").strip().lower()
    if status in {"pending", "processing"}:
        return "\n".join(
            [
                "【当前音乐位置】",
                "- 歌词线索还没准备好。",
            ]
        )
    if status == "failed":
        return "\n".join(
            [
                "【当前音乐位置】",
                "- 歌词线索暂不可用（读取失败）。",
            ]
        )

    progress = service._safe_seconds(activity.get("progress_seconds"))
    ready_until = service._safe_seconds(timeline.get("ready_until_seconds"))
    segments = list(timeline.get("segments") or [])
    nearby = service._nearby_segments(segments, progress_seconds=progress)
    quality = service._timeline_quality(timeline)
    # Title/progress already appear in the activity snapshot; this tail
    # contributes only nearby lyric evidence and its current reliability.
    lines = ["【当前音乐位置】"]
    if progress and ready_until and progress > ready_until + 5:
        lines.append("- 当前进度已超过歌词线索范围。")

    if not nearby:
        lines.append("- 当前进度附近暂无歌词线索。")
        return "\n".join(lines)

    lines.append("- 此刻附近隐约听到的词句：")
    for segment in nearby:
        text = " ".join(str(segment.get("text") or "").split())[:160]
        if text:
            lines.append(f"  - “{text}”")
    if quality == TIMELINE_QUALITY_MIXED:
        lines.append("- 词句可靠性：受伴奏影响。")
    return "\n".join(lines)
