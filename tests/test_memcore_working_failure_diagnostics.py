"""Safe raw-history summary diagnostics on the adapter, publication and log path."""
from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import httpx
from memcore import LLMRequest, TaskType
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
import requests

from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.memcore_integration.compaction.scheduling import MemcoreCompactionMixin
from companion_v01.model_runtime.runtime import LLMRuntime
from services.internal_stream_observation import observe_httpx_response
from tests import test_memcore_chat_prefix as fixtures


class LLMFailureCodeHostTests(unittest.TestCase):
    def test_exception_types_and_exact_local_contracts_are_classified(self):
        request = httpx.Request("POST", "https://example.test/v1/responses")
        response = httpx.Response(503, request=request)
        cases = [
            (TimeoutError("private timeout body"), "timeout"),
            (httpx.ReadTimeout("private timeout body"), "timeout"),
            (requests.exceptions.Timeout("private timeout body"), "timeout"),
            (APITimeoutError(request=request), "timeout"),
            (ConnectionError("private network body"), "connection_error"),
            (httpx.ConnectError("private network body", request=request), "connection_error"),
            (requests.exceptions.ConnectionError("private network body"), "connection_error"),
            (APIConnectionError(message="private network body", request=request), "connection_error"),
            (requests.exceptions.HTTPError("private HTTP body"), "http_error"),
            (httpx.HTTPStatusError("private HTTP body", request=request, response=response), "http_error"),
            (APIStatusError("private HTTP body", response=response, body={"private": "body"}), "http_error"),
            (json.JSONDecodeError("private JSON body", "private", 0), "invalid_json"),
            (ValueError("memcore_chat_prefix_transport_unavailable"), "transport_unavailable"),
            (ValueError("memcore_prefix_prompt_exceeds_context_window"), "context_window_exceeded"),
            (ValueError("memcore_prefix_unexpected_tool_call"), "unexpected_tool_call"),
            (ValueError("memcore_prefix_response_truncated"), "response_truncated"),
            (ValueError("memcore_prefix_invalid_json"), "invalid_json"),
            (RuntimeError("timeout private provider error"), "llm_call_failed"),
            (ValueError("memcore_prefix_invalid_json private suffix"), "llm_call_failed"),
        ]
        for error, code in cases:
            with self.subTest(error_type=type(error).__name__, expected=code):
                runtime = NS(call_memcore_json=Mock(side_effect=error))
                result = build_akane_llm_client(runtime).call(
                    LLMRequest(TaskType.SUMMARY, "contract", "source", max_retries=0, fallback={})
                )
                self.assertFalse(result.ok)
                self.assertEqual(result.failure_code, code)
                self.assertEqual(result.attempts, 1)
                self.assertGreaterEqual(result.latency_ms, 0)

    def test_fallback_and_invalid_types_keep_distinct_codes(self):
        for value, code in (({}, "fallback_returned"), ([], "invalid_json"), ("private", "invalid_json")):
            with self.subTest(code=code, value_type=type(value).__name__):
                runtime = NS(call_memcore_json=Mock(return_value=value))
                result = build_akane_llm_client(runtime).call(
                    LLMRequest(TaskType.SUMMARY, "contract", "source", max_retries=0, fallback={})
                )
                self.assertEqual(result.failure_code, code)
                self.assertFalse(result.ok)

    def test_shutdown_has_no_provider_attempt(self):
        runtime = NS(call_memcore_json=Mock())
        result = build_akane_llm_client(runtime, cancellation_requested=lambda: True).call(
            LLMRequest(TaskType.SUMMARY, "contract", "source", fallback={})
        )
        self.assertEqual(result.failure_code, "cancelled")
        self.assertEqual(result.attempts, 0)
        runtime.call_memcore_json.assert_not_called()


