"""Run streaming generation attempts with request-owned display state."""

from __future__ import annotations

from typing import Any, Generator

from companion_v01.prompts.contracts import ContextRequest
from ...model_runtime.parsing import document_facts
from .contracts import GenerationRequest, GenerationStreamState
from .retry import scoped_generation
from ...model_runtime.retry import current_request_budget, request_attempt_reason, RetryDecision


class GenerationStreamMixin:
    """Coordinate attempts, preserving event order and bounded recovery."""

    @scoped_generation
    def _stream_model_response(self, *, inputs: ContextRequest) -> Generator[dict[str, Any], None, dict[str, Any]]:
        unavailable = self._multimodal_unavailable_short_circuit(inputs.execution_target)
        if unavailable is not None:
            return unavailable
        request = self._prepare_generation_request(inputs=inputs)
        if request.failure_output is not None:
            return request.failure_output
        # Announce the real speaker, then run the attempts to completion.
        speaker_identity = {"assistant_name": request.agent_config.scope.label} if request.agent_config else self._resolve_turn_speaker_identity(
            inputs.client_context,
            inputs.character_pack_id,
        )
        yield {
            "type": "turn_start",
            "speaker": speaker_identity["assistant_name"],
        }
        return (yield from self._execute_generation_stream(request))

    def _stream_attempt_retry_note(
        self,
        state: GenerationStreamState,
        *,
        context: dict[str, Any],
        retry_mode: bool,
        delivered_before: list[str],
        units_before: list[dict[str, Any]],
    ) -> str:
        """The feedback a repeated attempt carries: earlier text, else the last reason."""
        if not retry_mode:
            return ""
        if context.get("assistant_output_format") == "text":
            from .text import TEXT_RETRY_NOTE
            return TEXT_RETRY_NOTE
        if not delivered_before and not units_before:
            return self._generation_retry_note(previous_feedback=state.retry_feedback)
        return self._stream_generation_recovery_feedback(
            delivered_before or [unit["text"] for unit in units_before],
        )

    def _record_stream_attempt_facts(self, state: GenerationStreamState, result: Any) -> str:
        """Record what this attempt really produced, before deciding on recovery.

        Returns the provider error text; a transport failure keeps the partial
        display state so failure settlement can preserve it without replay.
        """
        error = str(getattr(result, "error", "") or "").strip()
        state.provider_output_raw = str(getattr(result, "raw_text", "") or "")
        facts = document_facts(result)
        state.external_text = facts.external_text
        if error:
            state.transport_failures += 1
            state.stream_error = error
            state.stream_partial = {
                "emotion": str(getattr(result, "latest_emotion", "") or ""),
                "speech": str(getattr(result, "latest_speech", "") or ""),
            }
        return error

    def _accept_stream_terminal_output(
        self,
        state: GenerationStreamState,
        terminal: dict[str, Any],
        *,
        retry_mode: bool,
        delivered_before: list[str],
        units_before: list[dict[str, Any]],
    ) -> None:
        """Accept a deliverable attempt and drop the earlier attempt's failure."""
        state.normalized = self._merge_streamed_reply(
            terminal,
            delivered_segments=delivered_before if retry_mode else [],
            delivered_utterances=units_before if retry_mode and (
                state.had_speech_units or isinstance(terminal.get("utterances"), list)
            ) else [],
        )
        if self._output_has_tool_call(state.normalized) and len(state.delivered_segments) > len(
            delivered_before
        ):
            state.normalized["_native_preface_streamed"] = True
        state.stream_error = ""
        state.stream_partial = {}
        state.retry_feedback = ""
        state.terminal_accepted = True

    def _recover_stream_transport_failure(
        self,
        state: GenerationStreamState,
        *,
        request: GenerationRequest,
        request_kwargs: dict[str, Any],
        stream_rate_limited: bool,
    ) -> Generator[dict[str, Any], None, dict[str, Any] | None]:
        """An explicitly unsupported stream may try equivalent nonstream once.

        Returns the failure output when the provider is really unreachable,
        otherwise None and the state carries the recovered attempt facts.
        """
        fallback = yield from self._recover_generation_stream_transport(
            request=request,
            request_kwargs=request_kwargs,
            stream_rate_limited=stream_rate_limited,
        )
        if fallback.failure_output is not None:
            return fallback.failure_output
        state.normalized = fallback.normalized
        state.provider_output_raw = fallback.provider_output_raw
        state.nonstream_transport_failure = fallback.transport_failure
        state.external_text = fallback.external_text
        if fallback.recovered:
            state.terminal_accepted = True
            state.stream_error = ""
            state.stream_partial = {}
            state.retry_feedback = ""
        return None

    def _execute_generation_stream(
        self,
        request: GenerationRequest,
    ) -> Generator[dict[str, Any], None, dict[str, Any]]:
        context = request.generation_context
        max_attempts = self._generation_max_attempts()
        cache_key = self._generation_cache_key(context)
        self._register_cache_usage_scope(cache_key, context, request.client_context)
        state = GenerationStreamState()
        format_attempt = 1
        request_kwargs = None
        for attempt in range(1, max_attempts + current_request_budget().max_requests + 1):
            retry_mode = format_attempt > 1
            if retry_mode:
                yield {"type": "turn_progress", "phase": "retrying_model", "attempt": attempt}
            state.attempts_made += 1
            delivered_before = list(state.delivered_segments)
            units_before = list(state.delivered_utterances)
            format_send = request_kwargs is None and retry_mode
            if request_kwargs is None:
                retry_note = self._stream_attempt_retry_note(
                    state, context=context, retry_mode=retry_mode,
                    delivered_before=delivered_before, units_before=units_before,
                )
                request_kwargs = self._build_generation_request_kwargs(
                    **request.provider_inputs(prompt_cache_key=cache_key, retry_note=retry_note),
                )
            # 1. Forward this attempt's events; only its returned facts are used here.
            with request_attempt_reason("format_repair" if format_send else "request"):
                forwarded = yield from self._forward_generation_attempt(
                    request=request, request_kwargs=request_kwargs,
                    delivered_segments=state.delivered_segments, retry_mode=retry_mode,
                )
            result = forwarded.result
            parse_fallback = result.fallback_used
            error = self._record_stream_attempt_facts(state, result)
            presented = bool(forwarded.had_speech_chunk or state.delivered_segments
                or forwarded.delivered_utterances or forwarded.had_speech_units
                or result.partial_tool_arguments)
            if error and not (result.failure is None and error == "response_truncated"):
                decision = self._generation_retry_decision(result.failure, failure_number=state.transport_failures)
                if presented:
                    yield {"type": "stream_error", "message": "partial_not_resumable", "partial": {}}
                    return self._preserve_failed_stream_partial(state, result, forwarded, decision)
                if result.failure and result.failure.compatibility == "stream_unsupported":
                    failure_output = yield from self._recover_stream_transport_failure(
                        state, request=request, request_kwargs=request_kwargs, stream_rate_limited=False)
                    if failure_output is not None:
                        return failure_output
                    break
                if decision.action != "retry" or attempt >= current_request_budget().max_requests:
                    yield {"type": "stream_error", "message": decision.reason, "partial": {}}
                    return self._generation_failure_handoff(result.failure, decision)
                yield {"type": "turn_progress", "phase": "retrying_model", "attempt": attempt + 1,
                       "reason": decision.reason, "delay_s": decision.delay_s}
                self._wait_generation_retry(decision, result.failure)
                continue
            # 2. Decide whether this attempt is deliverable as-is.
            state.normalized = self._normalize_generation_attempt(
                request=request,
                raw_result=getattr(result, "parsed", None),
                result=result,
                parse_fallback=parse_fallback,
            )
            self._attach_tool_execution_receipts(state.normalized, context)
            preface_text = str(getattr(result, "native_preface_text", "") or "").strip()
            if preface_text:
                state.normalized["_native_preface_text"] = preface_text
            terminal = (
                None
                if error
                else self._generation_attempt_terminal_output(
                    normalized=state.normalized,
                    parse_fallback=parse_fallback,
                    provider_output_raw=state.provider_output_raw,
                    external_text=state.external_text,
                    **request.output_inputs(),
                )
            )
            if terminal is not None:
                self._accept_stream_terminal_output(
                    state,
                    terminal,
                    retry_mode=retry_mode,
                    delivered_before=delivered_before,
                    units_before=units_before,
                )
                break
            if presented:
                yield {"type": "stream_error", "message": "partial_not_resumable", "partial": {}}
                return self._preserve_failed_stream_partial(state, result, forwarded,
                    RetryDecision("finish", "format_repair_failed"))
            # 3. Undeliverable output: keep what was shown, then retry or recover.
            state.delivered_utterances = self._merge_delivered_utterances(
                state.delivered_utterances, forwarded.delivered_utterances,
            )
            state.had_speech_units |= forwarded.had_speech_units
            state.retry_feedback = self._generation_retry_feedback(
                raw_result=getattr(result, "parsed", None),
                normalized=state.normalized,
                parse_fallback=parse_fallback,
                provider_output_raw=state.provider_output_raw,
                external_text=state.external_text,
            )
            if not error:
                self._log_generation_retry(
                    prompt_scope=str(context.get("prompt_scope") or ""),
                    attempt=attempt,
                    feedback=state.retry_feedback,
                    raw_result=getattr(result, "parsed", None),
                    provider_output_raw=state.provider_output_raw,
                    finish_reason=getattr(result, "finish_reason", ""),
                    native_finish_reason=getattr(result, "native_finish_reason", ""),
                )
            if forwarded.had_speech_chunk:
                yield {
                    "type": "speech_reset",
                    "speech": "\n".join(state.delivered_segments),
                    "attempt": attempt,
                    "reason": "attempt_not_deliverable",
                }
            if format_attempt >= max_attempts:
                break
            format_attempt += 1
            request_kwargs = None
            self._record_generation_metric("chat_final_response_retries")
        return (yield from self._finish_generation_stream(request, state, prompt_cache_key=cache_key))

    def _preserve_failed_stream_partial(self, state, result, forwarded, decision):
        """Keep canonical visible text; never emit another delta or execute a fragment."""
        units = self._merge_delivered_utterances(state.delivered_utterances, forwarded.delivered_utterances)
        speech = str(result.latest_speech or "") or forwarded.speech_text or "\n".join(state.delivered_segments)
        output = {"speech": speech, "tool_call": None, "memory_metadata": {}}
        output["_service_failure"] = {"status": "unavailable", "reason": (
            "provider_timeout" if result.failure and result.failure.kind == "timeout" else "model_response_incomplete")}
        # Preserve the protocol actually presented. Legacy final reconciliation
        # uses canonical speech to fill only missing text (including open tails);
        # synthetic utterances would bypass that ledger and replay old sentences.
        if units and (state.had_speech_units or forwarded.had_speech_units):
            output["utterances"] = units
        return self._generation_failure_handoff(result.failure, decision, presented=True, output=output)

    def _settle_stream_outcome(
        self,
        state: GenerationStreamState,
        request: GenerationRequest,
        *,
        prompt_cache_key: str,
    ) -> Generator[dict[str, Any], None, None]:
        """Report the real error or preserve an already accepted terminal result."""
        # Forwarded events are never replayed during completion.
        if state.stream_error:
            yield {"type": "stream_error", "message": state.stream_error, "partial": state.stream_partial}
            if state.nonstream_transport_failure and state.transport_failures >= state.attempts_made:
                self._record_final_service_failure_metric()
                state.normalized = self._final_service_failure_output(reason="provider_unreachable")
            else:
                state.normalized["_transient_final_failure"] = True
                state.normalized.pop("_provider_output_raw", None)
            return
        if self._output_has_tool_call(state.normalized):
            if state.provider_output_raw:
                state.normalized["_provider_output_raw"] = state.provider_output_raw
            return
        if not (
            self._is_retryable_generation_output(state.normalized)
            or state.retry_feedback in {"json_external_text", "history_record_output"}
        ):
            if state.provider_output_raw:
                state.normalized["_provider_output_raw"] = state.provider_output_raw
            return
        recovered = self._recover_generation_plain_text(
            **request.recovery_inputs(prompt_cache_key=prompt_cache_key),
            delivered_speech_segments=state.delivered_segments,
        )
        if recovered is not None:
            state.normalized = self._merge_streamed_reply(
                recovered,
                delivered_segments=state.delivered_segments,
                delivered_utterances=state.delivered_utterances if state.had_speech_units else [],
            )
        elif state.transport_failures >= state.attempts_made and state.attempts_made > 0:
            self._record_final_service_failure_metric()
            state.normalized = self._final_service_failure_output(reason="provider_unreachable")
        else:
            state.normalized["_transient_final_failure"] = True
            state.normalized.pop("_provider_output_raw", None)

    def _finish_generation_stream(
        self,
        request: GenerationRequest,
        state: GenerationStreamState,
        *,
        prompt_cache_key: str,
    ) -> Generator[dict[str, Any], None, dict[str, Any]]:
        if request.agent_config:
            if not state.terminal_accepted:
                return self._final_service_failure_output(reason="provider_unreachable" if state.stream_error else "model_response_incomplete")
            if state.provider_output_raw:
                state.normalized["_provider_output_raw"] = state.provider_output_raw
            self._attach_nonfatal_memcore_failure(state.normalized,
                request.generation_context.get("memcore_projection_recovery")
                or request.generation_context.get("memcore_request_projection_failure"))
            return state.normalized
        # 2. Settle the real outcome: report the error, keep a tool call, or recover.
        yield from self._settle_stream_outcome(state, request, prompt_cache_key=prompt_cache_key)
        context = request.generation_context
        self._attach_nonfatal_memcore_failure(
            state.normalized,
            context.get("memcore_projection_recovery") or context.get("memcore_request_projection_failure"),
        )
        return state.normalized
