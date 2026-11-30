"""Observe one SDK attempt without treating heartbeats/reasoning as output."""
from __future__ import annotations

from dataclasses import replace
import time
from typing import Any

from ..failures import provider_failure_fact
from ..diagnostics.stream_timing import current_stream_timing
from ..retry import ModelBudgetExceeded, RequestBudget
from services.internal_stream_observation import current_internal_stream


def _value(obj: Any, key: str, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _effective_chunk(chunk: Any) -> bool:
    # Responses arrives here before its Chat adapter. Other adapters already
    # yield Chat chunks. Signatures, thinking, usage and heartbeat are excluded.
    if _value(chunk, "type") in {"response.output_text.delta", "response.function_call_arguments.delta"}:
        return bool(_value(chunk, "delta"))
    for choice in _value(chunk, "choices", []) or []:
        delta = _value(choice, "delta")
        if _value(delta, "content"):
            return True
        for call in _value(delta, "tool_calls", []) or []:
            if _value(_value(call, "function"), "arguments"):
                return True
    return False


class ProviderAttempt:
    def __init__(self, budget: RequestBudget | None, *, bundle=None):
        self.budget = budget
        self.clock = budget.clock if budget else time.monotonic
        self.started_at: float | None = None
        self.deadline: float | None = None
        self.response_at: float | None = None
        self.first_output_at: float | None = None
        self.last_progress_at: float | None = None
        self._failed = False
        self.bundle = bundle
        self.permit = None
        self._protocol_terminal = False
        self.internal_stream = current_internal_stream()

    def start(self, reason: str, *, defer_budget: bool = False) -> None:
        from ..cooldown import RouteRegistration, registration_for
        registration = registration_for(self.bundle)
        if isinstance(registration, RouteRegistration):
            if self.budget:
                self.budget.route_admission = (registration, self.bundle.model)
            self.permit = registration.coordinator.acquire(registration, self.bundle.model)
        self.reason = reason
        if not defer_budget:
            self.before_create()

    def before_create(self) -> None:
        if self.permit:
            self.permit.coordinator.validate_unsent(self.permit)
        if self.budget:
            try:
                self.deadline = self.budget.admit(self.reason)
            except BaseException:
                self.abandon()
                raise
        self.started_at = self.clock()
        if self.internal_stream is not None:
            self.internal_stream.begin()

    def check(self) -> None:
        if self.permit is not None and not self.permit.registration.current():
            from ..cooldown import RouteGenerationChanged
            raise RouteGenerationChanged()
        if self.deadline is not None and self.clock() >= self.deadline:
            raise ModelBudgetExceeded("request_window_exhausted")

    def response(self) -> None:
        self.check()
        self.response_at = self.clock()

    def chunk(self, chunk: Any) -> None:
        self.check()
        if _value(chunk, "type") == "response.completed" or any(
                _value(choice, "finish_reason") is not None for choice in _value(chunk, "choices", []) or []):
            self._protocol_terminal = True
        if _effective_chunk(chunk):
            now = self.clock()
            if self.first_output_at is None:
                self.first_output_at = now
            self.last_progress_at = now

    def success(self) -> None:
        if self.permit:
            self.permit.settle(success=True)

    def stream_completed(self) -> None:
        terminal = self._protocol_terminal
        if self.internal_stream is not None and self.internal_stream.raw_observed:
            terminal = self.internal_stream.terminal
        if terminal:
            self.success()
        else:
            self.abandon()

    def abandon(self) -> None:
        if self.permit:
            self.permit.settle()

    def failure(self, exc: Exception) -> None:
        if self._failed:
            return
        self._failed = True
        fact = provider_failure_fact(exc)
        def elapsed(at):
            return max(0.0, at - self.started_at) if at is not None and self.started_at is not None else None
        phase = fact.timeout_phase
        if fact.kind == "timeout" and phase != "connect" and self.internal_stream is not None:
            phase = "protocol_idle" if self.internal_stream.first_protocol_at is not None else "first_response"
        # Read errors without a headers/chunk observation are not proof of a
        # connection timeout. Plain TimeoutError is deliberately phase-unknown.
        if fact.kind == "timeout" and phase is None:
            import httpx
            import requests
            cause = getattr(exc, "__cause__", None)
            if isinstance(exc, (httpx.ReadTimeout, requests.ReadTimeout)) or isinstance(cause, httpx.ReadTimeout):
                phase = "stream_idle" if self.first_output_at is not None else "first_output" if self.response_at is not None else "first_response"
        fact = replace(fact, timeout_phase=phase,
                       response_elapsed_s=elapsed(self.response_at),
                       first_output_elapsed_s=elapsed(self.first_output_at),
                       last_progress_elapsed_s=elapsed(self.last_progress_at),
                       elapsed_s=elapsed(self.clock()))
        exc._akane_model_failure = fact
        if self.permit:
            self.permit.settle(fact)
        if self.budget:
            self.budget.record_failure(fact)


class ObservedProviderStream:
    """Delegates provider private carriers and close; owns no output buffer."""
    def __init__(self, stream: Any, attempt: ProviderAttempt):
        self._stream = stream
        self._iterator = iter(stream)
        self._attempt = attempt
        self._timing = current_stream_timing.get()

    def __iter__(self):
        return self

    def __next__(self):
        try:
            self._attempt.check()
            chunk = self._timing.sdk_next(self._iterator) if self._timing is not None else next(self._iterator)
            self._attempt.chunk(chunk)
            return chunk
        except StopIteration:
            self._attempt.stream_completed()
            raise
        except Exception as exc:
            self._attempt.failure(exc)
            try:
                self.close()
            except Exception:
                pass  # A failing close must not replace the real stream error.
            raise

    def __getattr__(self, name: str):
        return getattr(self._stream, name)

    def close(self):
        self._attempt.abandon()
        close = getattr(self._stream, "close", None)
        if callable(close):
            close()
