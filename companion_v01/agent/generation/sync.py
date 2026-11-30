"""Run synchronous generation attempts and existing reply recovery."""

from __future__ import annotations

from typing import Any

from companion_v01.prompts.contracts import ContextRequest
from ...model_runtime.parsing import document_facts
from ...model_runtime.retry import request_attempt_reason, current_request_budget
from .retry import scoped_generation


class GenerationSyncMixin:
    """Preserve synchronous provider decisions and retry limits."""

    @scoped_generation
    def _generate_model_response(self, *, inputs: ContextRequest) -> dict[str, Any]:
        unavailable = self._multimodal_unavailable_short_circuit(inputs.execution_target)
        if unavailable is not None:
            return unavailable
        request = self._prepare_generation_request(inputs=inputs)
        if request.failure_output is not None:
            return request.failure_output
        generation_context = request.generation_context
        model_client = request.agent_config.model_client if request.agent_config is not None else self.llm
        max_attempts = self._generation_max_attempts()
        prompt_cache_key = self._generation_cache_key(generation_context)
        self._register_cache_usage_scope(prompt_cache_key, generation_context, inputs.client_context)
        normalized: dict[str, Any] = {}
        provider_output_raw = ""
        retry_feedback = ""
        transport_failures = 0
        attempt = 1
        sends = 0
        while attempt <= max_attempts:
            # A malformed decision retries against the same context and tool
            # surface. A legal tool call is a decision, not damaged final text.
            retry_mode = attempt > 1
            retry_note = (
                self._generation_retry_note(
                    previous_feedback=retry_feedback,
                )
                if retry_mode
                else ""
            )
            request_kwargs = self._build_generation_request_kwargs(
                **request.provider_inputs(prompt_cache_key=prompt_cache_key, retry_note=retry_note),
            )
            if request.agent_config is not None and retry_note:
                from .text import TEXT_RETRY_NOTE
                request_kwargs = self._build_generation_request_kwargs(**request.provider_inputs(
                    prompt_cache_key=prompt_cache_key, retry_note=TEXT_RETRY_NOTE))
            # A transient failure repeats this exact payload/mode. Format feedback
            # advances only after a successful transport with unusable content.
            first_send = True
            while True:
                sends += 1
                with request_attempt_reason("format_repair" if retry_mode and first_send else "request"):
                    if request.agent_config is not None:
                        from .text import call_text_result
                        call_result = call_text_result(model_client, request_kwargs)
                    elif request.is_character_markup:
                        call_result = model_client.call_chat_json_result(
                            **request_kwargs,
                            markup_output=True,
                            expect_voice=request.expect_voice_output,
                        )
                    else:
                        call_result = model_client.call_chat_json_result(**request_kwargs)
                if not call_result.error or (call_result.failure is None and call_result.error == "response_truncated"):
                    break
                first_send = False
                transport_failures += 1
                decision = self._generation_retry_decision(call_result.failure, failure_number=transport_failures)
                # The actual SDK ledger is authoritative. The iteration guard
                # also bounds malformed test/client implementations with no sends.
                if decision.action != "retry" or sends >= current_request_budget().max_requests:
                    return self._generation_failure_handoff(call_result.failure, decision)
                self._wait_generation_retry(decision, call_result.failure)
            result = call_result.parsed
            provider_output_raw = str(getattr(call_result, "raw_text", "") or "")
            facts = document_facts(call_result)
            external_text = facts.external_text
            call_error = str(getattr(call_result, "error", "") or "").strip()
            failure = self._generation_provider_failure(call_result.failure)
            if failure is not None:
                return failure
            parse_fallback = call_result.fallback_used
            normalized = self._normalize_generation_attempt(
                request=request,
                raw_result=result,
                result=call_result,
                parse_fallback=parse_fallback,
            )
            self._attach_tool_execution_receipts(normalized, generation_context)
            self._attach_nonfatal_memcore_failure(
                normalized,
                generation_context.get("memcore_projection_recovery")
                or generation_context.get("memcore_request_projection_failure"),
            )
            terminal_output = self._generation_attempt_terminal_output(
                normalized=normalized,
                parse_fallback=parse_fallback,
                provider_output_raw=provider_output_raw,
                external_text=external_text,
                **request.output_inputs(),
            )
            if terminal_output is not None:
                return terminal_output
            retry_feedback = self._generation_retry_feedback(
                raw_result=result,
                normalized=normalized,
                parse_fallback=parse_fallback,
                provider_output_raw=provider_output_raw,
                external_text=external_text,
            )
            self._log_generation_retry(
                prompt_scope=str(generation_context.get("prompt_scope") or ""),
                attempt=attempt,
                feedback=retry_feedback,
                raw_result=result,
                provider_output_raw=provider_output_raw,
                finish_reason=getattr(call_result, "finish_reason", ""),
                native_finish_reason=getattr(call_result, "native_finish_reason", ""),
            )
            if attempt < max_attempts and hasattr(self.llm, "record_metric"):
                self.llm.record_metric("chat_final_response_retries")
            attempt += 1
        # Every structured generation failed. A legal tool call still continues
        # the ordinary tool loop. Otherwise one final same-context plain-text
        # generation (no JSON requirement, tool calls disabled) delivers the
        # model's own text; the host wraps presentation defaults. Only when every
        # provider call was unreachable do we emit an explicit service failure
        # notification instead of pretending the model answered.
        if self._output_has_tool_call(normalized):
            if provider_output_raw:
                normalized["_provider_output_raw"] = provider_output_raw
            return normalized
        if request.agent_config is not None:
            # All text/native attempts use the same provider retry policy. Do not
            # switch a plain session onto the character's JSON repair protocol.
            return self._final_service_failure_output(reason="provider_unreachable" if transport_failures >= max_attempts
                                                      else "model_response_incomplete")
        if (
            self._is_retryable_generation_output(normalized)
            or retry_feedback in {"json_external_text", "history_record_output"}
        ):
            recovered = self._recover_generation_plain_text(
                **request.recovery_inputs(prompt_cache_key=prompt_cache_key),
            )
            if recovered is not None:
                self._attach_nonfatal_memcore_failure(
                    recovered,
                    generation_context.get("memcore_projection_recovery")
                    or generation_context.get("memcore_request_projection_failure"),
                )
                return recovered
            if transport_failures >= max_attempts and max_attempts > 0:
                self._record_final_service_failure_metric()
                return self._final_service_failure_output(reason="provider_unreachable")
            normalized["_transient_final_failure"] = True
            normalized.pop("_provider_output_raw", None)
        else:
            if provider_output_raw:
                normalized["_provider_output_raw"] = provider_output_raw
        return normalized
