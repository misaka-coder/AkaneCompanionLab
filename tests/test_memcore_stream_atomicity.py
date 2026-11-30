"""Local SDK SSE -> host adapters -> real temporary SQLite publication checks."""
from __future__ import annotations

from copy import deepcopy
import json
import unittest
import zlib
from unittest.mock import patch

import httpx
from openai import OpenAI

from companion_v01.model_runtime.runtime import LLMRuntime
from services.internal_stream_observation import observe_httpx_response
from tests import test_memcore_chat_prefix as fixtures


def _event(content="", *, finish=None, tool=False):
    delta = {"content": content} if content else {}
    if tool:
        delta["tool_calls"] = [{"index": 0, "id": "unexpected", "type": "function",
                                "function": {"name": "lookup", "arguments": "{}"}}]
    value = {"id": "fixture-stream", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return ("data: " + json.dumps(value) + "\n\n").encode()


class _SSEBody(httpx.SyncByteStream):
    def __init__(self, events, observe, *, error=None, done=True, compressed=False):
        self.events, self.observe, self.error = events, observe, error
        self.done, self.compressed = done, compressed
        self.closed = False
        self.observations = []

    def __iter__(self):
        if not self.compressed:
            yield from self._events()
            return
        encoder = zlib.compressobj(wbits=31)
        for event in self._events():
            yield encoder.compress(event) + encoder.flush(zlib.Z_SYNC_FLUSH)
        yield encoder.flush()

    def _events(self):
        for event in self.events:
            self.observations.append(deepcopy(self.observe()))
            yield event
        if self.error is not None:
            raise self.error
        if self.done:
            yield b"data: [DONE]\n\n"

    def close(self):
        self.closed = True


class MemcoreStreamAtomicityTests(unittest.TestCase):
    scope = fixtures.PrefixManagerTests.scope
    tools = fixtures.PrefixManagerTests.tools
    context = fixtures.PrefixManagerTests.context

    def setUp(self):
        fixtures.PrefixManagerTests.setUp(self)
        self.main_requests, self.requests, self.streams = [], [], []
        self.main_input_tokens = None
        self.response_events, self.response_error, self.response_done = [], None, True
        self.response_compressed = False
        self.llm.memcore_summary = None
        # SDK conversion, internal SSE framing, JSON validation and the SQLite
        # publication boundary run unchanged; only HTTP transport is replaced.
        del self.llm._create_completion
        self.assertIs(self.llm._create_completion.__func__, LLMRuntime._create_completion)
        client = OpenAI(api_key="offline-fixture", base_url="https://example.test/v1", max_retries=0,
                        http_client=httpx.Client(transport=httpx.MockTransport(self.respond),
                                                 event_hooks={"response": [observe_httpx_response]}))
        client._akane_protocol = "openai"
        client._akane_bundle_role = "chat"
        self.addCleanup(client.close)
        self.llm.chat.client = client

    def state(self):
        store, namespace = self.system.store, self.system.namespace
        return {
            "projection": self.manager.build_context_projection(provider_profile="openai_chat", **self.scope),
            "segments": store.get_working_segments(namespace=namespace, provider_profile="openai_chat"),
            "summaries": store.get_visible_episodic_summaries(namespace=namespace, limit=20),
        }

    def respond(self, request):
        payload = json.loads(request.content)
        if not payload.get("stream"):
            self.main_requests.append(payload)
            value = {"id": "fixture-main", "object": "chat.completion", "created": 1, "model": "test-model",
                     "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"speech":"OK"}'},
                                  "finish_reason": "stop"}]}
            if self.main_input_tokens is not None:
                value["usage"] = {"prompt_tokens": self.main_input_tokens, "completion_tokens": 8,
                                  "total_tokens": self.main_input_tokens + 8}
            return httpx.Response(200, json=value)
        self.requests.append(payload)
        body = _SSEBody(list(self.response_events), self.state, error=self.response_error,
                        done=self.response_done, compressed=self.response_compressed)
        self.streams.append(body)
        headers = {"content-type": "text/event-stream"}
        if self.response_compressed:
            headers["content-encoding"] = "gzip"
        return httpx.Response(200, headers=headers, stream=body)

    def output(self, value, *, finish="stop", error=None, tool=False):
        text = value if isinstance(value, str) else json.dumps(value)
        split = max(1, len(text) // 2)
        self.response_events = [_event(text[:split]), _event(text[split:])]
        if not error:
            self.response_events.append(_event(finish=finish, tool=tool))
        self.response_error = error

    def compact(self):
        with patch("companion_v01.memcore_integration.adapters._wait_before_retry"):
            result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertTrue(result["ok"], result)
        return result["stats"]

    def send_main(self, source, *, input_tokens=None):
        self.main_input_tokens = input_tokens
        context, payloads = self.context(source)
        with patch.object(self.manager, "compact_due_background") as schedule:
            fixtures.send_main(self, context, payloads)
        self.assertEqual(schedule.call_count, int(input_tokens is not None))

    def prepare_history(self, mode, *, measured=True):
        self.system.config.compaction_request_mode = mode
        source = fixtures.seed_closed_history(self)
        self.send_main(source, input_tokens=180_000 if measured else None)
        return deepcopy(self.state())

    def prepare_carded_history(self):
        self.system.config.compaction_request_mode = "chat_prefix"
        self.tools(body="verified original evidence " * 800)
        self.send_main("input")
        fixtures.complete_dialogue(self, source_id="tool-final", text="Tool result verified.", timestamp=103)
        start = fixtures.open_dialogue(self, source_id="card-tail", text="Continue safely", timestamp=104)
        source = fixtures.seed_closed_history(self, current_source_id=start)
        self.send_main(source, input_tokens=200_000)
        before = self.state()
        self.output({"tool_card_handoff": "Verified the tool result; continue safely."})
        first = self.compact()
        self.assertEqual(first["compaction_stage"], "tool_cards", first)
        self.assertEqual(first["status"], "compacted", first)
        self.assertEqual(first["summary_request_mode"], "chat_prefix", first)
        self.assertGreater(self.state()["projection"]["projection_generation"], before["projection"]["projection_generation"])
        self.assert_stream_atomicity(before)
        self.assertEqual(self.compact()["reason"], "awaiting_current_projection_usage")
        self.assertEqual(len(self.requests), 1)
        self.requests.clear()
        self.streams.clear()
        self.send_main(source, input_tokens=180_000)
        self.assertIn("compact_reloadable", str(self.main_requests[-1]["messages"]))
        return deepcopy(self.state())

    def assert_stream_atomicity(self, before):
        self.assertTrue(self.requests)
        self.assertTrue(all(request.get("stream") is True for request in self.requests))
        self.assertTrue(self.streams)
        for stream in self.streams:
            self.assertTrue(stream.closed, "provider response leaked")
            self.assertTrue(stream.observations)
            self.assertTrue(all(state == before for state in stream.observations),
                            "partial summary was published before stream completion")

    def assert_summary_success(self, before, mode):
        self.output({"diary_summary": "All source evidence verified.", "importance": 0.5,
                     "key_events": ["Verified evidence"], "core_facts": [], "memory_title": "Verification"})
        stats = self.compact()
        self.assertEqual(stats["status"], "compacted", stats)
        self.assertEqual(stats["compaction_stage"], "history", stats)
        self.assertEqual(stats["summary_request_mode"], mode, stats)
        after = self.state()
        self.assertGreater(after["projection"]["compaction_generation"], before["projection"]["compaction_generation"])
        self.assertIn("All source evidence verified", str(after["summaries"]))
        self.assert_stream_atomicity(before)
        self.assertEqual(len(self.requests), 1)

    def assert_summary_failure(self, before, *, code, attempts=None):
        stats = self.compact()
        self.assertEqual(stats["reason"], "summary_retry_pending", stats)
        self.assertEqual(self.state(), before)
        recovery = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(recovery["last_reason"], code, recovery)
        self.assertFalse(recovery["committed"], recovery)
        self.assertTrue(recovery["history_preserved"], recovery)
        self.assertEqual(recovery["actual_attempts"], len(self.requests))
        if attempts is not None:
            self.assertEqual(len(self.requests), attempts)
        self.assert_stream_atomicity(before)

    def test_without_usage_no_history_stream_or_publication(self):
        before = self.prepare_history("chat_prefix", measured=False)
        self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.requests, [])

    def test_independent_summary_stream_commits_after_completion(self):
        self.assert_summary_success(self.prepare_history("independent"), "independent")

    def test_independent_summary_interruption_preserves_projection(self):
        before = self.prepare_history("independent")
        self.output('{"diary_summary":"partial evidence', error=httpx.ReadTimeout("offline interrupted stream"))
        self.assert_summary_failure(before, code="timeout", attempts=3)

    def test_gzip_independent_summary_commits_after_completion(self):
        self.response_compressed = True
        self.assert_summary_success(self.prepare_history("independent"), "independent")

    def test_gzip_missing_terminal_preserves_projection(self):
        before = self.prepare_history("independent")
        self.response_compressed = True
        self.response_done = False
        self.output({"diary_summary": "A complete object without protocol completion."})
        self.assert_summary_failure(before, code="response_truncated", attempts=3)

    def test_gzip_interrupted_summary_preserves_projection(self):
        self.response_compressed = True
        self.test_independent_summary_interruption_preserves_projection()

    def test_independent_summary_does_not_repair_partial_object(self):
        before = self.prepare_history("independent")
        self.output('{"diary_summary":"plausible complete field","unfinished":')
        self.assert_summary_failure(before, code="invalid_json", attempts=3)

    def test_chat_prefix_with_cards_commits_only_after_complete_stream(self):
        before = self.prepare_carded_history()
        self.assert_summary_success(before, "chat_prefix")
        self.assertIn("compact_reloadable", str(self.requests[-1]["messages"]))
        self.assertEqual(self.requests[-1]["tool_choice"], "none")

    def test_gzip_chat_prefix_history_commits_after_completion(self):
        self.response_compressed = True
        self.assert_summary_success(self.prepare_history("chat_prefix"), "chat_prefix")

    def test_chat_prefix_truncation_preserves_projection(self):
        before = self.prepare_history("chat_prefix")
        self.output({"diary_summary": "Should never be published."}, finish="length")
        self.assert_summary_failure(before, code="response_truncated", attempts=3)

    def test_unexpected_tool_call_preserves_published_cards(self):
        before = self.prepare_carded_history()
        self.output({"diary_summary": "Must not publish"}, tool=True)
        self.assert_summary_failure(before, code="unexpected_tool_call")


if __name__ == "__main__":
    unittest.main()
