"""Render activity and listening context using the existing shared music services."""
from __future__ import annotations

from typing import Any
from ..blocks import merge_extra_user_context
from companion_v01.music.models import MusicTurnContext
from .music import build_co_listen_memory_prompt
from companion_v01.channels.protocol import ClientCapability, ClientMode, ClientProtocolContext
from companion_v01.channels.desktop.inbound.context import (
    sanitize_desktop_context_text,
    coerce_activity_int,
    safe_activity_seconds,
)


def build_desktop_activity_prompt(
    activity: Any,
    client_context: ClientProtocolContext | None,
    *,
    music_context: MusicTurnContext | None = None,
) -> str:
    if (
        client_context is None
        or client_context.effective_mode != ClientMode.DESKTOP_PET
        or not client_context.has_capability(ClientCapability.AUDIO_PLAYBACK)
    ):
        return ""
    if not isinstance(activity, dict):
        return ""

    activity_type = str(activity.get("type") or "").strip().lower()
    if activity_type in {"video_playback", "media_playback"}:
        title = sanitize_desktop_context_text(activity.get("title"), 120) or "当前媒体"
        status = {"running": "正在播放", "paused": "已暂停", "stopped": "已停止"}.get(str(activity.get("status")), "未知")
        progress = format_activity_time(activity.get("progress_seconds"))
        duration = format_activity_time(activity.get("duration_seconds"))
        captured_at = safe_activity_seconds(activity.get("captured_at"))
        return "\n".join([
            "【当前系统媒体】",
            f"- 类型：{'视频' if activity_type == 'video_playback' else '浏览器或未分类媒体（未确认是音乐）'}",
            f"- 标题：{title}；状态：{status}",
            f"- 采样时进度：{progress or '未知'} / {duration or '未知'}；采样 Unix 秒：{captured_at:.3f}",
        ])
    if activity_type not in {"audio_playback", "vocal_performance"}:
        return ""

    title = sanitize_desktop_context_text(activity.get("title"), 120) or "未命名音频"
    source_id = sanitize_desktop_context_text(activity.get("source_id") or activity.get("handle"), 60)
    status = str(activity.get("status") or "").strip().lower() or "unknown"
    source_kind = str(activity.get("source_kind") or activity.get("sourceKind") or "").strip().lower()
    is_external_system_media = source_kind == "system_media" or activity.get("system_media") is True
    progress = format_activity_time(activity.get("progress_seconds"))
    duration = format_activity_time(activity.get("duration_seconds"))

    status_label = {
        "ready": "已放在手边，尚未播放",
        "running": "正在播放",
        "paused": "已暂停",
        "interrupted": "因主人发来消息已暂停",
        "stopped": "已停止",
        "completed": "已播放结束",
    }.get(status, status or "未知")

    lines = [
        "【当前桌宠活动】",
        f"- 类型：{'角色表演/唱歌' if activity_type == 'vocal_performance' else '普通音频播放'}",
        f"- 音频：{title}" + (f"（{source_id}）" if source_id else ""),
        f"- 状态：{status_label}",
    ]
    if progress:
        timing = f"进度 {progress}"
        if duration:
            timing += f" / {duration}"
        lines.append(f"- {timing}")
    if activity_type == "audio_playback":
        queue_count = coerce_activity_int(activity.get("queue_count") or activity.get("queueCount"))
        queue_index = coerce_activity_int(activity.get("queue_index") or activity.get("queueIndex"))
        if queue_count > 1:
            if queue_index > 0:
                lines.append(f"- 队列：第 {queue_index} 首 / 共 {queue_count} 首")
            next_title = sanitize_desktop_context_text(
                activity.get("next_title") or activity.get("nextTitle"),
                80,
            )
            if next_title:
                lines.append(f"- 下一首：{next_title}")
        lyric_current = sanitize_desktop_context_text(
            activity.get("lyric_current") or activity.get("lyricCurrent"),
            120,
        )
        lyric_previous = sanitize_desktop_context_text(
            activity.get("lyric_previous") or activity.get("lyricPrevious"),
            100,
        )
        lyric_next = sanitize_desktop_context_text(
            activity.get("lyric_next") or activity.get("lyricNext"),
            100,
        )
        if lyric_current:
            lines.append(f"- 当前歌词：{lyric_current}")
        elif lyric_next:
            lines.append(f"- 下一句歌词：{lyric_next}")
        if lyric_previous:
            lines.append(f"- 上一句歌词：{lyric_previous}")
        if lyric_next and lyric_current:
            lines.append(f"- 下一句歌词：{lyric_next}")
    lines.append(
        "- 来源：" + ("系统播放器；control_tool: system_media_control" if is_external_system_media
                     else "桌宠播放器；control_tool: local_music_control")
    )
    activity_prompt = "\n".join(lines)
    timeline_prompt = music_context.timeline_prompt if music_context is not None else ""
    if music_context is not None and is_external_system_media and not any(activity.get(key) for key in (
        "lyric_current", "lyricCurrent", "lyric_next", "lyricNext")):
        timeline_prompt = build_system_media_no_lyrics_prompt(activity)
    co_listen_prompt = build_co_listen_memory_prompt(music_context.co_listen) if music_context is not None else ""
    return merge_extra_user_context(activity_prompt, timeline_prompt, co_listen_prompt)


def build_system_media_no_lyrics_prompt(activity: dict[str, Any]) -> str:
    lyric_status = str(activity.get("lyric_status") or activity.get("lyricStatus") or "").strip().lower()
    lyric_reason = str(activity.get("lyric_reason") or activity.get("lyricReason") or "").strip().lower()
    lines = ["【当前音乐位置】"]
    if lyric_status == "low-confidence":
        lines.append("- 歌词：匹配可信度不足。")
    elif lyric_status == "not-found":
        lines.append("- 暂时没有找到这首歌的同步歌词。")
    elif lyric_status == "disabled":
        lines.append("- 在线歌词检索已关闭。")
    elif lyric_status == "unavailable":
        reason_hint = "provider 不可用" if lyric_reason else "歌词线索暂不可用"
        lines.append(f"- 歌词：{reason_hint}。")
    else:
        lines.append("- 歌词线索还没准备好，当前还不能确定唱到哪一句。")
    return "\n".join(lines)


def format_activity_time(value: Any) -> str:
    try:
        seconds = max(0, int(round(float(value))))
    except Exception:
        return ""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
