"""Observed provider requests, cancellable dispatch, retries and response carriers."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable

import httpx

from services import provider_continuation as continuation
from services.llm_client import opencode_go_session_headers
from services.tool_history import isolate_tool_history
from services.internal_stream_observation import current_internal_stream

from ...agent.controls.cancellation import current_cancellation_check
from ...replies.streaming.markup import (
    completed_tool_preface_text,
    extract_markup_preface_text,
    looks_like_character_markup,
)
from ...replies.utterances import project_speech_units
from ..contracts import ModelBundle, _CompletionPayload
from ..failures import ModelCallRejected, provider_failure_fact, stream_transport_kind
from ..retry import current_request_budget
from ..requests.attempt import ObservedProviderStream, ProviderAttempt
from ..requests.cancellation import ModelRequestCancelled
from ..requests.cancellation import dispatch_model_request
from ..requests.tool_call_ids import bound_tool_call_ids
from .responses import _ResponsesStreamAdapter


_RESPONSE_OBSERVER: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar(
    "provider_response_observer", default=None,
)


@contextmanager
def observe_provider_response(observer: Callable[[dict[str, Any]], None]):
    """Scope a receipt to the current model call, not to generation or iterator creation."""
    token = _RESPONSE_OBSERVER.set(observer)
    try:
        yield
    finally:
        _RESPONSE_OBSERVER.reset(token)


class ProviderExecutionMixin:
    """Methods use the state initialized by LLMRuntime."""

    @staticmethod
    def _dispatch_provider(create: Callable[..., Any], payload: dict[str, Any], *, reason: str = "request", bundle: ModelBundle | None = None) -> Any:
        # Check every actual SDK call, including compatibility and transport retries.
        # Production clients disable SDK retries (max_retries=0).
        cancelled = current_cancellation_check()
        budget = current_request_budget()
        attempt = ProviderAttempt(budget, bundle=bundle)

        def send(**kwargs):
            # The worker rechecks revocation immediately before admission.
            if cancelled is not None and cancelled():
                raise ModelRequestCancelled("turn_scope_revoked")
            attempt.start(reason, defer_budget=True)
            response = None
            try:
                if cancelled is not None and cancelled():
                    raise ModelRequestCancelled("turn_scope_revoked")
                attempt.before_create()  # Recheck unsent generation before budget admission.
                if attempt.deadline is not None:
                    remaining = max(0.001, attempt.deadline - attempt.clock())
                    timeout = kwargs.get("timeout")
                    if timeout is None:
                        timeout = getattr(getattr(getattr(create, "__self__", None), "_client", None), "timeout", None)
                    if isinstance(timeout, httpx.Timeout):
                        def cap(value):
                            return min(value, remaining) if value is not None else remaining
                        kwargs["timeout"] = httpx.Timeout(connect=cap(timeout.connect), read=cap(timeout.read),
                                                         write=cap(timeout.write), pool=cap(timeout.pool))
                    else:
                        kwargs["timeout"] = min(float(timeout), remaining) if isinstance(timeout, (int, float)) else remaining
                if cancelled is not None and cancelled():
                    raise ModelRequestCancelled("turn_scope_revoked")
                attempt.check()
                try:
                    response = create(**kwargs)
                except Exception as exc:
                    if kwargs.get("stream"):
                        exc._akane_stream_failure_kind = stream_transport_kind(exc, reading_body=False)
                    raise
                attempt.response()
                if not kwargs.get('stream'):
                    attempt.success()
                return ObservedProviderStream(response, attempt) if kwargs.get("stream") else response
            except Exception as exc:
                attempt.failure(exc)
                close = getattr(response, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass  # Keep the original deadline/transport failure.
                raise

        try:
            response = dispatch_model_request(send, payload, cancelled, check_active=attempt.check if budget else None)
        except Exception as exc:
            attempt.failure(exc)
            raise
        # The real clients perform their HTTP call in create(), including SSE
        # headers. A local guard, a rejected request or a merely assembled
        # payload is not evidence. Keep the notification on the owner thread.
        observer = _RESPONSE_OBSERVER.get()
        if observer is not None and response is not None and attempt.internal_stream is None:
            observer(payload)
        return response

    def _create_completion(self, *, bundle: ModelBundle, payload: dict[str, Any]) -> Any:
        # Direct callers and all compatibility retries share the same boundary.
        # Normal assembly already isolated history before observation/token counts.
        session_scope = str(getattr(payload, "provider_session_id", "") or "").strip()
        if not session_scope:
            session_scope = str(payload.get("prompt_cache_key") or "").strip()
        if not session_scope:
            client = getattr(bundle, "client", None)
            session_scope = "\0".join((
                str(getattr(client, "base_url", "") or "").strip(),
                str(getattr(client, "_akane_bundle_role", "") or "").strip(),
                str(getattr(bundle, "model", "") or "").strip(),
            ))
        messages = [continuation.carry(m, m, bundle=bundle) if isinstance(m, dict) else m
                    for m in payload.get("messages") or []]
        payload = {**payload, "messages": isolate_tool_history(messages).messages}
        extra_headers = opencode_go_session_headers(
            str(getattr(getattr(bundle, "client", None), "base_url", "") or ""), session_scope
        )
        if extra_headers:
            existing_headers = payload.get("extra_headers")
            payload["extra_headers"] = {
                **(existing_headers if isinstance(existing_headers, dict) else {}),
                **extra_headers,
            }
        if self._is_responses_protocol(bundle):
            return self._create_responses_completion(bundle=bundle, payload=payload)
        if not self._is_gemini_protocol(bundle) and not self._is_anthropic_protocol(bundle):
            payload["messages"] = bound_tool_call_ids(
                [continuation.chat_wire_message(m) for m in payload["messages"]], protocol="chat"
            )
        try:
            return self._dispatch_provider(bundle.client.chat.completions.create, payload, bundle=bundle)
        except TypeError as exc:
            stripped = self._without_prompt_cache_hints(payload)
            if stripped != payload and self._should_retry_without_prompt_cache_hints(exc):
                try:
                    return self._dispatch_provider(bundle.client.chat.completions.create, stripped, reason="compatibility", bundle=bundle)
                except Exception as retry_exc:
                    self._raise_if_native_tools_rejected(payload=stripped, exc=retry_exc)
                    raise
            self._raise_if_native_tools_rejected(payload=payload, exc=exc)
            raise
        except Exception as exc:
            if self._should_retry_without_prompt_cache_hints(exc):
                stripped = self._without_prompt_cache_hints(payload)
                if stripped != payload:
                    try:
                        return self._dispatch_provider(bundle.client.chat.completions.create, stripped, reason="compatibility", bundle=bundle)
                    except Exception as retry_exc:
                        self._raise_if_native_tools_rejected(payload=stripped, exc=retry_exc)
                        raise
            self._raise_if_native_tools_rejected(payload=payload, exc=exc)
            raise

    def _raise_if_native_tools_rejected(
        self,
        *,
        payload: dict[str, Any],
        exc: Exception,
    ) -> None:
        if not payload.get("tools") or not self._provider_explicitly_rejects_native_tools(exc):
            return
        # Native schemas and the legacy JSON tool description are mutually
        # exclusive in the host prompt. Retrying this already-built request
        # after silently deleting ``tools`` leaves the model with neither
        # usable surface and can strand an open tool turn. Capability routing
        # must choose the compatible surface before transport; an unexpected
        # provider rejection is therefore an explicit configuration failure.
        self._record_metric("native_tool_provider_unsupported")
        raise ModelCallRejected("native_tools_unsupported") from exc

    def _provider_explicitly_rejects_native_tools(self, exc: Exception) -> bool:
        if provider_failure_fact(exc).status_code not in {400, 404, 422} and not isinstance(exc, TypeError):
            return False
        message = " ".join(str(exc or "").strip().lower().split())
        if not message:
            return False
        explicit_phrases = (
            "does not support tools",
            "doesn't support tools",
            "tools are not supported",
            "tool_choice is not supported",
            "tool choice is not supported",
            "function calling is not supported",
            "function calling not supported",
            "does not support function calling",
            "unknown field: tools",
            "unknown field `tools`",
            "unknown parameter: tools",
            "unrecognized request argument supplied: tools",
        )
        return any(phrase in message for phrase in explicit_phrases) or bool(
            re.search(r"unsupported(?:_|\s|-)*(?:parameter|field)?(?:_|\s|-)*(?:tools?|tool_choice)", message)
        )

    def _persistent_turn_messages_from_payload(
        self,
        *,
        payload: dict[str, Any],
        bundle: ModelBundle,
        history_turns: list[dict[str, Any]] | None,
        ephemeral_turns: list[dict[str, Any]] | None,
        post_user_turns: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """Return the exact provider-shaped persistent messages for this turn.

        The runtime owns message assembly, so it can identify this slot before
        request-scoped evidence is appended, then include any explicit tool
        continuations after that evidence. Hosts must not infer these messages
        from a contiguous suffix of the finished request.
        """

        if isinstance(payload, _CompletionPayload):
            persistent = [dict(payload["messages"][index]) for index in payload.persistent_message_indexes]
            return [continuation.public_message(m) for m in persistent]
        messages = [
            dict(message)
            for message in list(payload.get("messages") or [])
            if isinstance(message, dict)
        ]
        normalized_history = self._normalize_history_turns_for_payload(history_turns, bundle=bundle)
        # A plain dict has lost the explicit source indexes. If isolation would
        # remove/rewrite rows, do not infer persistent positions in the shorter
        # wire: an ephemeral replay or hint can otherwise occupy a source slot.
        if isolate_tool_history(normalized_history).issues:
            return []
        history_count = len(normalized_history)
        system_offset = int(
            bool(messages and str(messages[0].get("role") or "").strip().lower() == "system")
        )
        handoff = self._tool_card_handoff_turn(ephemeral_turns)
        if handoff is not None:
            rendered = {"role": "user", "content": handoff["content"]}
            matches = [index for index, message in enumerate(messages) if message == rendered]
            if len(matches) > 1:
                return []
            if matches:
                messages.pop(matches[0])
        current_index = system_offset + history_count
        if current_index >= len(messages):
            return []
        current = dict(messages[current_index])
        if str(current.get("role") or "").strip().lower() != "user":
            return []
        post_turns = list(post_user_turns or [])
        if isolate_tool_history([current, *self._normalize_history_turns_for_payload(post_turns, bundle=bundle)]).issues:
            return []
        ephemeral_messages, positioned, _tail = self._layout_ephemeral_turns_for_payload(
            ephemeral_turns, bundle=bundle, post_user_count=len(post_turns),
        )
        cursor = current_index + 1 + len(ephemeral_messages)
        persistent = [current]
        for index, turn in enumerate(post_turns):
            cursor += len(positioned.get(index, []))
            normalized = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized is None:
                continue
            if cursor >= len(messages):
                return []
            if continuation.public_message(messages[cursor]) != continuation.public_message(normalized):
                return []
            persistent.append(dict(messages[cursor]))
            cursor += 1
        # Reasoning is provider wire state, not durable history. Even the
        # limited closed-tool replay must never cross this public boundary.
        return [continuation.public_message(m) for m in persistent]

    def _observe_completion_request(
        self,
        *,
        bundle: ModelBundle,
        payload: dict[str, Any],
        observer: Callable[[dict[str, Any]], Any] | None,
        persistent_turn_messages: list[dict[str, Any]] | None = None,
    ) -> Callable[[int], None] | None:
        """Expose the final provider request shape immediately before transport.

        The callback is deliberately generic: MemCore remains owned by the host,
        while the runtime is the only place that knows the exact Chat/Responses
        conversion. Request contents are never logged by this boundary.
        """

        if not callable(observer):
            return
        from ..calls.memory_prefix import CapturedCompletionRequest
        messages = [continuation.public_message(message) for message in list(payload.get("messages") or []) if isinstance(message, dict)]
        system_message = (
            dict(messages[0])
            if messages and str(messages[0].get("role") or "").strip().lower() == "system"
            else {}
        )
        chat_history = messages[1:] if system_message else messages
        protocol = str(
            getattr(bundle.client, "_akane_protocol", getattr(bundle.client, "protocol", "")) or ""
        ).strip().lower()
        if self._is_responses_protocol(bundle):
            wire_request = self._responses_payload_from_chat({**payload, "messages": messages})
            audit_history = [dict(item) for item in list(wire_request.get("input") or []) if isinstance(item, dict)]
            system_prefix: Any = wire_request.get("instructions", "")
            tool_schema: Any = wire_request.get("tools") or []
        else:
            audit_history = [dict(message) for message in chat_history]
            if not self._is_gemini_protocol(bundle) and not self._is_anthropic_protocol(bundle):
                wire_messages = bound_tool_call_ids(
                    messages, protocol="chat",
                )
                audit_history = wire_messages[1:] if system_message else wire_messages
            system_prefix = {
                "message": system_message,
                "extra_blocks": list(payload.get("system_extra_blocks") or []),
            }
            tool_schema = list(payload.get("tools") or [])
        observation = {
            "protocol": protocol,
            "model_route": {"protocol": protocol, "model": str(payload.get("model") or "")},
            "system_prefix": system_prefix,
            "tool_schema": tool_schema,
            "current_user_prompt": str(getattr(payload, "current_user_prompt", "") or ""),
            "persistent_turn_messages": [
                dict(message)
                for message in list(persistent_turn_messages or [])
                if isinstance(message, dict)
            ],
            "history_messages": [dict(message) for message in chat_history],
            "audit_history_messages": audit_history,
        }
        if getattr(observer, "capture_compaction_context", False):
            observation["_compaction_request"] = CapturedCompletionRequest.capture(
                bundle, payload, context_window=self._settings_view().llm_context_window,
            )
        result = observer(observation)
        if isinstance(result, dict) and not bool(result.get("ok", True)):
            reason = str(result.get("reason") or result.get("status") or "request_observer_rejected").strip()
            raise ModelCallRejected("request_observer_rejected", reason[:120])
        return observation.get("_compaction_usage_observer")

    def _create_responses_completion(self, *, bundle: ModelBundle, payload: dict[str, Any]) -> Any:
        request = self._responses_payload_from_chat(payload)
        if current_internal_stream() is None:
            self._record_responses_request_audit_if_enabled(bundle=bundle, request=request)
        try:
            response = self._dispatch_provider(bundle.client.responses.create, request, bundle=bundle)
        except TypeError as exc:
            stripped = self._without_prompt_cache_hints(request)
            if stripped == request or not self._should_retry_without_prompt_cache_hints(exc):
                raise
            response = self._dispatch_provider(bundle.client.responses.create, stripped, reason="compatibility", bundle=bundle)
        except Exception as exc:
            if not self._should_retry_without_prompt_cache_hints(exc):
                raise
            stripped = self._without_prompt_cache_hints(request)
            if stripped == request:
                raise
            response = self._dispatch_provider(bundle.client.responses.create, stripped, reason="compatibility", bundle=bundle)
        if bool(request.get("stream")):
            return _ResponsesStreamAdapter(response)
        return self._adapt_responses_result(response)

    def _without_prompt_cache_hints(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "prompt_cache_key" not in payload and "prompt_cache_retention" not in payload:
            return dict(payload)
        sanitized = dict(payload)
        sanitized.pop("prompt_cache_key", None)
        sanitized.pop("prompt_cache_retention", None)
        return sanitized

    def _should_retry_without_prompt_cache_hints(self, exc: Exception) -> bool:
        # 503/unknown 500 often echo request keys; they are NOT compatibility
        # evidence. Local SDK keyword rejection is the only non-HTTP exception.
        fact = provider_failure_fact(exc)
        if fact.status_code not in {400, 404, 422} and not isinstance(exc, TypeError):
            return False
        message = str(exc or "").strip().lower()
        if not any(name in message for name in ("prompt_cache_key", "prompt_cache_retention")):
            return False
        return any(marker in message for marker in (
            "unexpected keyword", "extra_forbidden", "unknown parameter", "unsupported",
            "unrecognized request argument", "not supported", "not permitted", "unrecognized parameter",
        ))

    def _extract_text(self, response: Any) -> str:
        try:
            return self._flatten_message_content(response.choices[0].message.content).strip()
        except Exception:
            return ""

    def _extract_reasoning_content(self, response: Any) -> str:
        message = self._chat_response_message(response)
        value = self._get_attr_or_key(message, "reasoning_content")
        return str(value or "").strip()

    def _capture_response_continuation(self, response, *, bundle, calls, finish_reason,
                                       native_finish_reason="", streaming=False,
                                       provider_extras=None, chat_reasoning=None):
        if not streaming:
            provider_extras, chat_reasoning = {}, {}
            continuation.collect_chat_extras(response, provider_extras, chat_reasoning)
        return continuation.capture(
            response, bundle=bundle, calls=calls,
            extras=continuation.chat_extras(provider_extras or {}),
            chat_reasoning=chat_reasoning,
            completed=self._completed_chat_usage(
                response, bundle, finish_reason=finish_reason, native_finish_reason=native_finish_reason,
                tools_returned=bool(calls), streaming=streaming,
            ),
        )

    @staticmethod
    def _native_preface_text_from_content(content: Any) -> str:
        """Return only user-facing assistant text emitted before a native tool call."""

        text = str(content or "").strip()
        if not text:
            return ""
        if looks_like_character_markup(text):
            return extract_markup_preface_text(text)
        if text.startswith("{") or text.startswith("```"):
            return ""
        return completed_tool_preface_text(text)

    def _chat_response_message(self, response: Any) -> Any:
        try:
            return response.choices[0].message
        except Exception:
            if isinstance(response, dict):
                try:
                    return response.get("choices", [{}])[0].get("message")
                except Exception:
                    return response
            return response

    def _get_attr_or_key(self, value: Any, key: str) -> Any:
        if isinstance(value, dict):
            return value.get(key)
        return getattr(value, key, None)

    def _extract_stream_text(self, chunk: Any) -> str:
        try:
            choice = chunk.choices[0]
        except Exception:
            return ""

        delta = getattr(choice, "delta", None)
        if delta is None and isinstance(choice, dict):
            delta = choice.get("delta")

        if isinstance(delta, dict):
            content = delta.get("content")
        else:
            content = getattr(delta, "content", None)

        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    text = str(item.get("text") or item.get("content") or "").strip()
                else:
                    text = str(getattr(item, "text", "") or getattr(item, "content", "") or "").strip()
                if text:
                    parts.append(text)
            return "".join(parts)
        return str(content or "")

    def _extract_stream_reasoning_content(self, chunk: Any) -> str:
        try:
            choice = chunk.choices[0]
        except Exception:
            choices = chunk.get("choices") if isinstance(chunk, dict) else None
            choice = list(choices or [None])[0]
        delta = self._get_attr_or_key(choice, "delta")
        return str(self._get_attr_or_key(delta, "reasoning_content") or "")
