"""One explicitly unsupported stream may use the equivalent nonstream request."""
from __future__ import annotations

from typing import Any, Generator

from ...tools.protocol.invocation import NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD
from ...model_runtime.parsing import document_facts
from ...model_runtime.retry import current_request_budget, request_attempt_reason
from .contracts import GenerationJSONAttempt, GenerationRequest, GenerationStreamFallback


class GenerationFallbackMixin:
    """Compatibility only; temporary transport failures never select this path."""

    def _call_generation_json_attempt(
        self,
        request_kwargs: dict[str, Any],
        *,
        agent_config=None,
        markup_output: bool = False,
        expect_voice: bool = False,
    ) -> GenerationJSONAttempt:
        if agent_config:
            from .text import call_text_result
            result = call_text_result(agent_config.model_client, request_kwargs)
        elif markup_output:
            result = self.llm.call_chat_json_result(
                **request_kwargs,
                markup_output=True,
                expect_voice=expect_voice,
            )
        else:
            result = self.llm.call_chat_json_result(**request_kwargs)
        error = result.error.strip()
        return GenerationJSONAttempt(result=result, parsed=result.parsed, error=error,
            provider_output_raw=result.raw_text, parse_fallback=result.fallback_used,
            transport_failure=bool(error and error != "response_truncated"))

    def _recover_generation_stream_transport(
        self, *, request: GenerationRequest, request_kwargs: dict[str, Any], stream_rate_limited: bool,
    ) -> Generator[dict[str, Any], None, GenerationStreamFallback]:
        self._record_generation_metric("chat_stream_nonstream_fallbacks")
        failures = 0
        for send in range(current_request_budget().max_requests):
            yield {"type": "turn_progress", "phase": "retrying_model", "transport": "nonstream"}
            # Only the first switch is compatibility. Later temporary failures
            # remain nonstream with the same payload/cache identity and budget.
            with request_attempt_reason("compatibility" if send == 0 else "request"):
                attempt = self._call_generation_json_attempt(
                    request_kwargs,
                    agent_config=request.agent_config,
                    markup_output=request.is_character_markup,
                    expect_voice=request.expect_voice_output,
                )
            facts = document_facts(attempt.result)
            if not attempt.transport_failure:
                break
            failures += 1
            decision = self._generation_retry_decision(attempt.result.failure, failure_number=failures)
            if decision.action != "retry" or send + 1 >= current_request_budget().max_requests:
                return GenerationStreamFallback({}, attempt.provider_output_raw, True, False,
                    failure_output=self._generation_failure_handoff(attempt.result.failure, decision))
            self._wait_generation_retry(decision, attempt.result.failure)
        normalized = self._normalize_generation_attempt(request=request, raw_result=attempt.parsed,
            result=attempt.result, parse_fallback=attempt.parse_fallback)
        self._attach_tool_execution_receipts(normalized, request.generation_context)
        if normalized.get(NATIVE_TOOL_CALL_FIELD) or normalized.get(NATIVE_TOOL_CALLS_FIELD):
            preface = str(normalized.get("speech") or "").strip()
            if preface:
                normalized["_native_preface_text"] = preface
        terminal = self._generation_attempt_terminal_output(normalized=normalized,
            parse_fallback=attempt.parse_fallback, provider_output_raw=attempt.provider_output_raw,
            external_text=facts.external_text,
            **request.output_inputs())
        self._record_generation_metric("chat_stream_nonstream_recoveries" if terminal is not None
                                       else "chat_stream_nonstream_fallback_failures")
        return GenerationStreamFallback(normalized=terminal if terminal is not None else normalized,
            provider_output_raw=attempt.provider_output_raw, transport_failure=False,
            recovered=terminal is not None, external_text=facts.external_text)
