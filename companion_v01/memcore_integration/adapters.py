"""Adapters from Akane runtime objects to memcore interfaces.

No top-level memcore imports live here. Explicit legacy-mode tests and tools can
still boot without loading the sibling package.
"""

from __future__ import annotations

import inspect
import json
import random
import time
from typing import Any, Callable, Iterable

from ..text_utils import estimate_prompt_tokens
from ..model_runtime.retry import RequestBudget, request_budget_scope, ModelBudgetExceeded, decide_retry, request_attempt_reason, is_transient_failure
from ..model_runtime.requests.cancellation import ModelRequestCancelled
from ..agent.controls.cancellation import cancellation_scope
from ..agent.generation.retry import wait_for_retry
from ..model_runtime.failures import provider_failure_fact
from ..model_runtime.redaction import sanitize_error_text
from ..model_runtime.diagnostics.maintenance import maintenance_observation_scope, observe_maintenance


def _task_type_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


def _latency_ms(start: float) -> int:
    return max(0, int((time.perf_counter() - start) * 1000))


def _max_attempts(request: Any) -> int:
    try:
        retries = int(getattr(request, "max_retries", 1) or 0)
    except (TypeError, ValueError):
        retries = 0
    return 1 + max(0, retries)


def _wait_before_retry(delay_s: float) -> None:
    wait_for_retry(delay_s)


def _llm_failure_code(exc: Exception) -> str:
    """Classify actual provider errors without exporting their text or bodies."""
    import httpx
    import requests
    from openai import APIConnectionError, APIStatusError, APITimeoutError

    if provider_failure_fact(exc).kind == "timeout":
        return "timeout"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, requests.exceptions.Timeout, APITimeoutError)):
        return "timeout"
    if isinstance(exc, (ConnectionError, httpx.NetworkError, requests.exceptions.ConnectionError, APIConnectionError)):
        return "connection_error"
    if isinstance(exc, (httpx.HTTPStatusError, requests.exceptions.HTTPError, APIStatusError)):
        return "http_error"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json"
    # These are exact local contracts, not a substring match on external errors.
    if isinstance(exc, ValueError):
        return {
            "memcore_chat_prefix_transport_unavailable": "transport_unavailable",
            "memcore_prefix_prompt_exceeds_context_window": "context_window_exceeded",
            "memcore_prefix_unexpected_tool_call": "unexpected_tool_call",
            "memcore_prefix_response_truncated": "response_truncated",
            "memcore_prefix_invalid_json": "invalid_json",
            "prefix_invalid_json_result": "invalid_json",
        }.get(str(exc), "llm_call_failed")
    return "llm_call_failed"


