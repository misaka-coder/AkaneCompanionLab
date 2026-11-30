"""Execute shared retry policy at a model boundary, never replay tools or inputs."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import inspect
from itertools import count
import random
import threading
import time
import uuid

from ..controls.cancellation import cancellation_requested
from ...prompts.contracts import ContextRequest
from ...model_runtime.requests.cancellation import ModelRequestCancelled
from ...model_runtime.retry import RequestBudget, RetryDecision, current_request_budget, decide_retry, request_budget_scope, is_transient_failure


class GenerationRetryFinished(Exception):
    def __init__(self, failure, decision):
        self.failure, self.decision = failure, decision


_LOGICAL_ID = ContextVar("generation_logical_request_id", default="")
_CONTROL_ID = ContextVar("generation_control_id", default="")
# Observation-only identity/order, not an execution or recovery ledger. A source
# changes on Host restart; counters are never compared across sources.
RETRY_WAIT_SOURCE_ID = uuid.uuid4().hex
_WAIT_ORDERS = count(1)


@contextmanager
def generation_scope(inputs: ContextRequest):
    # Direct private-entry tests and ordinary runtime dispatch use the SAME scope;
    # nesting does not reset counters. Maintenance explicitly owns its own scope.
    with request_budget_scope(current_request_budget() or RequestBudget.generation()):
        logical = _LOGICAL_ID.set(_LOGICAL_ID.get() or uuid.uuid4().hex)
        control = _CONTROL_ID.set((inputs.request_projection_state or {}).get("turn_control_id", ""))
        try:
            yield
        finally:
            _CONTROL_ID.reset(control)
            _LOGICAL_ID.reset(logical)


def scoped_generation(function):
    if inspect.isgeneratorfunction(function):
        @wraps(function)
        def streamed(self, *, inputs: ContextRequest):
            with generation_scope(inputs):
                try:
                    return (yield from function(self, inputs=inputs))
                except GenerationRetryFinished as finished:
                    yield {"type": "stream_error", "message": finished.decision.reason, "partial": {}}
                    return self._generation_failure_handoff(finished.failure, finished.decision)
        return streamed
    @wraps(function)
    def synchronous(self, *, inputs: ContextRequest):
        with generation_scope(inputs):
            try:
                return function(self, inputs=inputs)
            except GenerationRetryFinished as finished:
                return self._generation_failure_handoff(finished.failure, finished.decision)
    return synchronous


def wait_for_retry(delay_s, *, coordinator=None, control_id=""):
    """Blocking, bounded cancellation polling; coordinator changes wake immediately."""
    until = time.monotonic() + delay_s
    sleeper = threading.Event()
    while True:
        if cancellation_requested():
            raise ModelRequestCancelled("turn_scope_revoked")
        budget = current_request_budget()
        if budget is not None and budget.remaining_s <= 0:
            return  # caller retains the original failure when settling expiry
        if coordinator is not None and control_id:
            if coordinator.stop_requested(control_id):
                raise ModelRequestCancelled("turn_scope_revoked")
            if coordinator.is_paused(control_id):
                coordinator.wait_for_control_change(.2)
                continue
        remaining = until - time.monotonic()
        if remaining <= 0:
            return
        if coordinator is not None and control_id:
            coordinator.wait_for_control_change(min(.2, remaining))
        else:
            sleeper.wait(min(.2, remaining))


class GenerationRetryMixin:
    def _generation_retry_decision(self, failure, *, failure_number):
        from ...model_runtime.cooldown import budget_cooldown_failure
        budget = current_request_budget()
        local = budget_cooldown_failure(budget) if is_transient_failure(failure) else None
        if local:
            budget.local_gate_failure = local
            return RetryDecision("finish", "service_cooldown")
        decision = decide_retry(failure, current_request_budget(), failure_number=failure_number,
                                jitter=random.random(), wall_time=time.time(), cancelled=cancellation_requested())
        if decision.action == "retry" and failure and failure.status_code == 429:
            self._record_generation_metric("chat_final_rate_limit_retries")
        return decision

    def _wait_generation_retry(self, decision, failure=None):
        self._record_generation_metric("chat_final_response_retries")
        from ...jobs.observations import observe
        budget = current_request_budget()
        facts = {"logical_request_id": _LOGICAL_ID.get(), "stage": "retrying",
                 "wait_id": uuid.uuid4().hex, "wait_order": next(_WAIT_ORDERS),
                 "wait_source_id": RETRY_WAIT_SOURCE_ID,
                 "reason": decision.reason, "last_failure": failure.snapshot() if failure else {},
                 "actual_attempts": budget.actual_requests, "attempts_basis": "sdk_admissions",
                 # Pause/control/scheduling can extend the wait; no SDK ETA is proven.
                 "next_retry_at": None}
        observe("model_retry", facts)
        try:
            wait_for_retry(decision.delay_s, coordinator=getattr(self, "turn_coordinator", None),
                           control_id=_CONTROL_ID.get())
        finally:
            # Close only this wait, including cancellation/control/exception.
            # Neither owner status nor a subsequent SDK admission is asserted.
            observe("model_retry", {**facts, "stage": "retry_wait_ended", "next_retry_at": None})
        # A slow wake (or pause) must not replace the last real failure with a
        # locally denied admission and thereby lose safe persistent eligibility.
        if current_request_budget().remaining_s <= 0:
            raise GenerationRetryFinished(failure, RetryDecision("finish", "budget_exhausted"))

    def _generation_failure_handoff(self, failure, decision, *, presented=False, output=None):
        budget = current_request_budget()
        reason = "partial_not_resumable" if presented else decision.reason
        from ...model_runtime.cooldown import valid_cooldown_snapshot
        if reason == "service_cooldown" and failure and failure.kind != "service_cooldown":
            failure = getattr(budget, "local_gate_failure", failure)
        local_gate = bool(failure and reason == "service_cooldown" and valid_cooldown_snapshot(failure.snapshot()))
        eligible = (not presented and not cancellation_requested() and (local_gate or (
            is_transient_failure(failure)
            and reason in {"budget_exhausted", "timeout_allowance_exhausted", "wait_exceeds_budget"})))
        # Eligibility is a fact, NOT a persisted Job, release or waiting_service.
        special = self._generation_provider_failure(failure)
        self._record_final_service_failure_metric()
        if failure and failure.status_code == 429:
            self._record_final_rate_limit_metric()
        if failure and failure.kind == "timeout":
            self._record_generation_metric("chat_final_provider_timeouts")
        frame = dict(output) if output is not None else special or self._final_service_failure_output(
            reason=("provider_timeout" if failure and failure.kind == "timeout" else
                    "provider_rate_limited" if failure and failure.status_code == 429 else "provider_unreachable"))
        frame["_transient_final_failure"] = True
        frame["_model_recovery"] = {
            "version": 2 if local_gate else 1, "action": "finish", "reason": reason,
            "eligible_for_defer": bool(eligible),
            "failure": failure.snapshot() if failure else None,
            "budget": budget.snapshot(), "logical_request_id": _LOGICAL_ID.get(),
            "partial": {"presented": bool(presented), "resumable": False},
        }
        frame.pop("_provider_output_raw", None)
        return frame
