"""A slice: real SDK dispatch counts, safe facts and logical-request admission.

All HTTP is httpx.MockTransport against loopback; MemCore uses a temporary DB.
No production credentials, external model requests, QQ or real backoff sleeps.
"""
from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

from dataclasses import replace
from email.utils import formatdate
import json
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import httpx
import openai
from memcore import LLMRequest, TaskType

from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.failures import ModelCallRejected, ModelFailure, parse_retry_after, provider_failure_fact
from companion_v01.model_runtime.providers.execution import ProviderExecutionMixin
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.model_runtime.retry import (ModelBudgetExceeded, RequestBudget, current_request_budget,
    decide_retry, is_transient_failure, request_attempt_reason, request_budget_scope)
from tests import test_memcore_chat_prefix as prefix_fixtures
from tests.test_model_failure_facts import FALLBACK, GENERATION_ARGS, generation_engine
from tests.test_stream_final_nonstream_fallback import exhaust_generator_return


class Clock:
    def __init__(self):
        self.now = 10.0
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += seconds


def response_payload(content='{"speech":"A safe answer.","emotion":"normal","tool_call":null}'):
    return {"id": "local", "created": 0, "model": "test-model", "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}


def summary_stream_response(content):
    chunk = {"id": "local", "created": 0, "model": "test-model", "object": "chat.completion.chunk",
             "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]}
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode())


def sdk(test, handler):
    client = openai.OpenAI(api_key="fixture-key", base_url="http://127.0.0.1:1/v1",
        max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    test.addCleanup(client.close)
    client._akane_protocol = "openai"
    client._akane_bundle_role = "chat"
    return client


def runtime(test, handler):
    llm = prefix_fixtures.runtime()
    llm.settings = replace(llm.settings, llm_auto_compact_token_limit=250000, prompt_cache_hints_force=True)
    del llm._create_completion  # Exercise the real provider/SDK boundary.
    llm.chat = ModelBundle(sdk(test, handler), "test-model")
    llm.aux = llm.chat
    llm.memcore_summary = llm.chat
    llm._request_bundle = lambda **kwargs: llm.chat
    llm._capture_runtime_error = lambda *args, **kwargs: None
    llm._record_cache_metrics = lambda *args, **kwargs: None
    llm._record_stream_cache_metrics = lambda *args, **kwargs: None
    return llm


class SafeFailureFactsTests(unittest.TestCase):
    def test_retry_after_seconds_and_http_date(self):
        now = 1700000000.0
        self.assertEqual(parse_retry_after("17", now), 17)
        self.assertEqual(parse_retry_after("0.5", now), .5)
        self.assertEqual(parse_retry_after(formatdate(now + 42, usegmt=True), now), 42)
        self.assertEqual(parse_retry_after(formatdate(now - 20, usegmt=True), now), 0)

    def test_bad_headers_are_unknown_not_clipped(self):
        for value in (None, "", "NaN", "Infinity", "-1", "1e12", "9" * 129,
                      "999999999999", "tomorrow", "Wed, 21 Oct 2015 07:28:00", "1.2.3"):
            with self.subTest(value=value):
                self.assertIsNone(parse_retry_after(value, 1700000000))

    def test_real_status_wins_over_timeout_text_and_only_safe_codes_survive(self):
        req = httpx.Request("POST", "http://127.0.0.1:1/?api_key=secret")
        response = httpx.Response(503, headers={"retry-after": "3600", "x-private": "secret"}, request=req,
            json={"error": {"code": "overloaded_error", "message": "timeout sk-secret private request"}})
        failure = provider_failure_fact(httpx.HTTPStatusError("timeout 401 secret", request=req, response=response), received_at=1000)
        self.assertEqual(failure.kind, "http_status")
        self.assertEqual(failure.status_code, 503)
        self.assertEqual(failure.error_code, "overloaded_error")
        self.assertEqual(failure.retry_after_s, 3600)
        self.assertEqual(failure.received_at, 1000)
        serialized = json.dumps(failure.snapshot())
        for secret in ("sk-secret", "127.0.0.1", "x-private", "private request"):
            self.assertNotIn(secret, serialized)

    def test_429_quota_and_temporary_limits_are_distinct(self):
        req = httpx.Request("POST", "http://127.0.0.1:1")
        for code, expected in (("insufficient_quota", False), ("rate_limit_exceeded", True), ("secret arbitrary string", True)):
            response = httpx.Response(429, request=req, json={"error": {"code": code}})
            exc = openai.RateLimitError("", response=response, body=response.json())
            fact = provider_failure_fact(exc)
            self.assertEqual(is_transient_failure(fact), expected)
            if code.startswith("secret"):
                self.assertIsNone(fact.error_code)

    def test_explicit_timeout_phase_unknown_exception_and_host_rejection(self):
        self.assertEqual(provider_failure_fact(httpx.ConnectTimeout("")).timeout_phase, "connect")
        self.assertIsNone(provider_failure_fact(TimeoutError("")).timeout_phase)
        self.assertEqual(provider_failure_fact(RuntimeError("503 timeout")).kind, "unknown")
        for exc in (ModelRequestCancelled(), ModelCallRejected("request_observer_rejected"), ModelBudgetExceeded()):
            self.assertEqual(decide_retry(provider_failure_fact(exc), RequestBudget.generation()).action, "finish")


class PureBudgetPolicyTests(unittest.TestCase):
    def test_default_jitter_sequence_and_interval_bound(self):
        budget = RequestBudget.generation()
        for number, expected in enumerate((5, 10, 20, 40, 60, 60), 1):
            self.assertEqual(decide_retry(ModelFailure("connection"), budget, failure_number=number).delay_s, expected)
        self.assertEqual(decide_retry(ModelFailure("connection"), budget, jitter=0).delay_s, 4)
        self.assertEqual(decide_retry(ModelFailure("connection"), budget, failure_number=10000, jitter=1).delay_s, 60)

    def test_server_wait_is_lower_bound_and_oversize_is_deferred_not_truncated(self):
        budget = RequestBudget.generation()
        failure = ModelFailure("http_status", 429, retry_after_s=200, received_at=100)
        decision = decide_retry(failure, budget, allow_defer=True, wall_time=110)
        self.assertEqual((decision.action, decision.reason, decision.delay_s), ("defer", "wait_exceeds_budget", 190))
        self.assertEqual(decide_retry(failure, budget, wall_time=110).action, "finish")
        self.assertEqual(decide_retry(ModelFailure("http_status", 429, retry_after_s=30), budget).delay_s, 30)

    def test_nonretryable_and_ambiguous_500_are_not_guessed(self):
        for fact in (None, ModelFailure("unknown"), ModelFailure("json_decode"), ModelFailure("http_status", 401),
                     ModelFailure("http_status", 403), ModelFailure("http_status", 400), ModelFailure("http_status", 500),
                     ModelFailure("http_status", 503, error_code="invalid_request_error")):
            self.assertEqual(decide_retry(fact, RequestBudget.generation()).action, "finish")
        self.assertTrue(is_transient_failure(ModelFailure("http_status", 500, error_code="internal_error")))

    def test_generation_first_keeps_original_timeout_but_window_starts_on_send(self):
        clock = Clock()
        budget = RequestBudget.generation(clock=clock)
        clock.advance(200)
        self.assertIsNone(budget.admit())
        clock.advance(121)
        with self.assertRaisesRegex(ModelBudgetExceeded, "window"):
            budget.admit()
        self.assertEqual(budget.actual_requests, 1)

    def test_timeout_allows_only_one_followup_even_if_that_is_not_timeout(self):
        budget = RequestBudget.generation()
        budget.admit()
        budget.record_failure(ModelFailure("timeout"))
        budget.admit("compatibility")
        budget.record_failure(ModelFailure("http_status", 503))
        self.assertEqual(decide_retry(ModelFailure("http_status", 503), budget).reason, "timeout_allowance_exhausted")
        with self.assertRaisesRegex(ModelBudgetExceeded, "timeout_allowance"):
            budget.admit()
        self.assertEqual(budget.timeout_followup_requests, 1)

    def test_new_actual_attempt_clears_last_failure_but_not_aggregate_counts(self):
        budget = RequestBudget.generation()
        budget.admit()
        budget.record_failure(ModelFailure("http_status", 503))
        budget.admit()
        self.assertIsNone(budget.last_failure)
        self.assertEqual(budget.transport_failures, 1)

    def test_snapshot_has_no_clock_or_sensitive_route_and_explicit_override_works(self):
        budget = RequestBudget.generation(max_requests=1, window_s=9)
        budget.admit()
        snapshot = budget.snapshot()
        self.assertEqual(snapshot["actual_requests"], 1)
        self.assertEqual(snapshot["window_s"], 9)
        self.assertEqual(set(snapshot), {"window_s", "max_requests", "include_first", "actual_requests", "transport_failures",
            "timeout_failures", "timeout_followup_requests", "format_repairs", "compatibility_adjustments", "elapsed_s", "remaining_s"})
        json.dumps(snapshot, allow_nan=False)
        with self.assertRaises(ModelBudgetExceeded):
            budget.admit()

    def test_nested_helpers_share_but_distinct_maintenance_has_own_budget(self):
        outer = RequestBudget.generation()
        inner = RequestBudget.maintenance(3)
        with request_budget_scope(outer):
            with request_budget_scope(inner) as shared:
                self.assertIs(shared, outer)
            with request_budget_scope(inner, independent=True) as independent:
                self.assertIs(independent, inner)
            self.assertIs(current_request_budget(), outer)
        self.assertIsNone(current_request_budget())


class ActualDispatchBudgetTests(unittest.TestCase):
    def test_real_sdk_disables_implicit_retries_and_counts_compatibility(self):
        calls = []
        budget = RequestBudget.generation()
        def handler(request):
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return httpx.Response(400, json={"error": {"message": "unknown parameter: prompt_cache_key"}})
            return httpx.Response(200, json=response_payload())
        llm = runtime(self, handler)
        self.assertEqual(llm.chat.client.max_retries, 0)
        with request_budget_scope(budget):
            llm._create_completion(bundle=llm.chat, payload={"model": "test-model", "messages": [], "prompt_cache_key": "stable"})
        self.assertEqual((len(calls), budget.actual_requests, budget.compatibility_adjustments), (2, 2, 1))
        self.assertEqual(calls[0]["prompt_cache_key"], "stable")
        self.assertNotIn("prompt_cache_key", calls[1])

    def test_actual_generation_entry_compatibility_cannot_get_fresh_budget(self):
        calls = []
        def handler(request):
            calls.append(1)
            return httpx.Response(400, json={"error": {"message": "unknown parameter: prompt_cache_key"}})
        llm = runtime(self, handler)
        engine = generation_engine(llm)
        budget = RequestBudget.generation(max_requests=1)
        with patch("companion_v01.agent.generation.runtime.RequestBudget.generation", return_value=budget):
            exhaust_generator_return(engine._generate_round(
                mode="sync",
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                ),
            ))
        self.assertEqual((len(calls), budget.actual_requests), (1, 1))
        self.assertEqual(budget.last_failure.kind, "budget_exhausted")
        self.assertIsNone(current_request_budget())

    def test_successful_generation_has_one_send_no_wait_and_no_budget_leak(self):
        calls = []
        def handler(request):
            calls.append(1)
            return httpx.Response(200, json=response_payload())
        engine = generation_engine(runtime(self, handler))
        with patch("time.sleep", side_effect=AssertionError("normal success must not wait")):
            _, result = exhaust_generator_return(engine._generate_round(
                mode="sync",
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                ),
            ))
        self.assertEqual(result["speech"], "A safe answer.")
        self.assertEqual(len(calls), 1)
        self.assertIsNone(current_request_budget())

    def test_observer_rejection_and_cancellation_send_nothing(self):
        calls = []
        llm = runtime(self, lambda req: calls.append(req))
        budget = RequestBudget.generation()
        with request_budget_scope(budget):
            result = llm.call_chat_json_result(system_prompt="s", user_prompt="u", fallback=FALLBACK,
                request_observer=lambda request: {"ok": False, "reason": "scope_changed"})
            self.assertEqual(result.failure.kind, "request_observer_rejected")
            with cancellation_scope(lambda: True):
                with self.assertRaises(ModelRequestCancelled):
                    llm._create_completion(bundle=llm.chat, payload={"model": "test-model", "messages": []})
        self.assertEqual((len(calls), budget.actual_requests), (0, 0))

    def test_actual_send_keeps_first_timeout_and_caps_followup_timeout(self):
        clock = Clock()
        timeouts = []
        budget = RequestBudget.generation(clock=clock)
        def create(**kwargs):
            timeouts.append(kwargs.get("timeout"))
            return NS()
        with request_budget_scope(budget):
            ProviderExecutionMixin._dispatch_provider(create, {"timeout": 180})
            clock.advance(115)
            ProviderExecutionMixin._dispatch_provider(create, {"timeout": 180})
        self.assertEqual(timeouts, [180, 5])

    def test_actual_http_timeout_then_compatibility_is_limited_to_one_followup(self):
        calls = []
        budget = RequestBudget.generation()
        def handler(request):
            calls.append(1)
            if len(calls) == 1:
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(400, json={"error": {"message": "unknown parameter: prompt_cache_key"}})
        llm = runtime(self, handler)
        payload = {"model": "test-model", "messages": [], "prompt_cache_key": "stable"}
        with request_budget_scope(budget):
            with self.assertRaises(openai.APITimeoutError):
                llm._create_completion(bundle=llm.chat, payload=payload)
            with self.assertRaisesRegex(ModelBudgetExceeded, "timeout_allowance"):
                llm._create_completion(bundle=llm.chat, payload=payload)
        self.assertEqual((len(calls), budget.actual_requests, budget.timeout_followup_requests), (2, 2, 1))

    def test_stream_failure_keeps_real_progress_not_thinking_or_heartbeat(self):
        clock = Clock()
        budget = RequestBudget.generation(clock=clock)
        class Stream:
            closed = False
            def __iter__(self):
                clock.advance(1)
                yield NS(choices=[])
                clock.advance(1)
                yield NS(choices=[NS(delta=NS(reasoning_content="private thinking", content=None))])
                clock.advance(1)
                yield NS(choices=[NS(delta=NS(content="answer"))])
                clock.advance(2)
                raise httpx.ReadTimeout("")
            def close(self):
                self.closed = True
        source = Stream()
        with request_budget_scope(budget):
            stream = ProviderExecutionMixin._dispatch_provider(lambda **kwargs: source, {"stream": True})
            with self.assertRaises(httpx.ReadTimeout) as raised:
                list(stream)
        fact = provider_failure_fact(raised.exception)
        self.assertEqual(fact.timeout_phase, "stream_idle")
        self.assertEqual((fact.response_elapsed_s, fact.first_output_elapsed_s, fact.last_progress_elapsed_s, fact.elapsed_s), (0, 3, 3, 5))
        self.assertTrue(source.closed)
        self.assertEqual(budget.transport_failures, 1)

    def test_maintenance_hard_deadline_interrupts_poll_not_only_next_chunk(self):
        released = threading.Event()
        entered = threading.Event()
        budget = RequestBudget.maintenance(1, window_s=.05)
        def create(**kwargs):
            entered.set()
            released.wait(2)
            return NS()
        try:
            started = time.monotonic()
            with request_budget_scope(budget):
                with self.assertRaises(ModelBudgetExceeded):
                    ProviderExecutionMixin._dispatch_provider(create, {})
            self.assertLess(time.monotonic() - started, 1)
            self.assertTrue(entered.is_set())
            self.assertEqual(budget.actual_requests, 1)
            self.assertEqual(budget.last_failure.timeout_phase, "total")
        finally:
            released.set()

    def test_format_recovery_and_compatibility_reasons_share_actual_admission(self):
        budget = RequestBudget.generation()
        with request_budget_scope(budget):
            with request_attempt_reason("format_repair"):
                ProviderExecutionMixin._dispatch_provider(lambda **kwargs: NS(), {})
            with request_attempt_reason("compatibility"):
                ProviderExecutionMixin._dispatch_provider(lambda **kwargs: NS(), {})
        self.assertEqual((budget.actual_requests, budget.format_repairs, budget.compatibility_adjustments), (2, 1, 1))

    def test_real_sdk_json_decode_stream_repair_shares_the_logical_budget(self):
        calls = []
        def handler(request):
            body = json.loads(request.content)
            calls.append(body)
            if len(calls) == 1:
                return httpx.Response(200, text="{}{}", headers={"content-type": "application/json"})
            self.assertTrue(body["stream"])
            chunk = {"id": "local", "created": 0, "model": "test-model", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": '{"speech":"Repaired answer.","emotion":"normal","tool_call":null}'}, "finish_reason": "stop"}]}
            return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        llm = runtime(self, handler)
        budget = RequestBudget.generation()
        with request_budget_scope(budget):
            result = llm.call_chat_json_result(system_prompt="s", user_prompt="u", fallback=FALLBACK)
        self.assertFalse(result.error)
        self.assertEqual(result.parsed["speech"], "Repaired answer.")
        self.assertEqual((len(calls), budget.actual_requests, budget.format_repairs), (2, 2, 1))

    def test_independent_memcore_json_propagates_503_429_with_retry_after(self):
        for status in (503, 429):
            with self.subTest(status=status):
                calls = []
                def handler(request):
                    calls.append(1)
                    return httpx.Response(status, headers={"retry-after": "300"},
                        json={"error": {"code": "rate_limit_exceeded" if status == 429 else "overloaded_error", "message": "private"}})
                llm = runtime(self, handler)
                budget = RequestBudget.maintenance(1)
                with request_budget_scope(budget):
                    with self.assertRaises(openai.APIStatusError) as raised:
                        llm.call_memcore_json(system_prompt="s", user_prompt="u", fallback={"summary": ""})
                self.assertEqual(provider_failure_fact(raised.exception).status_code, status)
                self.assertEqual((len(calls), budget.actual_requests), (1, 1))
                self.assertEqual(budget.last_failure.status_code, status)
                self.assertEqual(budget.last_failure.retry_after_s, 300)
                self.assertEqual(decide_retry(budget.last_failure, RequestBudget.maintenance(3)).delay_s, 300)

    def test_sdk_configured_shorter_timeout_is_not_extended_by_budget(self):
        observed = []
        def handler(request):
            observed.append(request.extensions["timeout"])
            return httpx.Response(200, json=response_payload())
        client = sdk(self, handler).with_options(timeout=httpx.Timeout(connect=1, read=2, write=3, pool=4))
        self.addCleanup(client.close)
        with request_budget_scope(RequestBudget.maintenance(1)):
            ProviderExecutionMixin._dispatch_provider(client.chat.completions.create, {"model": "test-model", "messages": []})
        self.assertEqual(observed, [{"connect": 1, "read": 2, "write": 3, "pool": 4}])

    def test_deadline_crossed_after_admission_is_rechecked_before_sdk_http(self):
        clock = Clock()
        budget = RequestBudget.maintenance(1, clock=clock)
        sends = []
        client = sdk(self, lambda request: sends.append(1))
        original_admit = budget.admit
        def paused_admission(reason="request"):
            deadline = original_admit(reason)
            clock.advance(601)  # Deterministic worker pause after admission.
            return deadline
        with patch.object(budget, "admit", side_effect=paused_admission), request_budget_scope(budget):
            with self.assertRaises(ModelBudgetExceeded):
                ProviderExecutionMixin._dispatch_provider(client.chat.completions.create, {"model": "test-model", "messages": []})
        self.assertEqual((budget.actual_requests, len(sends)), (1, 0))

    def test_cancelled_after_admission_is_rechecked_before_sdk_http(self):
        revoked = threading.Event()
        budget = RequestBudget.generation()
        sends = []
        client = sdk(self, lambda request: sends.append(1))
        original_admit = budget.admit
        def revoked_admission(reason="request"):
            deadline = original_admit(reason)
            revoked.set()  # Deterministic revocation after worker admission.
            return deadline
        with patch.object(budget, "admit", side_effect=revoked_admission), request_budget_scope(budget), cancellation_scope(revoked.is_set):
            with self.assertRaises(ModelRequestCancelled):
                ProviderExecutionMixin._dispatch_provider(client.chat.completions.create, {"model": "test-model", "messages": []})
        self.assertEqual((budget.actual_requests, len(sends)), (1, 0))

    def test_cancellation_rechecked_in_worker_before_actual_admission(self):
        checks = []
        budget = RequestBudget.generation()
        sends = []
        def cancelled():
            checks.append(1)
            return len(checks) > 1
        with request_budget_scope(budget), cancellation_scope(cancelled):
            with self.assertRaises(ModelRequestCancelled):
                ProviderExecutionMixin._dispatch_provider(lambda **kwargs: sends.append(1), {})
        self.assertEqual((len(sends), budget.actual_requests), (0, 0))


class RealMemcoreBudgetTests(unittest.TestCase):
    scope = prefix_fixtures.PrefixManagerTests.scope
    setUp = prefix_fixtures.PrefixManagerTests.setUp
    tools = prefix_fixtures.PrefixManagerTests.tools
    context = prefix_fixtures.PrefixManagerTests.context
    capture = prefix_fixtures.PrefixManagerTests.capture

    def test_temp_sqlite_real_capture_commit_and_sdk_compatibility_count(self):
        calls = []
        budgets = []
        def handler(request):
            calls.append(json.loads(request.content))
            budgets.append(current_request_budget())
            if len(calls) == 1:
                return httpx.Response(400, json={"error": {"message": "unknown parameter: prompt_cache_key"}})
            return summary_stream_response('{"memo":"Verified A; continue with B."}')
        del self.llm._create_completion
        self.llm.chat = ModelBundle(sdk(self, handler), "test-model")
        self.llm.settings = replace(self.llm.settings, prompt_cache_hints_force=True)
        self.tools()
        context, payloads = self.context()
        self.capture(context, payloads)
        with patch("companion_v01.memcore_integration.adapters._wait_before_retry", side_effect=AssertionError("no outer retry needed")):
            stats = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)["stats"]
        self.assertEqual(stats["working_status"], "committed", stats)
        self.assertEqual(len(calls), 2)
        self.assertIs(budgets[0], budgets[1])
        self.assertEqual((budgets[0].actual_requests, budgets[0].compatibility_adjustments), (2, 1))
        self.assertEqual(budgets[0].window_s, 600)
        self.assertTrue(budgets[0].include_first)
        self.assertEqual(calls[0]["messages"], calls[1]["messages"])
        self.assertEqual(calls[0]["tool_choice"], "none")
        self.assertIn("Verified A", str(self.context()[1]))

    def test_memcore_prefix_adapter_http_limit_includes_compatibility_and_reports_actual(self):
        calls = []
        def handler(request):
            calls.append(1)
            return httpx.Response(400, json={"error": {"message": "unknown parameter: prompt_cache_key"}})
        del self.llm._create_completion
        self.llm.chat = ModelBundle(sdk(self, handler), "test-model")
        captured = self.capture(*self.context())
        result = build_akane_llm_client(self.llm).call(LLMRequest(TaskType.SUMMARY, "contract", "source", max_retries=0,
            fallback={}, chat_prefix=prefix_fixtures.prefix(captured)))
        self.assertFalse(result.ok)
        self.assertEqual((len(calls), result.attempts), (1, 1))

    def test_independent_adapter_has_own_maintenance_budget_not_outer_generation(self):
        observed = []
        def handler(request):
            observed.append(current_request_budget())
            return summary_stream_response('{"summary":"A useful summary"}')
        llm = runtime(self, handler)
        outer = RequestBudget.generation(max_requests=1)
        with request_budget_scope(outer):
            result = build_akane_llm_client(llm).call(LLMRequest(TaskType.SUMMARY, "contract", "source", max_retries=0,
                fallback={"summary": ""}))
            self.assertIs(current_request_budget(), outer)
        self.assertTrue(result.ok)
        self.assertEqual((len(observed), observed[0].actual_requests, outer.actual_requests), (1, 1, 0))
        self.assertEqual(observed[0].window_s, 600)


if __name__ == "__main__":
    unittest.main()