class HistoryFailureHostTests(unittest.TestCase):
    scope = fixtures.PrefixManagerTests.scope
    setUp = fixtures.PrefixManagerTests.setUp
    context = fixtures.PrefixManagerTests.context

    def projection(self):
        return self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)

    def prepare(self, *, response_text=None):
        self.wires = []

        def send(request):
            self.wires.append(json.loads(request.content))
            if response_text is None:
                raise httpx.ReadTimeout("private-provider-error-body", request=request)
            base = {"id": "controlled", "object": "chat.completion.chunk", "created": 1, "model": self.llm.chat.model}
            events = [
                {**base, "choices": [{"index": 0, "delta": {"content": response_text}, "finish_reason": None}]},
                {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=body + "data: [DONE]\n\n")

        client = OpenAI(api_key="fixture", base_url="http://test.invalid/v1", max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(send),
                                                 event_hooks={"response": [observe_httpx_response]}))
        self.addCleanup(client.close)
        client._akane_protocol, client._akane_bundle_role = "openai", "chat"
        self.llm.chat.client = client
        source = fixtures.seed_closed_history(self)
        context, payloads = self.context(source)
        self.snapshot = fixtures.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        self.frozen_wire = deepcopy(self.snapshot.transport.payload)
        # The prior main usage goes through the fixture dispatch, but run the
        # actual SDK boundary for maintenance, so admission counts are real.
        self.llm._create_completion = LLMRuntime._create_completion.__get__(self.llm)
        return self.projection()

    def compact_history(self, *, level):
        with (patch("companion_v01.memcore_integration.adapters._wait_before_retry"),
              self.assertLogs("akane.memcore", level=level) as captured):
            receipt = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertTrue(receipt["ok"], receipt)
        stats = receipt["stats"]
        self.assertEqual(stats["compaction_stage"], "history", stats)
        return stats, "\n".join(captured.output)

    def assert_admissions(self, *, attempts, committed, reason):
        recovery = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(recovery["actual_attempts"], attempts, recovery)
        self.assertEqual(recovery["attempts_basis"], "sdk_admissions", recovery)
        self.assertEqual(recovery["committed"], committed, recovery)
        self.assertIs(recovery["history_preserved"], not committed, recovery)
        self.assertEqual(recovery["last_reason"], reason, recovery)
        self.assertEqual(recovery["state"], "compacted" if committed else "needs_attention", recovery)
        self.assertEqual(len(self.wires), attempts)
        self.assertIs(self.system._compaction._chat_context, self.snapshot)
        self.assertEqual(self.snapshot.transport.payload, self.frozen_wire)
        for wire in self.wires:
            self.assertTrue(wire["stream"])
            self.assertEqual(wire["tool_choice"], "none")
            self.assertEqual(wire["messages"][:-1], self.frozen_wire["messages"][:len(wire["messages"]) - 1])

    def assert_failure(self, before, *, code, attempts, private):
        stats, log = self.compact_history(level="WARNING")
        self.assertEqual(stats["status"], "failed", stats)
        self.assertEqual(stats["reason"], "summary_retry_pending", stats)
        self.assertEqual(stats["summary_failure_code"], code, stats)
        self.assertEqual(stats["summary_llm_attempts"], attempts, stats)
        self.assertGreaterEqual(stats["summary_llm_latency_ms"], 0, stats)
        self.assertEqual(stats["summaries_created"], 0, stats)
        self.assertEqual(self.projection(), before)
        self.assertIn("summary_failure_code=" + code, log)
        self.assertNotIn(private, log + str(stats))
        self.assert_admissions(attempts=attempts, committed=False, reason=code)

    def test_timeout_leaves_projection_unchanged_and_exposes_only_safe_code(self):
        self.assert_failure(self.prepare(), code="timeout", attempts=3, private="private-provider-error-body")

    def test_wrong_summary_shape_is_missing_not_transport_failure(self):
        before = self.prepare(response_text='{"memos":{"T1":"private-wrong-turn-list"}}')
        self.assert_failure(before, code="summary_missing", attempts=1, private="private-wrong-turn-list")

    def test_invalid_json_on_actual_prefix_keeps_distinct_code_and_projection(self):
        before = self.prepare(response_text="private-invalid-response-body")
        self.assert_failure(before, code="invalid_json", attempts=3, private="private-invalid-response-body")

    def test_correct_summary_commits_and_retains_call_metrics(self):
        self.prepare(response_text='{"diary_summary":"Verified older history."}')
        stats, log = self.compact_history(level="INFO")
        self.assertEqual(stats["status"], "compacted", stats)
        self.assertFalse(stats.get("summary_failure_code"), stats)
        self.assertEqual(stats["summary_llm_attempts"], 1, stats)
        self.assertGreaterEqual(stats["summary_llm_latency_ms"], 0, stats)
        self.assertEqual(stats["source_turn_count"], 2, stats)
        self.assertGreater(stats["before_projected_tokens"], stats["after_projected_tokens"], stats)
        self.assertNotIn("Verified older history.", log)
        self.assertIn("summary_failure_code=none", log)
        self.assertIn("Verified older history.", str(self.projection()["messages"]))
        self.assert_admissions(attempts=1, committed=True, reason="")


