"""Chat/Responses wire bounds without rewriting durable or private history."""
from copy import deepcopy
import hashlib
import threading
from types import SimpleNamespace as NS
import unittest

from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
from companion_v01.model_runtime.requests.tool_call_ids import bound_tool_call_ids
from services import provider_continuation as continuation
from tests.test_memcore_chat_prefix import CompletionStream


def pair(identity, arguments='{"q":"unchanged"}'):
    return [{"role": "assistant", "content": "checking", "tool_calls": [
        {"id": identity, "type": "function", "function": {"name": "lookup", "arguments": arguments}}]},
        {"role": "tool", "tool_call_id": identity, "content": "real result"}]


class ToolCallIdLimitsTests(unittest.TestCase):
    def setUp(self):
        self.runtime = LLMRuntime.__new__(LLMRuntime)
        self.runtime.settings = BotSettingsView(prompt_cache_hints_enabled=False)
        self.runtime._metrics = {}
        self.runtime._metrics_lock = threading.RLock()
        self.long = "tool" + "x" * 64  # historical 68-character ID

    def bundle(self, protocol):
        seen = []
        def create(**wire):
            seen.append(deepcopy(wire))
            return NS(status="completed", output=[], output_text="ok", usage=None,
                      choices=[NS(message=NS(content="ok", tool_calls=[]))])
        return NS(model="fixture", client=NS(_akane_protocol=protocol,
            base_url="https://example.invalid/v1", chat=NS(completions=NS(create=create)),
            responses=NS(create=create))), seen

    def test_bounds_only_correlation_fields_and_preserves_original(self):
        source = pair(self.long, arguments='{"id":"' + self.long + '"}')
        source.append({"role": "user", "content": self.long})
        before = deepcopy(source)
        wire = bound_tool_call_ids(source, protocol="chat")
        alias = wire[0]["tool_calls"][0]["id"]
        self.assertEqual(len(alias), 64)
        self.assertEqual(wire[1]["tool_call_id"], alias)
        self.assertEqual(wire[2]["content"], self.long)
        self.assertEqual(wire[0]["tool_calls"][0]["function"], source[0]["tool_calls"][0]["function"])
        self.assertEqual(source, before)
        self.assertEqual(bound_tool_call_ids(wire, protocol="chat"), wire)
        self.assertEqual(bound_tool_call_ids(source, protocol="chat"), wire)

    def test_lengths_1_and_64_and_short_ids_stay_byte_identical(self):
        for identity in ("x", "call-original", "z" * 64):
            source = pair(identity)
            self.assertEqual(bound_tool_call_ids(source, protocol="chat"), source)

    def test_common_prefix_ids_do_not_collapse_and_order_does_not_matter(self):
        left, right = self.long + "left", self.long + "right"
        source = pair(left) + pair(right)
        wire = bound_tool_call_ids(source, protocol="chat")
        self.assertNotEqual(wire[0]["tool_calls"][0]["id"], wire[2]["tool_calls"][0]["id"])
        reversed_wire = bound_tool_call_ids(pair(right) + pair(left), protocol="chat")
        self.assertEqual(wire[:2], reversed_wire[2:])
        self.assertEqual(wire[2:], reversed_wire[:2])

    def test_reserves_legal_ids_even_when_they_occur_later(self):
        reserved = hashlib.sha256(self.long.encode()).hexdigest()
        source = pair(self.long) + pair(reserved)
        wire = bound_tool_call_ids(source, protocol="chat")
        self.assertNotEqual(wire[0]["tool_calls"][0]["id"], reserved)
        self.assertEqual(wire[2:4], source[2:4])
        self.assertEqual(wire[0]["tool_calls"][0]["id"], wire[1]["tool_call_id"])

    def test_responses_wire_changes_call_id_not_item_id_or_opaque_data(self):
        source = [{"type": "reasoning", "id": "reasoning-original", "encrypted_content": self.long},
                  {"type": "function_call", "id": "fc_original", "call_id": self.long,
                   "name": "lookup", "arguments": "{}", "status": "completed"},
                  {"type": "function_call_output", "call_id": self.long, "output": "real result"}]
        before = deepcopy(source)
        wire = bound_tool_call_ids(source, protocol="responses")
        self.assertEqual(wire[0], source[0])
        self.assertEqual(wire[1]["id"], "fc_original")
        self.assertEqual(len(wire[1]["call_id"]), 64)
        self.assertEqual(wire[1]["call_id"], wire[2]["call_id"])
        self.assertEqual(source, before)

    def test_responses_normal_history_and_private_continuation_use_same_alias(self):
        bundle, seen = self.bundle("responses")
        history = pair(self.long)
        before = deepcopy(history)
        expected = self.runtime._responses_input_from_messages(history)
        # Signed/private replay expands into output items before wire aliasing.
        state = {"route": continuation.route(bundle), "calls": continuation.batch(history[0]),
                 "data": {"responses": [
                     {"type": "reasoning", "id": "r_fixture", "encrypted_content": "opaque"},
                     {"type": "function_call", "id": "fc_fixture", "call_id": self.long,
                      "name": "lookup", "arguments": '{"q":"unchanged"}'}]}}
        history[0][continuation.FIELD] = state
        private_before = deepcopy(history)
        wire = self.runtime._responses_input_from_messages(history)
        calls = [item for item in wire if item.get("type") == "function_call"]
        outputs = [item for item in wire if item.get("type") == "function_call_output"]
        self.assertEqual(calls[0]["call_id"], outputs[0]["call_id"])
        self.assertEqual(calls[0]["call_id"], expected[1]["call_id"])
        self.assertEqual(wire[0]["encrypted_content"], "opaque")
        self.assertEqual(calls[0]["id"], "fc_fixture")
        self.assertEqual(history, private_before)
        self.assertEqual(continuation.public_message(history[0]), before[0])
        self.runtime._create_completion(bundle=bundle, payload={"model": "fixture", "messages": history})
        self.assertEqual(seen[0]["input"], wire)
        self.assertEqual(history, private_before)

    def test_real_dispatch_and_request_observation_match_wire_not_durable_ids(self):
        for protocol in ("openai", "responses"):
            with self.subTest(protocol=protocol):
                bundle, seen = self.bundle(protocol)
                history = pair(self.long)
                before = deepcopy(history)
                payload = self.runtime._build_completion_kwargs(bundle=bundle, system_prompt="system",
                    user_prompt="current", history_turns=history, temperature=0.1)
                observations = []
                self.runtime._observe_completion_request(bundle=bundle, payload=payload,
                    observer=observations.append, persistent_turn_messages=[{"role": "user", "content": "current"}])
                self.runtime._create_completion(bundle=bundle, payload=payload)
                wire = seen[0]["input"] if protocol == "responses" else seen[0]["messages"][1:]
                self.assertEqual(observations[0]["audit_history_messages"], wire)
                self.assertEqual(observations[0]["history_messages"][0]["tool_calls"][0]["id"], self.long)
                self.assertEqual(history, before)
                self.assertEqual(payload["messages"][1]["tool_calls"][0]["id"], self.long)

    def test_chat_private_extras_and_original_arguments_survive_wire_rewrite(self):
        bundle, seen = self.bundle("openai")
        history = pair(self.long)
        calls = continuation.batch(history[0])
        history[0][continuation.FIELD] = {"route": continuation.route(bundle), "calls": calls,
            "data": {"openai": {self.long: {"google": {"thought_signature": "opaque-signature"}}}}}
        before = deepcopy(history)
        self.runtime._create_completion(bundle=bundle, payload={"messages": history})
        wire = seen[0]["messages"]
        self.assertEqual(wire[0]["tool_calls"][0]["extra_content"],
            {"google": {"thought_signature": "opaque-signature"}})
        self.assertEqual(wire[0]["tool_calls"][0]["id"], wire[1]["tool_call_id"])
        self.assertEqual(len(wire[1]["tool_call_id"]), 64)
        self.assertEqual(history, before)

    def test_compatibility_retry_reuses_identical_aliases(self):
        bundle, seen = self.bundle("openai")
        original_create = bundle.client.chat.completions.create
        def create(**wire):
            result = original_create(**wire)
            if "prompt_cache_key" in wire:
                raise TypeError("unsupported prompt_cache_key")
            return result
        bundle.client.chat.completions.create = create
        self.runtime._create_completion(bundle=bundle, payload={"messages": pair(self.long), "prompt_cache_key": "fixture"})
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["messages"], seen[1]["messages"])

    def test_prefix_estimate_sees_bounded_ids_without_altering_snapshot(self):
        for protocol in ("openai", "responses"):
            with self.subTest(protocol=protocol):
                bundle, _ = self.bundle(protocol)
                payload = {"messages": pair(self.long)}
                before = deepcopy(payload)
                bodies = []
                self.runtime._estimate_prompt_payload_tokens = lambda data: bodies.append(data) or 123
                self.assertEqual(self.runtime._estimate_compaction_input_tokens(bundle, payload), 123)
                body = bodies[0]["messages"]
                wire = body["input"] if protocol == "responses" else body["messages"]
                identity = wire[1]["call_id"] if protocol == "responses" else wire[1]["tool_call_id"]
                self.assertEqual(len(identity), 64)
                self.assertEqual(payload, before)

    def test_non_openai_native_blocks_are_not_rewritten(self):
        blocks = [{"role": "assistant", "content": [
            {"type": "tool_use", "id": self.long, "name": "lookup", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": self.long, "content": "ok"}]}]
        self.assertEqual(bound_tool_call_ids(blocks, protocol="chat"), blocks)

    def test_parallel_calls_with_reverse_result_order_keep_each_payload(self):
        source = [{"role": "assistant", "tool_calls": [
            pair(self.long)[0]["tool_calls"][0], pair(self.long + "other")[0]["tool_calls"][0],
            pair("unchanged")[0]["tool_calls"][0]]},
            {"role": "tool", "tool_call_id": self.long + "other", "content": "second"},
            {"role": "tool", "tool_call_id": self.long, "content": "first"},
            {"role": "tool", "tool_call_id": "unchanged", "content": "short"}]
        wire = bound_tool_call_ids(source, protocol="chat")
        first, second, short = [c["id"] for c in wire[0]["tool_calls"]]
        self.assertEqual([r["tool_call_id"] for r in wire[1:]], [second, first, short])
        self.assertEqual([r["content"] for r in wire[1:]], ["second", "first", "short"])

    def test_real_prefix_fork_sends_bounded_ids_with_explicit_180_second_budget(self):
        for protocol in ("openai", "responses"):
            with self.subTest(protocol=protocol):
                bundle, seen = self.bundle(protocol)
                def create(**wire):
                    seen.append(deepcopy(wire))
                    if protocol == "responses":
                        # Feed native events through the real Responses adapter,
                        # including an explicitly successful protocol terminal.
                        return (event for event in [
                            NS(type="response.output_text.delta", delta='{"summary":"done"}'),
                            NS(type="response.completed", response=NS(status="completed", output=[], usage=None)),
                        ])
                    return CompletionStream('{"summary":"done"}')
                bundle.client.responses.create = create
                bundle.client.chat.completions.create = create
                original = {"model": "fixture", "messages": pair(self.long), "timeout": 55}
                snapshot = CapturedCompletionRequest.capture(bundle, original)
                before = deepcopy(snapshot.payload)
                prefix = NS(snapshot=NS(transport=snapshot), prefix_end=2, instruction=lambda contract: contract)
                result = self.runtime.call_memcore_prefix_json(chat_prefix=prefix, contract="Summarize",
                    fallback={}, request_timeout_s=180)
                self.assertEqual(result, {"summary": "done"})
                self.assertEqual(seen[0]["timeout"], 180)
                wire = seen[0]["input"] if protocol == "responses" else seen[0]["messages"]
                ids = [m["call_id"] for m in wire if m.get("type") in {"function_call", "function_call_output"}] if protocol == "responses" else [wire[0]["tool_calls"][0]["id"], wire[1]["tool_call_id"]]
                self.assertEqual(len(ids), 2)
                self.assertEqual(ids[0], ids[1])
                self.assertEqual(len(ids[0]), 64)
                self.assertEqual(snapshot.payload, before)
                self.assertEqual(original["timeout"], 55)


if __name__ == "__main__":
    unittest.main()
