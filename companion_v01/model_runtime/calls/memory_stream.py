"""One private JSON stream collector shared by both MemCore summary routes.

No UI/parser/tool dispatch, format repair, cross-attempt buffer or chat-usage
accounting. MemCore remains responsible for source validation and atomic commit.
"""
from __future__ import annotations

import json
from typing import Any

from services.internal_stream_observation import InternalStreamObservation, internal_stream_scope
from ..failures import provider_failure_fact
from ..retry import RequestBudget, current_request_budget, request_attempt_reason, request_budget_scope
from ..diagnostics.maintenance import observe_maintenance


def _get(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _stream_explicitly_unsupported(exc: Exception) -> bool:
    # Neither timeouts, malformed replies nor ambiguous failures authorize a
    # nonstream retry. A single clear 4xx capability rejection does.
    fact = provider_failure_fact(exc)
    if fact.status_code not in {400, 404, 405, 415, 422}:
        return False
    text = " ".join(str(exc).lower().split())
    return any(phrase in text for phrase in (
        "streaming is not supported", "streaming not supported", "stream is not supported",
        "stream not supported", "does not support streaming", "unsupported parameter: stream",
        "unsupported parameter: 'stream'", "stream must be false", "streaming is unsupported",
    ))


def _complete_object(text: str, fallback: dict) -> dict:
    # json.loads accepts exactly one complete object (+ whitespace), not the
    # first balanced fragment, repaired partial JSON or a different attempt.
    def invalid_constant(value):
        raise ValueError("non_json_constant")
    try:
        value = json.loads(text, parse_constant=invalid_constant)
    except (TypeError, ValueError) as exc:
        raise ValueError("memcore_prefix_invalid_json") from exc
    if not isinstance(value, dict) or not value or value == fallback:
        raise ValueError("memcore_prefix_invalid_json")
    return value


def _nonstream_object(runtime, response, fallback, *, protocol):
    raw_response = _get(response, "raw_response")
    if protocol == "responses" and _get(raw_response, "status") != "completed":
        raise ValueError("memcore_prefix_response_truncated")
    reason = runtime._response_finish_reason(response)
    for choice in _get(response, "choices", []) or []:
        message = _get(choice, "message")
        if _get(message, "tool_calls") or _get(message, "function_call"):
            raise ValueError("memcore_prefix_unexpected_tool_call")
    if reason in {"tool_calls", "function_call", "tool_use"}:
        raise ValueError("memcore_prefix_unexpected_tool_call")
    if reason not in {"stop", "end_turn", "stop_sequence"}:
        raise ValueError("memcore_prefix_response_truncated")
    return _complete_object(runtime._extract_text(response), fallback)


def collect_memcore_json(runtime, *, bundle, payload: dict[str, Any], fallback: dict) -> dict:
    """Read timeout stays protocol read-idle, never a first-body deadline.

    The 600s logical budget includes creation, all reads and compatibility sends.
    Real thinking/heartbeat data can exceed a single read interval before body,
    but cannot reset the total budget. Socket clients enforce read idle; the
    existing cancellable worker polls the total/cancellation gate while blocked.
    """
    budget = current_request_budget() or RequestBudget.maintenance(2)
    protocol = str(getattr(bundle.client, "_akane_protocol", None) or getattr(bundle.client, "protocol", "openai"))
    if protocol == "ollama":
        protocol = "openai"
    with request_budget_scope(budget):
        for compatible in (False, True):
            observer = InternalStreamObservation(protocol=protocol, clock=budget.clock)
            stream = None
            response = None
            usage = None
            with internal_stream_scope(observer):
                try:
                    if compatible:
                        request = {k: v for k, v in payload.items() if k not in {"stream", "stream_options"}}
                        with request_attempt_reason("compatibility"):
                            response = runtime._create_completion(bundle=bundle, payload=request)
                        return _nonstream_object(runtime, response, fallback, protocol=protocol)
                    stream = runtime._create_completion(bundle=bundle, payload={**payload, "stream": True})
                    parts = []
                    finished = False
                    for chunk in stream:
                        if _get(chunk, "usage") is not None:
                            usage = _get(chunk, "usage")
                        for choice in _get(chunk, "choices", []) or []:
                            if _get(choice, "index", 0) != 0:
                                raise ValueError("memcore_prefix_invalid_json")
                            delta = _get(choice, "delta")
                            if _get(delta, "tool_calls") or _get(delta, "function_call"):
                                observer.event("tool")
                            if _get(delta, "refusal"):
                                raise ValueError("memcore_prefix_invalid_json")
                            text = _get(delta, "content")
                            if text:
                                if finished or not isinstance(text, str):
                                    raise ValueError("memcore_prefix_invalid_json")
                                observer.event("body")
                                if not parts:
                                    observe_maintenance("receiving_summary")
                                parts.append(text)
                            # SDK Chat exposes reasoning here. Native adapters
                            # already report their hidden thinking at source.
                            if protocol == "openai" and _get(delta, "reasoning_content"):
                                observer.event("reasoning")
                            reason = _get(choice, "finish_reason")
                            if reason in {"tool_calls", "function_call", "tool_use"}:
                                observer.event("tool")
                            if reason:
                                if reason not in {"stop", "end_turn", "stop_sequence"}:
                                    raise ValueError("memcore_prefix_response_truncated")
                                finished = True
                    if not finished:
                        raise ValueError("memcore_prefix_response_truncated")
                    if (protocol != "openai" or observer.raw_observed) and not observer.terminal:
                        raise ValueError("memcore_prefix_response_truncated")
                    return _complete_object("".join(parts), fallback)
                except Exception as exc:
                    exc._akane_memcore_stream = observer.snapshot()
                    if not compatible and not observer.body_events and _stream_explicitly_unsupported(exc):
                        continue
                    raise
                finally:
                    close = getattr(stream, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass  # Never replace the real read/cancel/JSON failure.
                    facts = observer.snapshot()
                    runtime._record_metric("memcore_internal_requests")
                    # Maintenance costs are separate from chat consumption,
                    # prompt-cache charts and the frozen request usage callback.
                    if usage is None:
                        usage = _get(response if compatible else stream, "usage")
                    for target, names in (("input", ("prompt_tokens", "input_tokens")),
                                          ("output", ("completion_tokens", "output_tokens"))):
                        tokens = next((runtime._usage_int(usage, key) for key in names if runtime._usage_int(usage, key)), 0)
                        if tokens:
                            runtime._record_metric("memcore_reported_" + target + "_tokens", tokens)
                    cached = (runtime._usage_int(usage, "cache_read_input_tokens")
                              or runtime._nested_usage_int(usage, "prompt_tokens_details", "cached_tokens")
                              or runtime._nested_usage_int(usage, "input_tokens_details", "cached_tokens"))
                    if cached:
                        runtime._record_metric("memcore_cache_read_tokens", cached)
                    for key in ("protocol_events", "reasoning_events", "heartbeat_events", "body_events"):
                        if facts[key]:
                            runtime._record_metric("memcore_" + key, facts[key])
                    for key in ("first_protocol_elapsed_s", "first_body_elapsed_s", "last_body_elapsed_s"):
                        if facts[key] is not None:
                            runtime._record_metric("memcore_" + key.replace("_s", "_ms"), int(facts[key] * 1000))
    raise AssertionError("unreachable")