class HistoryFailureLogTests(unittest.TestCase):
    def log(self, stats, level):
        with self.assertLogs("akane.memcore", level=level) as captured:
            MemcoreCompactionMixin._log_compaction_stats(stats, namespace_hash="fixture", requested_profile="openai_chat")
        self.assertEqual([record.levelname for record in captured.records], [level])
        return captured.output[0]

    def test_failed_stale_and_no_savings_history_results_are_warnings(self):
        for status, reason in (("failed", "summary_retry_pending"),
                               ("blocked_by_open_turn", "history_open_turn_in_prefix"),
                               ("stale_batch", "history_request_changed"),
                               ("not_due", "history_prefix_no_savings")):
            with self.subTest(status=status, reason=reason):
                log = self.log({"status": status, "compaction_stage": "history", "reason": reason}, "WARNING")
                self.assertIn("status=" + status, log)
                self.assertIn("stage=history", log)
                self.assertIn("reason=" + reason, log)

    def test_waiting_for_real_usage_is_debug(self):
        for reason in ("awaiting_chat_input_usage", "awaiting_current_projection_usage",
                       "awaiting_tool_card_projection_usage", "below_tool_card_input_threshold"):
            with self.subTest(reason=reason):
                log = self.log({"status": "not_due", "reason": reason}, "DEBUG")
                self.assertIn("reason=" + reason, log)

    def test_untrusted_failure_code_and_numeric_payloads_do_not_enter_log(self):
        stats = {
            "status": "failed", "compaction_stage": "history", "reason": "summary_retry_pending",
            "summary_failure_code": "private-token-with-valid-slug-shape",
            "tool_card_failure_code": "private-handoff-response",
            "reported_input_tokens": "private-usage",
            "before_projected_tokens": {"secret": "private-dict"},
            "error": "private-error-body", "data": {"summary": "private-summary-body"},
        }
        log = self.log(stats, "WARNING")
        self.assertIn("summary_failure_code=llm_call_failed", log)
        self.assertIn("tool_card_failure_code=llm_call_failed", log)
        self.assertIn("input_reported=0", log)
        self.assertIn("before_estimate=0", log)
        self.assertNotIn("private-", log)

    def test_empty_summary_diagnostics_do_not_claim_an_error(self):
        self.assertIn("summary_failure_code=none", self.log({"status": "compacted", "compaction_stage": "tool_cards"}, "INFO"))

    def test_structural_not_due_above_history_trigger_warns_while_normal_waiting_stays_debug(self):
        for stats in (
            {
                "status": "not_due",
                "compaction_stage": "history",
                "reason": "history_prefix_not_in_request",
                "reported_input_tokens": 250_000,
                "history_input_token_trigger": 180_000,
            },
            {
                "status": "not_due",
                "compaction_stage": "history",
                "reason": "tool_card_batch_not_ready",
                "history_fallback_reason": "history_prefix_not_in_request",
                "reported_input_tokens": 250_000,
                "history_input_token_trigger": 180_000,
            },
        ):
            with self.subTest(stats=stats):
                log = self.log(stats, "WARNING")
                self.assertIn("input_reported=250000", log)

        for reason in (
            "tool_card_handoff_awaiting_new_request",
            "history_open_turn_in_prefix",
            "history_recent_turn_window",
        ):
            with self.subTest(reason=reason):
                log = self.log(
                    {
                        "status": "not_due",
                        "compaction_stage": "history",
                        "reason": reason,
                        "reported_input_tokens": 250_000,
                        "history_input_token_trigger": 180_000,
                    },
                    "DEBUG",
                )
                self.assertIn("reason=" + reason, log)


if __name__ == "__main__":
    unittest.main()