def _supports_keyword(call: Any, name: str) -> bool:
    try:
        parameters = inspect.signature(call).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def build_akane_llm_client(
    llm: Any,
    *,
    cancellation_requested: Callable[[], bool] | None = None,
    chat_model_override_provider: Callable[[], str] | None = None,
    failure_observer: Callable[[Any], None] | None = None,
    observation_factory: Callable[[RequestBudget], Any] | None = None,
) -> Any:
    """Build a memcore.LLMClient wrapper around Akane's LLMRuntime."""

    from memcore import LLMClient, LLMResult

    class AkaneLLMClient(LLMClient):
        def __init__(self, runtime: Any) -> None:
            self.runtime = runtime

        @staticmethod
        def _cancelled() -> bool:
            return bool(cancellation_requested and cancellation_requested())

        def call(self, request: Any) -> Any:
            # One maintenance request, including lower compatibility sends and
            # future internal streaming, shares the same 600-second ledger.
            with request_budget_scope(RequestBudget.maintenance(_max_attempts(request)), independent=True) as budget:
                observer = observation_factory(budget) if observation_factory is not None else None
                with cancellation_scope(self._cancelled), maintenance_observation_scope(observer):
                    result = self._call_with_budget(request, budget)
                    observe_maintenance("validating_summary" if result.ok else "needs_attention",
                        last_reason="" if result.ok else result.failure_code)
                    return result

        def _call_with_budget(self, request: Any, budget: RequestBudget) -> Any:
            start = time.perf_counter()
            fallback = request.fallback if isinstance(getattr(request, "fallback", None), dict) else {}
            max_attempts = _max_attempts(request)
            attempts = 0
            last_error = ""
            failure_code = "llm_call_failed"
            transport_failures = 0
            next_reason = "request"
            last_fact = None
            while attempts < max_attempts:
                if budget.actual_requests >= budget.max_requests or budget.remaining_s <= 0:
                    last_error = "request_budget_exhausted"
                    failure_code = "llm_call_failed"
                    break
                if self._cancelled():
                    last_error = "shutdown_requested"
                    failure_code = "cancelled"
                    break
                attempts += 1
                observe_maintenance("requesting_summary")
                try:
                    prefix = getattr(request, "chat_prefix", None)
                    call_prefix = getattr(self.runtime, "call_memcore_prefix_json", None)
                    if prefix is not None:
                        if not callable(call_prefix):
                            raise ValueError("memcore_chat_prefix_transport_unavailable")
                        with request_attempt_reason(next_reason):
                            data = call_prefix(
                                chat_prefix=prefix, contract=str(request.system_prompt or ""), fallback=fallback,
                                request_timeout_s=float(getattr(request, "timeout_s", 30.0) or 30.0),
                            )
                        if self._cancelled():
                            last_error = "shutdown_requested"
                            failure_code = "cancelled"
                            break
                        if isinstance(data, dict) and data and data != fallback:
                            return LLMResult(ok=True, data=data, latency_ms=_latency_ms(start), attempts=budget.actual_requests or attempts)
                        raise ValueError("prefix_invalid_json_result")
                    call_memcore = getattr(self.runtime, "call_memcore_json", None)
                    call = call_memcore if callable(call_memcore) else self.runtime.call_aux_json
                    kwargs = dict(
                        system_prompt=str(request.system_prompt or ""),
                        user_prompt=str(request.user_prompt or ""),
                        fallback=fallback,
                        temperature=float(getattr(request, "temperature", 0.2) or 0.2),
                        prompt_cache_key=f"memcore:{_task_type_value(getattr(request, 'task_type', ''))}",
                    )
                    if _supports_keyword(call, "request_timeout_s"):
                        kwargs["request_timeout_s"] = max(
                            0.1,
                            float(getattr(request, "timeout_s", 30.0) or 30.0),
                        )
                    if callable(call_memcore) and chat_model_override_provider is not None and _supports_keyword(call, "chat_model_override"):
                        kwargs["chat_model_override"] = chat_model_override_provider()
                    with request_attempt_reason(next_reason):
                        data = call(**kwargs)
                    if self._cancelled():
                        last_error = "shutdown_requested"
                        failure_code = "cancelled"
                        break
                    degraded = isinstance(data, dict) and data == fallback
                    if isinstance(data, dict) and not degraded:
                        return LLMResult(
                            ok=True,
                            data=dict(data),
                            latency_ms=_latency_ms(start),
                            attempts=budget.actual_requests or attempts,
                            degraded_to_fallback=False,
                        )
                    last_error = "fallback_returned" if degraded else "invalid_json_result"
                    failure_code = "fallback_returned" if degraded else "invalid_json"
                except ModelRequestCancelled:
                    last_error = "shutdown_requested"
                    failure_code = "cancelled"
                    break
                except Exception as exc:
                    last_error = sanitize_error_text(str(exc) or exc.__class__.__name__)
                    failure_code = _llm_failure_code(exc)
                    fact = provider_failure_fact(exc)
                    last_fact = fact
                    from ..model_runtime.cooldown import budget_cooldown_failure
                    local = budget_cooldown_failure(budget)
                    if fact.kind == "service_cooldown" or (is_transient_failure(fact) and local is not None):
                        last_fact = local or fact
                        last_error = "service_cooldown"
                        break
                    if isinstance(exc, ModelBudgetExceeded) or fact.kind in {"cancelled", "request_observer_rejected", "native_tools_unsupported"}:
                        break
                    if failure_code in {"invalid_json", "response_truncated"}:
                        # Complete transport, invalid output: preserve the old
                        # bounded format retry, never splice partial summaries.
                        next_reason = "format_repair"
                        observe_maintenance("retrying", last_reason=failure_code)
                        continue
                    transport_failures += 1
                    decision = decide_retry(fact, budget, failure_number=transport_failures,
                        jitter=random.random(), wall_time=time.time(), cancelled=self._cancelled())
                    if decision.action != "retry" or attempts >= max_attempts:
                        break
                    try:
                        observe_maintenance("retrying", last_reason=failure_code,
                            next_attempt_at=time.time() + decision.delay_s)
                        _wait_before_retry(decision.delay_s)
                    except ModelRequestCancelled:
                        last_error, failure_code = "shutdown_requested", "cancelled"
                        break
                    next_reason = "request"
                    continue
                # A returned fallback is not a typed transient service failure.
                # Strict internal collectors never return partial JSON here.
                next_reason = "format_repair"

            if failure_observer is not None:
                failure_observer(last_fact)
            return LLMResult(
                ok=False,
                data=fallback,
                error=last_error or "json_call_failed",
                latency_ms=_latency_ms(start),
                attempts=budget.actual_requests if last_fact and last_fact.kind == "service_cooldown" else budget.actual_requests or attempts,
                degraded_to_fallback=True,
                failure_code=failure_code,
            )

    return AkaneLLMClient(llm)


