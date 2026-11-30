"""NDJSON and chat stream lifetimes, terminal results and cancellation cleanup."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Generator

from memcore import StreamingSpeechParser
from services import provider_continuation as continuation

from ...tools.protocol.invocation import NATIVE_REASONING_CONTENT_FIELD, NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD
from ..contracts import ChatJSONStreamResult, ModelBundle, NDJSONCallResult
from ..failures import provider_failure_fact, provider_failure_text
from ..parsing import _memory_metadata_truth, strip_body_provider_state
from ..requests.cancellation import ModelRequestCancelled
from ..diagnostics.observations import ProviderCallObservation, request_usage
from ..diagnostics.stream_timing import StreamTiming

logger = logging.getLogger("akane.llm_runtime")
timing_logger = logging.getLogger("akane.local_timing")


class StreamCallsMixin:
    """Methods use the state initialized by LLMRuntime."""

    def _record_stream_cache_metrics(self, response, usage_chunk, *, prompt_cache_key, model):
        # Usage is cumulative: one request contributes one final observation,
        # even when both the stream wrapper and multiple chunks expose it.
        if response is None:
            return
        source = response if getattr(response, "usage", None) is not None else usage_chunk
        usage = source.get("usage") if isinstance(source, dict) else getattr(source, "usage", None)
        resolved_model = source.get("model") if isinstance(source, dict) else getattr(source, "model", None)
        self._record_cache_metrics(
            {"model": resolved_model or model, "usage": usage}, prompt_cache_key=prompt_cache_key,
            requested_model=model)
        return source

    def _call_ndjson(
        self,
        *,
        bundle: ModelBundle,
        system_prompt: str,
        user_prompt: str,
        on_event: Callable[[dict[str, Any]], bool] | None,
        temperature: float,
        prompt_cache_key: str,
    ) -> NDJSONCallResult:
        import time

        events: list[dict[str, Any]] = []
        event_timings: list[dict[str, Any]] = []
        response: Any = None
        usage_chunk: Any = None
        buffer = ""
        start_at = time.perf_counter()
        stopped_early = False
        stop_event_type = ""
        error = ""
        failure = None
        try:
            response = self._create_completion(
                bundle=bundle,
                payload=self._build_completion_kwargs(
                    bundle=bundle,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    stream=True,
                    prompt_cache_key=prompt_cache_key,
                ),
            )
            for chunk in response:
                if (chunk.get("usage") if isinstance(chunk, dict) else getattr(chunk, "usage", None)) is not None:
                    usage_chunk = chunk
                text = self._extract_stream_text(chunk)
                if not text:
                    continue
                buffer += text
                buffer, parsed_events = self._drain_ndjson_buffer(buffer)
                for event in parsed_events:
                    events.append(event)
                    event_type = str(event.get("type") or "").strip().lower()
                    event_timings.append(
                        {
                            "index": len(events) - 1,
                            "type": event_type or "unknown",
                            "elapsed_ms": round((time.perf_counter() - start_at) * 1000, 1),
                        }
                    )
                    if on_event and on_event(event):
                        stopped_early = True
                        stop_event_type = event_type or "unknown"
                        break
                if stopped_early:
                    break

            tail_event = self._parse_ndjson_line(buffer) if not stopped_early else None
            if tail_event is not None:
                events.append(tail_event)
                event_type = str(tail_event.get("type") or "").strip().lower()
                event_timings.append(
                    {
                        "index": len(events) - 1,
                        "type": event_type or "unknown",
                        "elapsed_ms": round((time.perf_counter() - start_at) * 1000, 1),
                    }
                )
                if on_event:
                    if on_event(tail_event):
                        stopped_early = True
                        stop_event_type = event_type or "unknown"
        except ModelRequestCancelled:
            raise
        except Exception as exc:
            error = provider_failure_text(exc)
            failure = provider_failure_fact(exc)
            self._record_metric("errors")
            self._capture_runtime_error(exc, phase="call_ndjson", prompt_cache_key=prompt_cache_key)
        finally:
            self._record_stream_cache_metrics(response, usage_chunk, prompt_cache_key=prompt_cache_key,
                                              model=getattr(bundle, "model", ""))
            self._close_stream(response)
        elapsed_ms = round((time.perf_counter() - start_at) * 1000, 1)
        return NDJSONCallResult(
            events=events,
            event_timings=event_timings,
            elapsed_ms=elapsed_ms,
            stopped_early=stopped_early,
            completed_stream=(not stopped_early and not error),
            stop_event_type=stop_event_type,
            error=error,
            failure=failure,
        )

    def _stream_chat_json(
        self,
        *,
        bundle: ModelBundle,
        system_prompt: str,
        user_prompt: str,
        fallback: dict[str, Any],
        temperature: float,
        prompt_cache_key: str,
        provider_session_id: str = "",
        user_images: list[dict[str, Any]] | None = None,
        native_tools: list[dict[str, Any]] | None = None,
        native_tool_choice: Any = "",
        system_extra_blocks: list[str] | None = None,
        history_turns: list[dict[str, Any]] | None = None,
        ephemeral_turns: list[dict[str, Any]] | None = None,
        post_user_turns: list[dict[str, Any]] | None = None,
        prompt_audit_sections: list[dict[str, Any]] | None = None,
        request_observer: Callable[[dict[str, Any]], Any] | None = None,
        force_response_json: bool = True,
        plain_output: bool = False,
        markup_output: bool = False,
        expect_voice: bool = False,
        current_user_persistent: bool = True,
    ) -> Generator[dict[str, Any], None, ChatJSONStreamResult]:
        import time
        from ...replies.streaming.markup import LineMarkupStream

        native_requested = bool(self._normalize_native_tools(native_tools))
        response: Any = None
        error = ""
        failure = None
        raw_parts: list[str] = []
        reasoning_parts: list[str] = []
        native_tool_parts: dict[Any, dict[str, Any]] = {}
        provider_extras: dict = {}
        chat_reasoning: dict = {}
        use_markup = bool(markup_output and not plain_output)
        markup_stream = LineMarkupStream(expect_voice=expect_voice) if use_markup else None
        plain_stream = StreamingSpeechParser(mode="plain", min_segment_chars=1) if plain_output else None
        start_at = time.perf_counter()
        stream_finish_reason = ""
        stream_native_finish_reason = ""
        last_stream_chunk: Any = None
        usage_chunk: Any = None
        request_payload: dict[str, Any] = {}
        input_usage_observer = None
        payload_ready_at: float | None = None
        observed_at: float | None = None
        request_started_at: float | None = None
        display_started_at: float | None = None
        stream_opened_at: float | None = None
        timing = StreamTiming()
        failure_kind = None
        first_chunk_at: float | None = None
        first_reasoning_at: float | None = None
        first_text_at: float | None = None
        cancelled = False
        display = ProviderCallObservation()
        try:
            request_payload = self._build_completion_kwargs(
                bundle=bundle,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                stream=True,
                json_mode=False if (plain_output or use_markup) else force_response_json,
                prompt_cache_key=prompt_cache_key,
                provider_session_id=provider_session_id,
                user_images=user_images,
                native_tools=native_tools,
                native_tool_choice=native_tool_choice,
                system_extra_blocks=system_extra_blocks,
                history_turns=history_turns,
                ephemeral_turns=ephemeral_turns,
                post_user_turns=post_user_turns,
                prompt_audit_sections=prompt_audit_sections,
                current_user_persistent=current_user_persistent,
            )
            payload_ready_at = time.perf_counter()
            input_usage_observer = self._observe_completion_request(
                bundle=bundle,
                payload=request_payload,
                observer=request_observer,
                persistent_turn_messages=self._persistent_turn_messages_from_payload(
                    payload=request_payload,
                    bundle=bundle,
                    history_turns=history_turns,
                    ephemeral_turns=ephemeral_turns,
                    post_user_turns=post_user_turns,
                ),
            )
            observed_at = time.perf_counter()
            request_started_at = observed_at
            display.start(str(request_payload.get("model") or getattr(bundle, "model", "")), streaming=True)
            display_started_at = time.perf_counter()
            with timing.capture_reader():
                response = self._create_completion(bundle=bundle, payload=request_payload)
            stream_opened_at = time.perf_counter()
            for chunk in timing.receive(response):
                display.chunk()
                if first_chunk_at is None:
                    first_chunk_at = time.perf_counter()
                last_stream_chunk = chunk
                chunk_finish_reason = self._response_finish_reason(chunk)
                if chunk_finish_reason:
                    stream_finish_reason = chunk_finish_reason
                chunk_native_finish_reason = self._response_finish_reason(chunk, native=True)
                if chunk_native_finish_reason:
                    stream_native_finish_reason = chunk_native_finish_reason
                if (chunk.get("usage") if isinstance(chunk, dict) else getattr(chunk, "usage", None)) is not None:
                    usage_chunk = chunk
                self._collect_stream_native_tool_call_parts(chunk, native_tool_parts, bundle=bundle)
                continuation.collect_chat_extras(chunk, provider_extras, chat_reasoning)
                reasoning_delta = self._extract_stream_reasoning_content(chunk)
                if reasoning_delta:
                    if first_reasoning_at is None:
                        first_reasoning_at = time.perf_counter()
                    reasoning_parts.append(reasoning_delta)
                    display.delta("reasoning", reasoning_delta)
                text = self._extract_stream_text(chunk)
                if not text:
                    continue
                if first_text_at is None:
                    first_text_at = time.perf_counter()
                raw_parts.append(text)
                if plain_output:
                    events = plain_stream.feed(text)
                elif use_markup:
                    events = markup_stream.feed(text)
                else:
                    events = ()
                for event in events:
                    if event.get("type") == "speech_chunk":
                        display.delta("text", str(event.get("text") or ""))
                    yield from timing.deliver(event)
        except ModelRequestCancelled:
            cancelled = True
            raise
        except GeneratorExit:
            cancelled = True
            raise
        except Exception as exc:
            timing.stop_local()
            failure_kind = getattr(exc, "_akane_stream_failure_kind", None)
            if failure_kind not in ("read_timeout", "stream_interrupted"):
                failure_kind = None
            error = provider_failure_text(exc)
            failure = provider_failure_fact(exc)
            self._record_metric("errors")
            self._capture_runtime_error(exc, phase="stream_chat_json", prompt_cache_key=prompt_cache_key,
                                        request_id=display.request_id)
        finally:
            timing.stop_local()
            final_status = (
                "cancelled" if cancelled else "failed" if error
                else "truncated" if stream_finish_reason.lower() == "length" else "completed"
            )
            def _delta_ms(begin: float | None, end: float | None) -> float | None:
                return round((end - begin) * 1000, 1) if begin is not None and end is not None else None

            timing_logger.info(
                "model_call_timing model=%s scope=%s payload_ms=%s observe_ms=%s "
                "display_start_ms=%s local_pre_send_ms=%s create_stream_ms=%s status=%s",
                getattr(bundle, "model", ""),
                prompt_cache_key,
                _delta_ms(start_at, payload_ready_at),
                _delta_ms(payload_ready_at, observed_at),
                _delta_ms(observed_at, display_started_at),
                _delta_ms(start_at, display_started_at),
                _delta_ms(display_started_at, stream_opened_at),
                final_status,
            )
            if request_started_at is not None:
                def latency(at: float | None) -> float | None:
                    return round((at - request_started_at) * 1000, 1) if at is not None else None

                controls = request_payload.get("extra_body") or {}
                logger.info(
                    "llm_stream_timing model=%s role=%s scope=%s thinking=%s effort=%s "
                    "first_chunk_ms=%s first_reasoning_ms=%s first_text_ms=%s "
                    "stream_ms=%s reasoning_chars=%s text_chars=%s status=%s",
                    getattr(bundle, "model", ""),
                    getattr(getattr(bundle, "client", None), "_akane_bundle_role", ""),
                    prompt_cache_key,
                    (controls.get("thinking") or {}).get("type", "default"),
                    controls.get("reasoning_effort") or (request_payload.get("reasoning") or {}).get("effort", "default"),
                    latency(first_chunk_at), latency(first_reasoning_at), latency(first_text_at),
                    latency(time.perf_counter()), sum(map(len, reasoning_parts)), sum(map(len, raw_parts)),
                    final_status,
                )
            usage_source = self._record_stream_cache_metrics(
                response, usage_chunk, prompt_cache_key=prompt_cache_key, model=getattr(bundle, "model", ""),
            )
            usage = self._get_attr_or_key(usage_source, "usage")
            display.finish(usage=request_usage(self, usage), status=final_status,
                           stream_timing=timing, failure_kind=failure_kind)
            timing_logger.info("llm_stream_receive request_id=%s status=%s failure_kind=%s timing=%s",
                               display.request_id or "none", final_status, failure_kind,
                               timing.summary(display.delta_publish_ns))
            self._close_stream(response)

        if stream_finish_reason.lower() == "length":
            self._note_truncation(last_stream_chunk, phase="stream_chat_json")
            if not error:
                error = "response_truncated"

        raw_text = "".join(raw_parts)
        native_tool_calls = self._stream_native_tool_calls_from_parts(
            native_tool_parts,
            native_tools=native_tools,
            bundle=bundle,
        )
        if error:
            # An incomplete stream may omit the final signature or arguments.
            # Never execute the partial batch or turn it into a fresh decision.
            native_tool_calls = []
        if plain_output:
            if not error:
                # Only publish display events. The common Agent loop owns the
                # terminal frame; the parser's final/metadata are not a second one.
                for event in plain_stream.finish():
                    if event.get("type") in {"speech_chunk", "speech_segment"}:
                        yield event
        elif use_markup:
            yield from markup_stream.finish(include_incomplete_remainder=not bool(native_tool_calls))

        metadata_origin = "accepted_model"
        metadata_requires_signal = False
        fallback_used = False
        provider_state = {}
        if not error:
            provider_state = self._capture_response_continuation(
                response, bundle=bundle, calls=native_tool_calls, streaming=True,
                finish_reason=stream_finish_reason, native_finish_reason=stream_native_finish_reason,
                provider_extras=provider_extras, chat_reasoning=chat_reasoning,
            )
        if native_tool_calls:
            self._record_metric("native_tool_call_extracted")
            parsed = {
                NATIVE_TOOL_CALLS_FIELD: native_tool_calls,
                NATIVE_TOOL_CALL_FIELD: native_tool_calls[0],
                "tool_call": None,
            }
            if plain_output:
                native_preface_text = raw_text
            elif use_markup:
                native_preface_text = markup_stream.delivered_speech or self._native_preface_text_from_content(raw_text)
            else:
                native_preface_text = self._native_preface_text_from_content(raw_text)
            if native_preface_text:
                parsed["speech"] = native_preface_text
            reasoning_content = "".join(reasoning_parts).strip()
            if reasoning_content:
                parsed[NATIVE_REASONING_CONTENT_FIELD] = reasoning_content
            if provider_state:
                parsed[continuation.RESULT_FIELD] = provider_state
        elif plain_output:
            parsed = {"speech": raw_text}
        elif use_markup:
            if native_requested:
                self._record_metric("native_tool_no_call")
            parsed = markup_stream.to_payload()
            if isinstance(parsed, dict):
                parsed = strip_body_provider_state(parsed)
        else:
            if native_requested:
                self._record_metric("native_tool_no_call")
            parsed = self._extract_json(raw_text)
            if isinstance(parsed, dict):
                parsed = strip_body_provider_state(parsed)
        if not isinstance(parsed, dict):
            self._record_metric("chat_json_fallbacks")
            provider_finish_failure = not error and self._note_provider_finish_failure(
                phase="stream_chat_json",
                finish_reason=stream_finish_reason,
                native_finish_reason=stream_native_finish_reason,
            )
            if not provider_finish_failure:
                self._note_parse_fallback(raw_text, phase="stream_chat_json")
            parsed = dict(fallback)
            metadata_origin = "accepted_host"
            metadata_requires_signal = True
            fallback_used = True
        else:
            parsed = dict(parsed)

        if markup_stream is not None:
            if markup_stream.latest_emotion and not parsed.get("emotion"):
                parsed["emotion"] = markup_stream.latest_emotion
            accepted_stream_speech = (
                markup_stream.delivered_speech if native_tool_calls else markup_stream.latest_speech
            )
            if accepted_stream_speech and not parsed.get("speech") and not parsed.get("_deliberate_silence"):
                parsed["speech"] = accepted_stream_speech

        elapsed_ms = round((time.perf_counter() - start_at) * 1000, 1)
        metadata_status, metadata_present = _memory_metadata_truth(
            parsed,
            accepted_status=metadata_origin,
            require_signal=metadata_requires_signal,
        )
        stream_latest_emotion = markup_stream.latest_emotion if markup_stream is not None else ""
        stream_latest_speech = (
            raw_text if plain_output
            else markup_stream.latest_speech if markup_stream is not None
            else ""
        )
        result = ChatJSONStreamResult(
            parsed=parsed,
            raw_text=raw_text,
            elapsed_ms=elapsed_ms,
            error=error,
            failure=failure,
            latest_emotion=stream_latest_emotion,
            partial_tool_arguments=bool((error or fallback_used) and native_tool_parts),
            latest_speech=stream_latest_speech,
            native_preface_text=native_preface_text if native_tool_calls else "",
            fallback_used=fallback_used,
            metadata_status=metadata_status,
            metadata_present=metadata_present,
            finish_reason=stream_finish_reason,
            native_finish_reason=stream_native_finish_reason,
            provider_continuation=provider_state if not native_tool_calls and metadata_origin == "accepted_model" else {},
        )
        # Cost diagnostics can retain partial usage. Pressure must never get a
        # cancelled, failed, truncated or abandoned attempt's consumption.
        if input_usage_observer is not None and not (result.error or result.fallback_used) and self._completed_chat_usage(
            response, bundle, finish_reason=result.finish_reason, native_finish_reason=result.native_finish_reason,
            tools_returned=bool(native_tool_calls), streaming=True,
        ):
            self._notify_input_usage(usage_source, input_usage_observer)
        return result

    def _drain_ndjson_buffer(self, buffer: str) -> tuple[str, list[dict[str, Any]]]:
        remaining = str(buffer or "")
        events: list[dict[str, Any]] = []
        while True:
            newline_index = remaining.find("\n")
            if newline_index < 0:
                break
            line = remaining[:newline_index]
            remaining = remaining[newline_index + 1 :]
            parsed = self._parse_ndjson_line(line)
            if parsed is not None:
                events.append(parsed)
        return remaining, events

    def _parse_ndjson_line(self, line: Any) -> dict[str, Any] | None:
        raw = str(line or "").strip()
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            return payload if isinstance(payload, dict) else None
        except Exception:
            return None

    def _close_stream(self, response: Any) -> None:
        if response is None:
            return
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
                return
            except Exception:
                pass
        raw_response = getattr(response, "_response", None)
        close = getattr(raw_response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
