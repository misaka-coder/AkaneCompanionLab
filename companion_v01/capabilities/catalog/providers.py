"""Project existing platform, media, ASR and TTS provider availability."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from typing import Any, Mapping
from companion_v01.music.lyrics.provider import build_music_lyrics_provider_status
from .projection import _project_catalog_entry


def _build_provider_entries(
    *,
    config_module: Any = None,
    tts_client: Any = None,
    settings: Any = None,
    local_media_executor: Any = None,
    lyrics_services=(),
) -> list[dict[str, Any]]:
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    faster_whisper_available = importlib.util.find_spec("faster_whisper") is not None
    local_media_status: dict[str, Any] = {}
    if local_media_executor is not None:
        try:
            local_media_status = dict(local_media_executor.capability_status() or {})
        except Exception:
            local_media_status = {}
    local_asr_status = (
        local_media_status.get("asr") if isinstance(local_media_status.get("asr"), Mapping) else {}
    )
    local_rvc_status = (
        local_media_status.get("rvc") if isinstance(local_media_status.get("rvc"), Mapping) else {}
    )

    tts_status = "ready" if tts_client is not None else "disabled"
    tts_reason = "" if tts_client is not None else "tts_client_unavailable"
    system_media_ready = sys.platform == "win32"
    lyrics_status = build_music_lyrics_provider_status(config_module, services=lyrics_services)
    entries = [
        {
            "id": "provider.music.system_media",
            "kind": "provider",
            "type": "music_perception_provider",
            "source": "tauri_bridge",
            "adapter": "winrt_smtc",
            "executionMode": "internal",
            "name": "系统媒体感知",
            "enabled": system_media_ready,
            "status": "ready" if system_media_ready else "unavailable",
            "reason": "" if system_media_ready else "unsupported_platform",
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["desktop_pet"],
            "summary": "读取系统正在播放的歌曲和进度",
        },
        {
            "id": "provider.music.system_media_control",
            "kind": "provider",
            "type": "music_playback_provider",
            "source": "tauri_bridge",
            "adapter": "winrt_smtc",
            "executionMode": "internal",
            "name": "系统媒体控制",
            "enabled": system_media_ready,
            "status": "ready" if system_media_ready else "unavailable",
            "reason": "" if system_media_ready else "unsupported_platform",
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["desktop_pet"],
            "summary": "请求当前系统播放器播放、暂停、停止、上一首或下一首",
        },
        {
            "id": "provider.music.lyrics.online",
            "kind": "provider",
            "type": "music_lyrics_provider",
            "source": "plugin_service",
            "adapter": "music_lyrics.v1",
            "executionMode": "plugin",
            "serviceProviderId": lyrics_status["serviceProviderId"],
            "name": "在线歌词检索",
            "enabled": bool(lyrics_status.get("enabled")),
            "status": str(lyrics_status.get("status") or "unavailable"),
            "reason": str(lyrics_status.get("reason") or ""),
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["desktop_pet"],
            "summary": "根据歌名和歌手搜索同步歌词",
        },
        {
            "id": "provider.tts.edge",
            "kind": "provider",
            "type": "tts_provider",
            "source": "builtin",
            "adapter": "edge_tts",
            "executionMode": "internal",
            "name": "Edge TTS",
            "enabled": tts_client is not None,
            "status": tts_status,
            "reason": tts_reason,
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["voice", "desktop_pet"],
            "config": {
                "voice": _runtime_value(settings, config_module, "tts_voice", "TTS_VOICE", "zh-CN-XiaoxiaoNeural"),
                "streaming": bool(
                    _runtime_value(settings, config_module, "streaming_tts_enabled", "STREAMING_TTS_ENABLED", True)
                ),
            },
        },
        {
            "id": "provider.voice.text_only",
            "kind": "provider",
            "type": "tts_provider",
            "source": "builtin",
            "adapter": "text_only",
            "executionMode": "internal",
            "name": "文字气泡兜底",
            "enabled": True,
            "status": "ready",
            "reason": "",
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["voice", "desktop_pet"],
            "fallbackOnly": True,
            "summary": "语音不可用时仍显示文本回复",
        },
        {
            "id": "provider.media.ffmpeg",
            "kind": "provider",
            "type": "asset_processor",
            "source": "external_executor",
            "adapter": "ffmpeg",
            "executionMode": "external",
            "name": "FFmpeg",
            "enabled": bool(ffmpeg_path),
            "status": "ready" if ffmpeg_path else "missing_executor",
            "reason": "" if ffmpeg_path else "ffmpeg_not_found",
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["workspace", "media"],
        },
        {
            "id": "provider.media.ffprobe",
            "kind": "provider",
            "type": "asset_processor",
            "source": "external_executor",
            "adapter": "ffprobe",
            "executionMode": "external",
            "name": "FFprobe",
            "enabled": bool(ffprobe_path),
            "status": "ready" if ffprobe_path else "missing_executor",
            "reason": "" if ffprobe_path else "ffprobe_not_found",
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["workspace", "media"],
        },
        {
            "id": "provider.asr.local_media_executor",
            "kind": "provider",
            "type": "asr_provider",
            "source": "external_executor",
            "adapter": "local_media_executor",
            "executionMode": "external",
            "name": "本机 Whisper 转写",
            "enabled": bool(local_asr_status.get("ready")),
            "status": "ready" if bool(local_asr_status.get("ready")) else "missing_executor",
            "reason": (
                ""
                if bool(local_asr_status.get("ready"))
                else str(local_asr_status.get("reason") or "local_media_executor_unavailable")
            ),
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["voice", "workspace", "desktop_pet", "qq_text"],
            "config": {"model": str(local_asr_status.get("model") or "")},
        },
        {
            "id": "provider.asr.faster_whisper",
            "kind": "provider",
            "type": "asr_provider",
            "source": "builtin",
            "adapter": "faster_whisper",
            "executionMode": "internal",
            "name": "faster-whisper ASR",
            "enabled": bool(faster_whisper_available and ffmpeg_path),
            "status": _asr_status(faster_whisper_available=faster_whisper_available, ffmpeg_path=ffmpeg_path),
            "reason": _asr_reason(faster_whisper_available=faster_whisper_available, ffmpeg_path=ffmpeg_path),
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["voice", "workspace", "desktop_pet"],
            "config": {
                "model": _runtime_value(
                    settings,
                    config_module,
                    "asr_whisper_model_size",
                    "ASR_WHISPER_MODEL_SIZE",
                    _safe_config_value(config_module, "WHISPER_MODEL_SIZE", "small"),
                ),
                "language": _runtime_value(settings, config_module, "asr_language", "ASR_LANGUAGE", "zh"),
            },
        },
        {
            "id": "provider.asr.text_input",
            "kind": "provider",
            "type": "asr_provider",
            "source": "builtin",
            "adapter": "text_input",
            "executionMode": "internal",
            "name": "文本输入兜底",
            "enabled": True,
            "status": "ready",
            "reason": "",
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["voice", "desktop_pet"],
            "fallbackOnly": True,
            "summary": "语音输入不可用时继续使用文本输入",
        },
        {
            "id": "provider.voice_conversion.rvc.local_executor",
            "kind": "provider",
            "type": "voice_conversion_provider",
            "source": "external_executor",
            "adapter": "local_media_executor",
            "executionMode": "external",
            "name": "本机 RVC",
            "enabled": bool(local_rvc_status.get("ready")),
            "status": "ready" if bool(local_rvc_status.get("ready")) else "missing_executor",
            "reason": (
                ""
                if bool(local_rvc_status.get("ready"))
                else str(local_rvc_status.get("reason") or "local_media_executor_unavailable")
            ),
            "risk": "medium",
            "requiresConfirmation": False,
            "usedBy": ["workspace", "qq_text", "desktop_pet"],
            "config": {"modelCount": max(0, int(local_rvc_status.get("modelCount") or 0))},
        },
    ]
    return [_project_catalog_entry(entry) for entry in entries]


def _asr_status(*, faster_whisper_available: bool, ffmpeg_path: str | None) -> str:
    if not faster_whisper_available:
        return "missing_executor"
    if not ffmpeg_path:
        return "missing_executor"
    return "ready"


def _asr_reason(*, faster_whisper_available: bool, ffmpeg_path: str | None) -> str:
    if not faster_whisper_available:
        return "faster_whisper_not_found"
    if not ffmpeg_path:
        return "ffmpeg_not_found"
    return ""


def _safe_config_value(config_module: Any, name: str, default: Any) -> Any:
    if config_module is None:
        return default
    value = getattr(config_module, name, default)
    if value is None:
        return default
    return value


def _runtime_value(settings: Any, config_module: Any, field_name: str, config_name: str, default: Any) -> Any:
    if settings is not None and hasattr(settings, field_name):
        value = getattr(settings, field_name)
        return default if value is None else value
    return _safe_config_value(config_module, config_name, default)