def build_akane_embedding_provider(provider: Any) -> Any:
    """Build a memcore.EmbeddingProvider wrapper around Akane's provider."""

    from memcore import EmbeddingProvider

    class AkaneEmbeddingProvider(EmbeddingProvider):
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        @property
        def name(self) -> str:
            return str(getattr(self.inner, "name", "") or getattr(self.inner, "provider_name", "") or "akane")

        @property
        def version(self) -> str:
            return str(getattr(self.inner, "version", "") or "v1")

        @property
        def dimension(self) -> int:
            return max(1, int(getattr(self.inner, "dimension", 0) or 1))

        def embed_text(self, text: str) -> list[float]:
            return [float(value) for value in self.inner.embed_text(str(text or ""))]

        def embed_texts(self, texts: Iterable[str]) -> list[list[float]]:
            if hasattr(self.inner, "embed_texts"):
                return [
                    [float(value) for value in vector]
                    for vector in self.inner.embed_texts([str(text or "") for text in texts])
                ]
            return [self.embed_text(str(text or "")) for text in texts]

        def embed_query(self, text: str) -> list[float]:
            method = getattr(self.inner, "embed_query", None)
            if callable(method):
                return [float(value) for value in method(str(text or ""))]
            return self.embed_text(text)

        def embed_queries(self, texts: Iterable[str]) -> list[list[float]]:
            items = [str(text or "") for text in texts]
            method = getattr(self.inner, "embed_queries", None)
            if callable(method):
                return [[float(value) for value in vector] for vector in method(items)]
            single = getattr(self.inner, "embed_query", None)
            if callable(single):
                return [[float(value) for value in single(text)] for text in items]
            return self.embed_texts(items)

        def embed_document(self, text: str) -> list[float]:
            method = getattr(self.inner, "embed_document", None)
            if callable(method):
                return [float(value) for value in method(str(text or ""))]
            return self.embed_text(text)

        def embed_documents(self, texts: Iterable[str]) -> list[list[float]]:
            items = [str(text or "") for text in texts]
            method = getattr(self.inner, "embed_documents", None)
            if callable(method):
                return [[float(value) for value in vector] for vector in method(items)]
            single = getattr(self.inner, "embed_document", None)
            if callable(single):
                return [[float(value) for value in single(text)] for text in items]
            return self.embed_texts(items)

    return AkaneEmbeddingProvider(provider)


def build_akane_token_counter() -> Any:
    """Build the explicit estimated counter used by Akane prompt audits.

    Akane supports several OpenAI-compatible routes with different tokenizers,
    so claiming an exact model tokenizer here would be false.  This estimator
    matches the host's existing audit/guardrail formula and advertises
    ``quality=estimated`` to MemCore compaction metrics.
    """

    from memcore import TokenCounter

    class AkaneEstimatedTokenCounter(TokenCounter):
        @property
        def quality(self) -> str:
            return "estimated"

        def count_text(self, text: str) -> int:
            return estimate_prompt_tokens(text)

    return AkaneEstimatedTokenCounter()
