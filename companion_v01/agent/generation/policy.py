"""Choose existing retry feedback and record an unusable generation attempt."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import config

from .constants import (
    GENERATION_EXTERNAL_TEXT_FEEDBACK,
    GENERATION_HISTORY_RECORD_FEEDBACK,
    GENERATION_RECOVERY_FEEDBACK,
)
from .decision import _is_history_reading_record

logger = logging.getLogger("akane.engine.final_response")


class GenerationPolicyMixin:
    """Distinguish usable speech, native decisions, and recoverable output."""

    @staticmethod
    def _generation_max_attempts() -> int:
        """One shared retry limit; the caller's context never changes it."""
        return max(1, int(getattr(config, "CHAT_MODEL_DECISION_MAX_ATTEMPTS", 3) or 3))

    @staticmethod
    def _generation_retry_note(
        *,
        previous_feedback: str = "",
    ) -> str:
        if previous_feedback == "json_external_text":
            return GENERATION_EXTERNAL_TEXT_FEEDBACK
        if previous_feedback == "history_record_output":
            return GENERATION_HISTORY_RECORD_FEEDBACK
        return GENERATION_RECOVERY_FEEDBACK

    @staticmethod
    def _generation_retry_feedback(
        *,
        raw_result: Any,
        normalized: Any,
        parse_fallback: bool,
        provider_output_raw: str = "",
        external_text: bool = False,
    ) -> str:
        if _is_history_reading_record(provider_output_raw):
            return "history_record_output"
        if external_text:
            return "json_external_text"
        if parse_fallback:
            return "json_parse_fallback"
        if not isinstance(raw_result, dict):
            return "result_not_object"
        if "speech" not in raw_result:
            return "speech_missing"
        raw_speech = raw_result.get("speech")
        if not isinstance(raw_speech, str):
            return "speech_wrong_type"
        if not raw_speech.strip():
            return "speech_empty"
        if not isinstance(normalized, dict) or not str(normalized.get("speech") or "").strip():
            return "speech_unusable"
        return "speech_not_deliverable"


    @staticmethod
    def _log_generation_retry(
        *,
        prompt_scope: str,
        attempt: int,
        feedback: str,
        raw_result: Any,
        provider_output_raw: str,
        finish_reason: str = "",
        native_finish_reason: str = "",
    ) -> None:
        raw_keys = sorted(str(key)[:80] for key in raw_result)[:24] if isinstance(raw_result, dict) else []
        raw_text = str(provider_output_raw or "")
        logger.warning(
            "final response unusable prompt_scope=%s attempt=%s reason=%s "
            "raw_type=%s raw_keys=%s raw_chars=%s raw_sha256=%s "
            "finish_reason=%s native_finish_reason=%s",
            str(prompt_scope or "default")[:80],
            attempt,
            feedback,
            type(raw_result).__name__,
            raw_keys,
            len(raw_text),
            hashlib.sha256(raw_text.encode("utf-8", errors="ignore")).hexdigest()[:16] if raw_text else "",
            finish_reason,
            native_finish_reason,
        )
