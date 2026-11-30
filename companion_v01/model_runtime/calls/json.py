"""Structured completions, exact raw results and transport recovery."""

from __future__ import annotations

import json
from typing import Any, Callable

from services import provider_continuation as continuation

from ...tools.protocol.invocation import NATIVE_REASONING_CONTENT_FIELD, NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD
from ..contracts import ChatAgentResult, ChatJSONResult, ChatJSONStreamResult, ModelBundle
from ..failures import ModelFailure, provider_failure_fact, provider_failure_text
from ..retry import request_attempt_reason
from ..parsing import _memory_metadata_truth, strip_body_provider_state
from ..requests.cancellation import ModelRequestCancelled
from ..diagnostics.observations import ProviderCallObservation, request_usage


class JSONCallsMixin:
    """Methods use the state initialized by LLMRuntime."""

    def _call_json(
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
        request_timeout_s: float = 0.0,
        force_response_json: bool = True,
    ) -> dict[str, Any]:
        return self._call_json_result(
            bundle=bundle,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback=fallback,
            temperature=temperature,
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
            request_observer=request_observer,
            request_timeout_s=request_timeout_s,
            force_response_json=force_response_json,
        ).parsed

    def _call_json_result(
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
        max_output_tokens: int = 0,
        request_timeout_s: float = 0.0,
        force_response_json: bool = True,
        markup_output: bool = False,
        expect_voice: bool = False,
        current_user_persistent: bool = True,
    ) -> ChatJSONResult:
        native_requested = bool(self._normalize_native_tools(native_tools))
        use_markup = bool(markup_output)
        content = ""
        finish_reasons: dict[str, str] = {}
        request_attempts = 1
        display, response, display_status = ProviderCallObservation(), None, "completed"
        input_usage_observer = None
        accepted = None
        try:
            request_payload = self._build_completion_kwargs(
                bundle=bundle,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                json_mode=False if use_markup else force_response_json,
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
                max_output_tokens=max_output_tokens,
                request_timeout_s=request_timeout_s,
                current_user_persistent=current_user_persistent,
            )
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
            display.start(str(request_payload.get("model") or getattr(bundle, "model", "")), streaming=False)
            response = self._create_completion(bundle=bundle, payload=request_payload)
            display.chunk()
            if display.enabled:
                display.delta("reasoning", self._extract_reasoning_content(response))
            self._record_cache_metrics(response, prompt_cache_key=prompt_cache_key,
                                       requested_model=str(request_payload.get("model") or getattr(bundle, "model", "") or ""))
            content = self._extract_text(response)
            finish_reasons = {
                "finish_reason": self._response_finish_reason(response),
                "native_finish_reason": self._response_finish_reason(response, native=True),
            }
            if self._note_truncation(response, phase="call_json"):
                fallback_payload = dict(fallback)
                metadata_status, metadata_present = _memory_metadata_truth(
                    fallback_payload,
                    accepted_status="accepted_host",
                    require_signal=True,
                )
                return ChatJSONResult(
                    parsed=fallback_payload,
                    raw_text=content,
                    **finish_reasons,
                    error="response_truncated",
                    fallback_used=True,
                    metadata_status=metadata_status,
                    metadata_present=metadata_present,
                )
            native_tool_calls = self._extract_native_tool_calls(response, native_tools=native_tools, bundle=bundle)
            if native_tool_calls:
                self._record_metric("native_tool_call_extracted")
                parsed = {
                    NATIVE_TOOL_CALLS_FIELD: native_tool_calls,
                    NATIVE_TOOL_CALL_FIELD: native_tool_calls[0],
                    "tool_call": None,
                }
                native_preface_text = self._native_preface_text_from_content(content)
                if native_preface_text:
                    parsed["speech"] = native_preface_text
                reasoning_content = self._extract_reasoning_content(response)
                if reasoning_content:
                    parsed[NATIVE_REASONING_CONTENT_FIELD] = reasoning_content
                state = self._capture_response_continuation(
                    response, bundle=bundle, calls=native_tool_calls, **finish_reasons,
                )
                if state:
                    parsed[continuation.RESULT_FIELD] = state
                metadata_status, metadata_present = _memory_metadata_truth(
                    parsed,
                    accepted_status="accepted_model",
                )
                accepted = ChatJSONResult(
                    parsed=parsed,
                    raw_text=content,
                    **finish_reasons,
                    metadata_status=metadata_status,
                    metadata_present=metadata_present,
                )
                return accepted
            if native_requested:
                self._record_metric("native_tool_no_call")
            if use_markup:
                from ...replies.streaming.markup import parse_character_markup
                parsed = parse_character_markup(content, expect_voice=expect_voice)
                if isinstance(parsed, dict):
                    parsed = strip_body_provider_state(parsed)
                    metadata_status, metadata_present = _memory_metadata_truth(
                        parsed,
                        accepted_status="accepted_model",
                    )
                    accepted = ChatJSONResult(
                        parsed=parsed,
                        raw_text=content,
                        **finish_reasons,
                        metadata_status=metadata_status,
                        metadata_present=metadata_present,
                        provider_continuation=self._capture_response_continuation(
                            response, bundle=bundle, calls=[], **finish_reasons,
                        ),
                    )
                    return accepted
                if not self._note_provider_finish_failure(phase="call_json", **finish_reasons):
                    self._note_parse_fallback(content, phase="call_json")
            else:
                parsed = self._extract_json(content)
                if isinstance(parsed, dict):
                    from ...replies.utterances import project_speech_units
                    parsed = project_speech_units(strip_body_provider_state(parsed))
                    metadata_status, metadata_present = _memory_metadata_truth(
                        parsed,
                        accepted_status="accepted_model",
                    )
                    accepted = ChatJSONResult(
                        parsed=parsed,
                        raw_text=content,
                        **finish_reasons,
                        metadata_status=metadata_status,
                        metadata_present=metadata_present,
                        provider_continuation=self._capture_response_continuation(
                            response, bundle=bundle, calls=[], **finish_reasons,
                        ),
                    )
                    return accepted
                if not self._note_provider_finish_failure(phase="call_json", **finish_reasons):
                    self._note_parse_fallback(content, phase="call_json")
        except ModelRequestCancelled:
            display_status = "cancelled"
            raise
        except Exception as exc:
            display_status = "failed"
            usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
            display.finish(usage=request_usage(self, usage), status="failed")
            # Some OpenAI-compatible gateways have occasionally returned a
            # valid response followed by a second JSON document on
            # non-streaming requests. The SDK raises ``JSONDecodeError: Extra
            # data`` before we can inspect the model output. Retry the same
            # request through the streaming adapter only for that transport
            # shape; this keeps the normal path, prompt prefix and cache key
            # unchanged while allowing proactive plugin turns to complete.
            if isinstance(exc, json.JSONDecodeError):
                request_attempts = 2
                recovered = self._recover_json_call_via_stream(
                    bundle=bundle,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    fallback=fallback,
                    temperature=temperature,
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
                    request_observer=request_observer,
                    force_response_json=force_response_json,
                    markup_output=use_markup,
                    expect_voice=expect_voice,
                )
                if recovered is not None:
                    if recovered.error:
                        # The recovery request really ran and really failed - a
                        # full timeout, for instance. Reporting the earlier
                        # decode shape instead would hide the root cause and let
                        # the caller treat a transport failure as a format
                        # problem and ask the provider again.
                        self._record_metric("errors")
                        self._record_metric("chat_json_fallbacks")
                    else:
                        self._record_metric("chat_nonstream_stream_recoveries")
                    return recovered
            self._record_metric("errors")
            self._capture_runtime_error(exc, phase="call_json", prompt_cache_key=prompt_cache_key,
                                        request_id=display.request_id)
            self._record_metric("chat_json_fallbacks")
            fallback_payload = dict(fallback)
            metadata_status, metadata_present = _memory_metadata_truth(
                fallback_payload,
                accepted_status="accepted_host",
                require_signal=True,
            )
            return ChatJSONResult(
                parsed=fallback_payload,
                raw_text="",
                **finish_reasons,
                error=provider_failure_text(exc),
                failure=provider_failure_fact(exc),
                request_attempts=request_attempts,
                fallback_used=True,
                metadata_status=metadata_status,
                metadata_present=metadata_present,
            )
        finally:
            usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
            display.finish(usage=request_usage(self, usage), status="truncated" if
                finish_reasons.get("finish_reason") == "length" else display_status)
            if accepted is not None and input_usage_observer is not None and self._completed_chat_usage(
                response, bundle, tools_returned=bool(native_tool_calls), **finish_reasons,
            ):
                self._notify_input_usage(response, input_usage_observer)
        self._record_metric("chat_json_fallbacks")
        fallback_payload = dict(fallback)
        metadata_status, metadata_present = _memory_metadata_truth(
            fallback_payload,
            accepted_status="accepted_host",
            require_signal=True,
        )
        return ChatJSONResult(
            parsed=fallback_payload,
            raw_text=content,
            **finish_reasons,
            fallback_used=True,
            metadata_status=metadata_status,
            metadata_present=metadata_present,
        )

    def _call_agent_result(
        self,
        *,
        bundle: ModelBundle,
        system_prompt: str,
        user_prompt: str,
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
        max_output_tokens: int = 0,
        request_timeout_s: float = 0.0,
        current_user_persistent: bool = True,
    ) -> ChatAgentResult:
        """One working request whose body is ordinary text.

        The assistant text is the reply; actions stay native tool calls. No
        JSON document is requested, parsed or repaired here. Provider request
        construction, observation, usage, cancellation, continuation material
        and failure facts keep their existing behaviour; only the reading of the
        answer differs from the structured entry points.
        """

        native_requested = bool(self._normalize_native_tools(native_tools))
        finish_reasons: dict[str, str] = {}
        content = ""
        display, response, display_status = ProviderCallObservation(), None, "completed"
        input_usage_observer = None
        accepted = None
        try:
            request_payload = self._build_completion_kwargs(
                bundle=bundle,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                json_mode=False,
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
                max_output_tokens=max_output_tokens,
                request_timeout_s=request_timeout_s,
                current_user_persistent=current_user_persistent,
            )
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
            display.start(str(request_payload.get("model") or getattr(bundle, "model", "")), streaming=False)
            response = self._create_completion(bundle=bundle, payload=request_payload)
            display.chunk()
            if display.enabled:
                display.delta("reasoning", self._extract_reasoning_content(response))
            self._record_cache_metrics(response, prompt_cache_key=prompt_cache_key,
                                       requested_model=str(request_payload.get("model") or getattr(bundle, "model", "") or ""))
            content = self._extract_text(response)
            finish_reasons = {
                "finish_reason": self._response_finish_reason(response),
                "native_finish_reason": self._response_finish_reason(response, native=True),
            }
            if self._note_truncation(response, phase="call_chat_agent"):
                # A cut-off answer stays a failure; its visible prefix is kept so
                # the caller can report what was really produced.
                return ChatAgentResult(
                    text=content,
                    raw_text=content,
                    error="response_truncated",
                    truncated=True,
                    **finish_reasons,
                )
            native_tool_calls = self._extract_native_tool_calls(
                response, native_tools=native_tools, bundle=bundle
            )
            if native_tool_calls:
                self._record_metric("native_tool_call_extracted")
                reasoning_content = self._extract_reasoning_content(response)
                state = self._capture_response_continuation(
                    response, bundle=bundle, calls=native_tool_calls, **finish_reasons,
                )
                accepted = ChatAgentResult(
                    text=self._native_preface_text_from_content(content),
                    raw_text=content,
                    native_tool_calls=[dict(call) for call in native_tool_calls],
                    reasoning_content=reasoning_content,
                    continuation=state or {},
                    **finish_reasons,
                )
                return accepted
            if native_requested:
                self._record_metric("native_tool_no_call")
            accepted = ChatAgentResult(
                text=content,
                raw_text=content,
                reasoning_content=self._extract_reasoning_content(response),
                continuation=self._capture_response_continuation(
                    response, bundle=bundle, calls=[], **finish_reasons,
                ),
                **finish_reasons,
            )
            return accepted
        except ModelRequestCancelled:
            display_status = "cancelled"
            raise
        except Exception as exc:
            display_status = "failed"
            self._record_metric("errors")
            self._capture_runtime_error(exc, phase="call_chat_agent", prompt_cache_key=prompt_cache_key,
                                        request_id=display.request_id)
            return ChatAgentResult(
                text="",
                raw_text=content,
                error=provider_failure_text(exc),
                failure=provider_failure_fact(exc),
                **finish_reasons,
            )

        finally:
            usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
            display.finish(usage=request_usage(self, usage), status="truncated" if
                finish_reasons.get("finish_reason") == "length" else display_status)
            if accepted is not None and input_usage_observer is not None and self._completed_chat_usage(
                response, bundle, tools_returned=bool(accepted.native_tool_calls), **finish_reasons,
            ):
                self._notify_input_usage(response, input_usage_observer)

    def _recover_json_call_via_stream(
        self,
        **kwargs: Any,
    ) -> ChatJSONResult | None:
        """Recover a non-stream JSON decode failure with one stream.

        This is deliberately transport-only.  The request payload, model,
        prompt-cache key and native-tool schemas are forwarded unchanged;
        only the wire mode changes.

        The second request's own outcome is never discarded: when that stream
        fails, its real fact (a silent timeout, a status, a cancelled scope)
        comes back with the real attempt count, so the caller reports what
        actually happened instead of the earlier decode shape.  ``None`` means
        only that the stream produced no separate fact worth reporting, which
        leaves the caller's ordinary decode handling in place.
        """

        try:
            with request_attempt_reason("format_repair"):
                iterator = self._stream_chat_json(**kwargs)
                while True:
                    next(iterator)
        except StopIteration as stopped:
            stream_result = stopped.value
        except ModelRequestCancelled:
            raise
        except Exception as exc:
            self._capture_runtime_error(exc, phase="json_stream_recovery",
                                        prompt_cache_key=kwargs.get("prompt_cache_key", ""))
            return self._stream_recovery_failure(kwargs, provider_failure_text(exc), failure=provider_failure_fact(exc))
        if not isinstance(stream_result, ChatJSONStreamResult):
            return None
        if stream_result.error:
            return self._stream_recovery_failure(
                kwargs,
                str(stream_result.error),
                failure=stream_result.failure,
                raw_text=str(stream_result.raw_text or ""),
                finish_reason=stream_result.finish_reason,
                native_finish_reason=stream_result.native_finish_reason,
            )
        if stream_result.fallback_used:
            return None
        return ChatJSONResult(
            parsed=dict(stream_result.parsed or {}),
            request_attempts=2,
            raw_text=str(stream_result.raw_text or ""),
            error=str(stream_result.error or ""),
            fallback_used=False,
            metadata_status=str(stream_result.metadata_status or "missing"),
            metadata_present=bool(stream_result.metadata_present),
            finish_reason=stream_result.finish_reason,
            native_finish_reason=stream_result.native_finish_reason,
        )

    @staticmethod
    def _stream_recovery_failure(
        kwargs: dict[str, Any],
        error: str,
        *,
        failure: ModelFailure | None,
        raw_text: str = "",
        finish_reason: str = "",
        native_finish_reason: str = "",
    ) -> ChatJSONResult:
        """Report the recovery stream's own failure fact, with its real count."""

        fallback_payload = dict(kwargs.get("fallback") or {})
        metadata_status, metadata_present = _memory_metadata_truth(
            fallback_payload,
            accepted_status="accepted_host",
            require_signal=True,
        )
        return ChatJSONResult(
            parsed=fallback_payload,
            raw_text=str(raw_text or ""),
            error=str(error or ""),
            failure=failure,
            request_attempts=2,
            fallback_used=True,
            metadata_status=metadata_status,
            metadata_present=metadata_present,
            finish_reason=str(finish_reason or ""),
            native_finish_reason=str(native_finish_reason or ""),
        )
