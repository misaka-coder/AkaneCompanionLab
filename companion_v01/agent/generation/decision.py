"""Classify tool decisions, usable replies, malformed output and provider fallback."""
from __future__ import annotations

import re
from typing import Any

from companion_v01.channels.protocol import ClientProtocolContext
from ...prompts.history.assistant import ASSISTANT_HISTORY_RECORD_HEADER, LEGACY_ASSISTANT_HISTORY_RECORD_HEADER
from charpack_core.resource_manifest import ResourceManifest
from ...tools.protocol.invocation import NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD
from ...model_runtime.parsing import speech_confirmed_in_raw


def _is_history_reading_record(value: Any) -> bool:
    """Recognize a copied display record, without inspecting JSON field values."""
    text = str(value or "").strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            text = "\n".join(lines[1:-1]).strip()
    if not text:
        return False
    header = text.splitlines()[0].strip()
    return header == LEGACY_ASSISTANT_HISTORY_RECORD_HEADER or bool(re.fullmatch(
        re.escape(ASSISTANT_HISTORY_RECORD_HEADER) + r"(?:（整体表情 .+）)?：", header,
    ))


class GenerationDecisionMixin:
    @staticmethod
    def _output_has_tool_call(output: Any) -> bool:
        if not isinstance(output, dict):
            return False
        return bool(
            output.get(NATIVE_TOOL_CALL_FIELD) or output.get(NATIVE_TOOL_CALLS_FIELD)
        )

    def _generation_attempt_terminal_output(
        self,
        *,
        normalized: dict[str, Any],
        parse_fallback: bool,
        provider_output_raw: str,
        external_text: bool,
        generation_context: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        client_context: ClientProtocolContext | None,
        resource_manifest: ResourceManifest | None,
        user_message: str,
        domain_profile_id: str,
    ) -> dict[str, Any] | None:
        """Classify one generation attempt as a tool decision or delivery.

        Returns a deliverable normalized dict, or `None` when the attempt
        must be retried with the same-context host feedback. The structural
        facts of this attempt's own document come from the parse layer, so the
        decision never re-scans the raw text. Shared by the streaming and
        non-streaming transports so both surfaces agree on the terminal
        semantics:
        - complete plain text without JSON structure is wrapped directly as
          `speech` with default presentation fields;
        - a legal Native tool call continues the ordinary tool loop (never recovery);
        - complete model speech is delivered (parse recovery included);
        Tool availability is controlled only by the caller's explicit
        allow_tool_call decision, never by the fact that this is a retry.
        """
        if generation_context.get("assistant_output_format") == "text":
            if not parse_fallback and (self._output_has_tool_call(normalized) or str(normalized.get("speech") or "").strip()):
                if provider_output_raw:
                    normalized["_provider_output_raw"] = provider_output_raw
                return normalized
            return None
        if not self._output_has_tool_call(normalized) and _is_history_reading_record(provider_output_raw):
            return None
        if not self._output_has_tool_call(normalized) and external_text:
            return None
        if not self._output_has_tool_call(normalized):
            wrapped = self._wrap_plain_text_reply(
                provider_output_raw=provider_output_raw,
                parse_fallback=parse_fallback,
                generation_context=generation_context,
                profile_user_id=profile_user_id,
                session_id=session_id,
                client_context=client_context,
                resource_manifest=resource_manifest,
                user_message=user_message,
                domain_profile_id=domain_profile_id,
            )
            if wrapped is not None:
                return wrapped
        if parse_fallback:
            if self._is_deliverable_parse_recovery(
                normalized,
                parse_fallback=True,
                provider_output_raw=provider_output_raw,
            ):
                self._record_generation_parse_recovery_metric()
                normalized.pop("_provider_fallback", None)
                if provider_output_raw:
                    normalized["_provider_output_raw"] = provider_output_raw
                return normalized
            # The host fallback speech is not a model answer.  Retry unless
            # the provider wire text proves the complete speech above.
            return None
        if self._output_has_tool_call(normalized):
            if provider_output_raw:
                normalized["_provider_output_raw"] = provider_output_raw
            return normalized
        if not self._is_retryable_generation_output(normalized):
            if provider_output_raw:
                normalized["_provider_output_raw"] = provider_output_raw
            return normalized
        return None

    def _is_deliverable_parse_recovery(
        self,
        output: Any,
        *,
        parse_fallback: bool,
        provider_output_raw: str,
    ) -> bool:
        """Accept only complete model-authored speech from malformed JSON.

        The streaming parser exposes ``speech`` only after its JSON string value
        is closed. The speech must be proven by the raw response; real Native
        tool carriers remain decisions, never parse-recovered final text.
        """

        if not parse_fallback or not isinstance(output, dict):
            return False
        if output.get("_deliberate_silence"):
            # A damaged JSON fragment does not prove completion of the compact
            # {"speech":""} decision protocol.
            return False
        if self._output_has_tool_call(output):
            return False
        if self._is_retryable_generation_output(output):
            # The provider-fallback marker is expected here.  Empty or
            # otherwise unusable speech remains retryable.
            if not output.get("_provider_fallback") or not str(output.get("speech") or "").strip():
                return False
        speech = str(output.get("speech") or "").strip()
        from ...replies.streaming.markup import looks_like_character_markup, parse_character_markup
        if looks_like_character_markup(provider_output_raw):
            parsed = parse_character_markup(provider_output_raw)
            parsed_speech = str((parsed or {}).get("speech") or "").strip()
            if not parsed_speech or "".join(speech.split()) not in "".join(parsed_speech.split()):
                return False
            return True
        if not speech_confirmed_in_raw(provider_output_raw, speech):
            return False
        return True

    def _is_retryable_generation_output(self, output: Any) -> bool:
        """True when the normalized output carries no deliverable final speech.

        A parse fallback no longer forces a retry by itself: complete model
        speech extracted from malformed wire text is deliverable. Native tool
        decisions are not retryable here either — they continue the ordinary tool
        loop. Retry count alone never changes tool permissions.
        """
        if not isinstance(output, dict):
            return True
        if output.get("_provider_fallback"):
            return True
        if self._output_has_tool_call(output):
            return False
        if output.get("_deliberate_silence"):
            return False
        text = str(output.get("speech") or "").strip()
        if not text:
            return True
        return False
