"""Scripted clients explicitly implement the real per-send budget contract.

Real LLMRuntime/SDK fixtures already account at ProviderAttempt and are not wrapped.
"""
from functools import wraps
import inspect

from companion_v01.model_runtime.retry import current_request_budget
from companion_v01.model_runtime.runtime import LLMRuntime


def account_scripted_llm(llm):
    if isinstance(llm, LLMRuntime) or getattr(llm, "_test_send_accounted", False):
        return llm
    llm._test_send_accounted = True
    def wrap(call):
        def begin():
            budget = current_request_budget()
            if budget is not None:
                budget.admit()
            return budget
        def record(result, budget):
            if budget is not None and result.failure is not None:
                budget.record_failure(result.failure)
            return result
        if inspect.isgeneratorfunction(call):
            @wraps(call)
            def stream(**kwargs):
                budget = begin()
                return record((yield from call(**kwargs)), budget)
            return stream
        @wraps(call)
        def sync(**kwargs):
            budget = begin()
            return record(call(**kwargs), budget)
        return sync
    for name in ("stream_chat_json", "call_chat_json_result", "call_chat_text"):
        call = getattr(llm, name, None)
        if callable(call):
            setattr(llm, name, wrap(call))
    return llm
