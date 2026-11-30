"""Logical-request admission and pure retry decisions; never sleeps or sends.

[关系说明] docs/recovery_and_cancellation.md. Context follows the existing cancellable worker;
scopes must surround generator consumption, not just generator construction.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
import threading
import time
from typing import Callable, Literal

from .failures import ModelFailure


class ModelBudgetExceeded(RuntimeError):
    """No further provider request is admitted by this logical request."""


@dataclass
class RequestBudget:
    window_s: float
    max_requests: int
    include_first: bool = False
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    started_at: float | None = None
    actual_requests: int = 0
    transport_failures: int = 0
    timeout_failures: int = 0
    timeout_followup_requests: int = 0
    format_repairs: int = 0
    compatibility_adjustments: int = 0
    last_failure: ModelFailure | None = None
    route_admission: object = field(default=None, repr=False, compare=False)
    local_gate_failure: ModelFailure | None = field(default=None, repr=False, compare=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def generation(cls, **kwargs) -> RequestBudget:
        # First request retains its configured timeout, even if >120 seconds.
        return cls(**{"window_s": 120.0, "max_requests": 5, **kwargs})

    @classmethod
    def maintenance(cls, max_requests: int, **kwargs) -> RequestBudget:
        return cls(**{"window_s": 600.0, "max_requests": max(1, max_requests), "include_first": True, **kwargs})

    @property
    def elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.started_at) if self.started_at is not None else 0.0

    @property
    def remaining_s(self) -> float:
        return max(0.0, self.window_s - self.elapsed_s)

    def admit(self, reason: str = "request") -> float | None:
        """Called immediately before SDK create, after cancellation checks.

        Returns a per-attempt absolute deadline; None is the ordinary first
        generation request. All lower compatibility/format attempts consume it.
        """
        with self._lock:
            if self.actual_requests >= self.max_requests:
                raise ModelBudgetExceeded("request_count_exhausted")
            if not self.include_first and self.timeout_failures and self.timeout_followup_requests >= 1:
                raise ModelBudgetExceeded("timeout_allowance_exhausted")
            if self.started_at is None:
                self.started_at = self.clock()
            if self.actual_requests and self.remaining_s <= 0:
                raise ModelBudgetExceeded("request_window_exhausted")
            self.actual_requests += 1
            self.last_failure = None  # Belongs to this attempt, not an earlier failed send.
            if self.timeout_failures:
                self.timeout_followup_requests += 1
            if reason == "compatibility" or _REQUEST_REASON.get() == "compatibility":
                self.compatibility_adjustments += 1
            if _REQUEST_REASON.get() == "format_repair":
                self.format_repairs += 1
            return self.started_at + self.window_s if self.include_first or self.actual_requests > 1 else None

    def record_failure(self, failure: ModelFailure) -> None:
        with self._lock:
            self.last_failure = failure
            if failure.kind in {"timeout", "connection", "http_status"}:
                self.transport_failures += 1
            if failure.kind == "timeout":
                self.timeout_failures += 1

    def snapshot(self) -> dict:
        """Safe facts only; no monotonic timestamp, callbacks or request data."""
        with self._lock:
            return {"window_s": self.window_s, "max_requests": self.max_requests,
                    "include_first": self.include_first, "actual_requests": self.actual_requests,
                    "transport_failures": self.transport_failures, "timeout_failures": self.timeout_failures,
                    "timeout_followup_requests": self.timeout_followup_requests,
                    "format_repairs": self.format_repairs, "compatibility_adjustments": self.compatibility_adjustments,
                    "elapsed_s": self.elapsed_s, "remaining_s": self.remaining_s}


_BUDGET: ContextVar[RequestBudget | None] = ContextVar("model_request_budget", default=None)
_REQUEST_REASON: ContextVar[str] = ContextVar("model_request_reason", default="request")


def current_request_budget() -> RequestBudget | None:
    return _BUDGET.get()


@contextmanager
def request_budget_scope(budget: RequestBudget, *, independent: bool = False):
    """An outer logical scope wins; nested helpers cannot reset its limits."""
    existing = current_request_budget()
    selected = budget if independent else existing or budget
    token = _BUDGET.set(selected)
    try:
        yield selected
    finally:
        _BUDGET.reset(token)


@contextmanager
def request_attempt_reason(reason: Literal["request", "format_repair", "compatibility"]):
    token = _REQUEST_REASON.set(reason)
    try:
        yield
    finally:
        _REQUEST_REASON.reset(token)


@dataclass(frozen=True)
class RetryDecision:
    action: Literal["retry", "defer", "finish"]
    reason: str
    delay_s: float = 0.0


def is_transient_failure(failure: ModelFailure | None) -> bool:
    """Shared classification only, not a global-cooldown admission decision."""
    if failure is None:
        return False
    if failure.error_code in {"insufficient_quota", "billing_hard_limit_reached", "quota_exceeded", "credit_balance_too_low"}:
        return False
    if failure.kind in {"timeout", "connection"}:
        return True
    if failure.kind != "http_status":
        return False
    if failure.error_code in {"invalid_request_error", "invalid_argument", "model_not_found", "context_length_exceeded", "permission_denied", "authentication_error"}:
        return False
    return failure.status_code in {408, 429, 502, 503, 504, 529} or (
        failure.status_code == 500 and failure.error_code in {"server_error", "internal_error", "overloaded_error"}
    )


def decide_retry(
    failure: ModelFailure | None,
    budget: RequestBudget,
    *,
    failure_number: int = 1,
    jitter: float = 0.5,
    wall_time: float | None = None,
    allow_defer: bool = False,
    cancelled: bool = False,
) -> RetryDecision:
    """Pure policy: caller supplies random [0,1] and wall time, and executes it.

    A server suggestion is a lower bound, never clipped into an earlier retry.
    Timeout allowance counts *requests after a timeout*, so the first timeout
    may receive one additional request; a second timeout may not.
    """
    if cancelled:
        return RetryDecision("finish", "cancelled")
    if failure is None:
        return RetryDecision("finish", "no_failure_fact")
    if failure.kind == 'service_cooldown':
        return RetryDecision('finish', 'service_cooldown')
    if failure.error_code in {"insufficient_quota", "billing_hard_limit_reached", "quota_exceeded", "credit_balance_too_low"}:
        return RetryDecision("finish", "quota_or_billing")
    if not is_transient_failure(failure):
        return RetryDecision("finish", "non_retryable_failure")
    if not budget.include_first and budget.timeout_failures and budget.timeout_followup_requests >= 1:
        return RetryDecision("defer" if allow_defer else "finish", "timeout_allowance_exhausted")
    if budget.actual_requests >= budget.max_requests or budget.remaining_s <= 0:
        return RetryDecision("defer" if allow_defer else "finish", "budget_exhausted")
    # No overflow for an externally supplied failure count.
    base = (5.0, 10.0, 20.0, 40.0, 60.0)[min(4, max(0, failure_number - 1))]
    unit = jitter if math.isfinite(jitter) else 0.5
    delay = min(60.0, base * (0.8 + 0.4 * min(1.0, max(0.0, unit))))
    if failure.retry_after_s is not None:
        # Elapsed wall time only ages a received server suggestion; monotonic
        # remaining budget still owns admission/deadlines.
        age = max(0.0, wall_time - failure.received_at) if wall_time is not None and failure.received_at is not None else 0.0
        delay = max(delay, max(0.0, failure.retry_after_s - age))
    if delay >= budget.remaining_s:
        return RetryDecision("defer" if allow_defer else "finish", "wait_exceeds_budget", delay)
    return RetryDecision("retry", "temporary_failure", delay)
