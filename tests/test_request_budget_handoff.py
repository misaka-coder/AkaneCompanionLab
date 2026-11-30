"""The hard-window guard consumes prior real chat usage, never synthetic pressure."""

from concurrent.futures import Future
from contextlib import ExitStack
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI

import config
from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.prompts import assembly
from companion_v01.prompts.contracts import ContextRequest
from services.internal_stream_observation import observe_httpx_response
from tests import test_tool_exposure_wire as wire_fixtures


class RequestBudgetHandoffTests(unittest.TestCase):
    compaction_request_mode = "chat_prefix"
    begin = wire_fixtures.ToolExposureWireTests.begin
    finish = wire_fixtures.ToolExposureWireTests.finish

    def setUp(self):
        wire_fixtures.ToolExposureWireTests.setUp(self)
        self.protocol = "openai"
        # Retrying uses the actual SDK boundary but not real-time backoff.
        self.stack.enter_context(patch("companion_v01.memcore_integration.adapters._wait_before_retry"))
        self.stack.enter_context(patch.object(self.manager, "compact_due_background"))

    def provider(self, *, failure=False):
        def send(request):
            payload = json.loads(request.content)
            self.requests.append(deepcopy(payload))
            if payload.get("stream"):
                if failure:
                    return httpx.Response(503, json={"error": {"message": "controlled unavailable"}})
                content = json.dumps({"diary_summary": "Verified older fixture history."})
                base = {"id": "controlled", "object": "chat.completion.chunk", "created": 1, "model": "wire-test"}
                events = [
                    {**base, "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}]},
                    {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                ]
                body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=body + "data: [DONE]\n\n")
            response = {"id": "controlled", "object": "chat.completion", "created": 1, "model": "wire-test",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"speech":"Done"}'},
                                     "finish_reason": "stop"}]}
            if self.input_tokens is not None:
                response["usage"] = {"prompt_tokens": self.input_tokens, "completion_tokens": 10,
                                     "total_tokens": self.input_tokens + 10}
            return httpx.Response(200, json=response)

        client = OpenAI(api_key="fixture", base_url="http://test.invalid/v1", max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(send),
                                                 event_hooks={"response": [observe_httpx_response]}))
        client._akane_protocol = "openai"
        self.stack.callback(client.close)
        bundle = ModelBundle(client, "wire-test")
        with ExitStack() as setup:
            for name in ("_build_chat_bundle", "_build_aux_bundle", "_build_memcore_summary_bundle"):
                setup.enter_context(patch.object(LLMRuntime, name, return_value=bundle))
            setup.enter_context(patch.object(LLMRuntime, "_build_vision_bundle", return_value=None))
            self.engine.llm = LLMRuntime(settings=BotSettingsView(llm_context_window=300_000,
                llm_auto_compact_token_limit=0, prompt_cache_hints_enabled=True,
                prompt_cache_hints_force=True), log_dir=self.root / "llm")
        self.manager.llm = self.engine.llm

    def prepare(self, *, window=300_000, output=1024):
        with (patch.object(config, "LLM_AUTO_COMPACT_TOKEN_LIMIT", 0),
              patch.object(config, "LLM_CONTEXT_WINDOW", window),
              patch.object(config, "LLM_CHAT_MAX_OUTPUT_TOKENS", output, create=True)):
            return assembly.prepare_context(
                self.engine,
                request=ContextRequest(
                    **self.scope, user_message=self.text, current_user_source_id=self.source,
                    recent_raw=[], confirmed_snippets=[], now_ts=110, client_context=self.client_context,
                    enable_native_tools=True, request_projection_state=self.state,
                ),
            )

    def send_main(self, prepared, *, tokens=None):
        observer = self.engine._build_memcore_request_observer(
            generation_context=prepared, request_projection_state=self.state, **self.scope,
        )
        kwargs = self.engine._build_generation_request_kwargs(
            generation_context=prepared, request_projection_state=self.state, user_images=None,
            chat_model_override="", execution_target=None, prompt_cache_key=self.engine._generation_cache_key(prepared),
            retry_note="", request_observer=observer, allow_tool_call=True,
        )
        with patch.object(self, "input_tokens", tokens):
            result = self.engine.llm.call_chat_json_result(**kwargs)
        self.assertFalse(result.error, result.error)
        self.assertEqual(prepared["memcore_request_projection"]["status"], "recorded", prepared)
        return self.system._compaction._chat_context

    def setup_history(self, *, failure=False):
        self.provider(failure=failure)
        self.begin(1, "Complete older user evidence. " * 3500)
        self.system = self.manager._get_system(**self.scope)
        self.assertEqual(self.system.config.compaction_request_mode, "chat_prefix")
        self.old_turn = self.turn
        self.send_main(self.prepare())
        self.finish()
        for index in (2, 3):
            self.begin(index)
            self.send_main(self.prepare())
            self.finish()
        self.begin(4, "Current request stays intact.")

    def assert_window_pressure(self, prepared):
        budget = prepared["prompt_budget"]
        self.assertEqual(budget["limit_tokens"], 16_000 - 1024)
        self.assertGreater(budget["initial_estimated_tokens"], budget["limit_tokens"])
        self.assertLessEqual(budget["final_estimated_tokens"], budget["limit_tokens"])
        self.assertTrue(budget["compact_attempted"])
        self.assertIn("Current request stays intact.", prepared["user_prompt"])
        return budget

    def test_normal_budget_does_not_capture_or_maintain(self):
        self.provider()
        self.begin(1)
        with (patch.object(self.manager, "capture_compaction_request") as capture,
              patch.object(self.manager, "compact_due_sync") as compact):
            prepared = self.prepare()
        budget = prepared["prompt_budget"]
        self.assertLess(budget["initial_estimated_tokens"], budget["limit_tokens"])
        self.assertFalse(budget["compact_attempted"])
        capture.assert_not_called()
        compact.assert_not_called()
        self.assertEqual(self.requests, [])

    def test_over_budget_without_usage_trims_complete_old_group_without_provider_call(self):
        self.setup_history()
        unmeasured = self.send_main(self.prepare())
        self.assertEqual(unmeasured.reported_input_tokens, 0)
        request_count = len(self.requests)
        original_entries = self.system.get_turn_entries(self.old_turn)
        with patch.object(self.manager, "capture_compaction_request") as capture:
            prepared = self.prepare(window=16_000)
        capture.assert_not_called()
        budget = self.assert_window_pressure(prepared)
        self.assertEqual(budget["trimmed_layers"], ["memcore_history"])
        self.assertEqual(budget["trimmed_history_messages"], 2)
        self.assertEqual(len(self.requests), request_count)
        self.assertIs(self.system._compaction._chat_context, unmeasured)
        self.assertEqual(self.system.get_turn_entries(self.old_turn), original_entries)

    def test_over_budget_applies_measured_history_with_frozen_schema_cache_and_following_request(self):
        self.setup_history()
        before_context = self.prepare()
        snapshot = self.send_main(before_context, tokens=self.system.config.tool_card_input_token_trigger)
        old_frozen = deepcopy(snapshot.transport.payload)
        old_wire = deepcopy(self.requests[-1])
        before = len(self.requests)
        self.assertTrue(old_wire["tools"])
        self.assertTrue(old_wire["prompt_cache_key"])
        self.manager.compact_due_background.assert_called_once_with(provider_profile="openai_chat", **self.scope)

        with patch.object(self.manager, "capture_compaction_request") as capture:
            prepared = self.prepare(window=16_000)
        capture.assert_not_called()
        budget = self.assert_window_pressure(prepared)
        self.assertEqual(budget["trimmed_layers"], [])
        self.assertEqual(before + 1, len(self.requests), "one real maintenance call; no measurement probe")
        summary = self.requests[-1]
        self.assertTrue(summary["stream"])
        self.assertEqual(summary["tool_choice"], "none")
        for key in ("tools", "prompt_cache_key", "model"):
            self.assertEqual(summary[key], old_wire[key], key)
        self.assertEqual(summary["messages"][:-1], old_wire["messages"][:len(summary["messages"]) - 1])
        self.assertIn("Complete older user evidence.", str(summary["messages"][:-1]))
        self.assertIn("Verified older fixture history.", str(prepared["history_turns"]))
        self.assertEqual(prepared["native_tools"], before_context["native_tools"])
        self.assertIs(self.system._compaction._chat_context, snapshot)
        self.send_main(prepared)
        self.assertEqual(self.requests[-1]["tools"], summary["tools"])
        self.assertIn("Verified older fixture history.", str(self.requests[-1]["messages"]))
        self.assertEqual(snapshot.transport.payload, old_frozen)

    def test_compaction_failure_falls_back_to_trim_without_replacing_evidence(self):
        self.setup_history(failure=True)
        snapshot = self.send_main(self.prepare(), tokens=self.system.config.tool_card_input_token_trigger)
        old_frozen = deepcopy(snapshot.transport.payload)
        original_entries = self.system.get_turn_entries(self.old_turn)
        before = len(self.requests)
        prepared = self.prepare(window=16_000)
        budget = self.assert_window_pressure(prepared)
        self.assertTrue(self.requests[before:])
        self.assertTrue(all(req.get("stream") for req in self.requests[before:]))
        self.assertEqual(budget["trimmed_history_messages"], 2)
        self.assertIs(self.system._compaction._chat_context, snapshot)
        self.assertEqual(snapshot.transport.payload, old_frozen)
        self.assertEqual(self.system.get_turn_entries(self.old_turn), original_entries)
        self.assertIn("Complete older user evidence.", str(self.prepare()["history_turns"]))

    def test_cancelled_hard_window_wait_neither_sends_nor_cancels_shared_maintenance(self):
        self.setup_history()
        snapshot = self.send_main(self.prepare(), tokens=self.system.config.tool_card_input_token_trigger)
        before = len(self.requests)
        key = self.manager._compaction_namespace_key(self.system)
        active = Future()
        sync = self.manager.compact_due_sync
        receipts = []

        def record(**kwargs):
            receipts.append(sync(**kwargs))
            return receipts[-1]

        with (patch.dict(self.manager._background_compactions, {key: active}),
              patch.object(self.manager, "compact_due_sync", side_effect=record),
              cancellation_scope(lambda: True)):
            prepared = self.prepare(window=16_000)
            self.assert_window_pressure(prepared)
            self.assertIs(self.system._compaction._chat_context, snapshot)
            with self.assertRaises(ModelRequestCancelled):
                self.send_main(prepared)
        self.assertEqual([receipt["reason"] for receipt in receipts], ["request_cancelled"])
        self.assertFalse(active.done())
        self.assertEqual(len(self.requests), before)
        # Cancellation neither runs maintenance nor reports a new measurement.
        self.manager.compact_due_background.assert_called_once()


if __name__ == "__main__":
    unittest.main()
