"""Normalize the existing runtime values and reasoning controls."""
from __future__ import annotations

from typing import Any


REASONING_EFFORT_VALUES = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})

THINKING_MODE_VALUES = frozenset({"default", "auto", "enabled", "disabled"})


def normalize_reasoning_effort(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in REASONING_EFFORT_VALUES else ""


def normalize_thinking_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in THINKING_MODE_VALUES else ""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _configured(api_key: str, base_url: str, model: str, protocol: str) -> bool:
    return bool(base_url and model and (protocol == "ollama" or api_key))


def _overlay_value(key: str, value: Any) -> Any:
    if key == "llm_thinking_mode":
        raw = str(value or "").strip()
        normalized = normalize_thinking_mode(raw)
        if not normalized:
            raise ValueError("bot_settings_thinking_mode_invalid")
        return normalized
    if key in {"llm_reasoning_effort", "llm_aux_reasoning_effort", "llm_chat_reasoning_effort"}:
        raw = str(value or "").strip()
        normalized = normalize_reasoning_effort(raw)
        if raw and not normalized:
            raise ValueError(f"bot_settings_reasoning_effort_invalid:{key}")
        return normalized
    if key in {
        "vision_enabled",
        "vision_auto_scene_observe",
        "vision_auto_outfit_observe",
        "image_generation_enabled",
        "prompt_cache_hints_enabled",
        "prompt_cache_hints_force",
        "streaming_tts_enabled",
        "gpt_sovits_streaming_mode",
        "asr_vad_filter",
        "fun_asr_realtime_enabled",
        "chat_supports_images",
    }:
        if not isinstance(value, bool):
            raise ValueError(f"bot_settings_boolean_required:{key}")
        return value
    if key in {
        "vision_max_image_bytes",
        "llm_context_window",
        "llm_auto_compact_token_limit",
        "llm_chat_max_output_tokens",
        "qq_voice_max_segments",
        "gpt_sovits_batch_size",
        "fun_asr_sample_rate",
        "fun_asr_max_sentence_silence",
    }:
        if value is None and key == "gpt_sovits_batch_size":
            return None
        parsed = int(value)
        if key == "vision_max_image_bytes":
            return max(128 * 1024, parsed)
        if key == "qq_voice_max_segments":
            return max(1, min(10, parsed))
        if key == "fun_asr_sample_rate":
            return max(8000, min(192000, parsed))
        if key == "fun_asr_max_sentence_silence":
            return max(200, min(6000, parsed))
        return max(0, parsed)
    if key in {
        "chat_request_timeout",
        "vision_request_timeout",
        "gpt_sovits_tts_timeout_seconds",
        "asr_max_upload_mb",
        "openai_compat_asr_timeout_seconds",
        "gpt_sovits_speed_factor",
        "gpt_sovits_fragment_interval",
    }:
        if value is None and key in {"gpt_sovits_speed_factor", "gpt_sovits_fragment_interval"}:
            return None
        parsed = float(value)
        if key == "chat_request_timeout":
            return max(5.0, min(600.0, parsed))
        if key in {"vision_request_timeout", "gpt_sovits_tts_timeout_seconds", "openai_compat_asr_timeout_seconds"}:
            return max(1.0, parsed)
        return max(0.1, parsed) if key == "asr_max_upload_mb" else parsed
    if key in {"gpt_sovits_parallel_infer", "gpt_sovits_split_bucket"}:
        return _optional_bool(value)
    if key == "qq_tts_profile_user_id":
        return _safe_profile_id(value)
    if key == "vision_request_timeout":
        return max(1.0, float(value))
    text = _text(value)
    if key == "prompt_cache_namespace":
        return text or "akane"
    if key == "prompt_cache_retention":
        return text.lower()
    if key in {"vision_prompt_version", "vision_api_protocol"}:
        return text or ("v1" if key == "vision_prompt_version" else "auto")
    return text


def _optional_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError("bot_settings_boolean_required")


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _safe_profile_id(value: Any) -> str:
    import re

    raw = _text(value)
    if raw.lower() in {"conversation", "context", "current"}:
        return raw.lower()
    return raw if raw and re.fullmatch(r"[A-Za-z0-9_.-]+", raw) else "master"
