"""Real loopback HTTP/SSE through all four production adapters; no provider API."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import select
import socket
import threading
import time
import unittest
from unittest.mock import patch, Mock
import httpx
import requests
from urllib3.exceptions import ReadTimeoutError

from memcore import LLMRequest, TaskType
from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.failures import provider_failure_fact
from companion_v01.model_runtime.requests.attempt import ProviderAttempt
from companion_v01.model_runtime.retry import RequestBudget, request_budget_scope
from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
from services.llm_client import build_llm_client
from services.internal_stream_observation import InternalStreamObservation, internal_stream_scope
from tests.test_memcore_chat_prefix import runtime, prefix


PROTOCOLS = ("openai", "responses", "anthropic", "gemini")


def sse(value, event=""):
    data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return (("event: " + event + "\n") if event else "").encode() + ("data: " + data + "\n\n").encode()


def wire(protocol, text="", *, reason=None, thought=False, tool=False):
    if protocol == "openai":
        delta = {"reasoning_content" if thought else "content": text}
        if tool:
            delta = {"tool_calls": [{"index": 0, "id": "x", "type": "function", "function": {"name": "bad", "arguments": ""}}]}
        return sse({"id": "local", "object": "chat.completion.chunk", "created": 0, "model": "local",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]})
    if protocol == "responses":
        if tool:
            return sse({"type": "response.output_item.added", "output_index": 0, "item": {"type": "function_call", "id": "x", "call_id": "x", "name": "bad"}}, "response.output_item.added")
        if reason:
            event = "response.completed" if reason == "stop" else "response.incomplete"
            return sse({"type": event, "response": {"status": "completed" if reason == "stop" else "incomplete", "output": []}}, event)
        event = "response.reasoning_summary_text.delta" if thought else "response.output_text.delta"
        return sse({"type": event, "delta": text}, event)
    if protocol == "anthropic":
        if tool:
            return sse({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "x", "name": "bad", "input": {}}}, "content_block_start")
        if reason:
            return sse({"type": "message_delta", "delta": {"stop_reason": "end_turn" if reason == "stop" else "max_tokens"}}, "message_delta")
        return sse({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta" if thought else "text_delta", "thinking" if thought else "text": text}}, "content_block_delta")
    part = {"functionCall": {"name": "bad", "args": {}}} if tool else {"text": text, **({"thought": True} if thought else {})}
    return sse({"candidates": [{"content": {"role": "model", "parts": [part]}, **({"finishReason": "STOP" if reason == "stop" else "MAX_TOKENS"} if reason else {})}]})


def terminal(protocol):
    chunks = [wire(protocol, reason="stop")]
    if protocol == "openai":
        chunks += [sse("[DONE]")]
    elif protocol == "anthropic":
        chunks += [sse({"type": "message_stop"}, "message_stop")]
    return chunks


class Script:
    def __init__(self, chunks=(), *, status=200, body=None, header_delay=0):
        self.chunks = list(chunks)
        self.status, self.body, self.header_delay = status, body, header_delay
        self.received, self.disconnected, self.finished = threading.Event(), threading.Event(), threading.Event()
        self.payload = None


class LoopbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scripts = queue.Queue()
        scripts = cls.scripts
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args):
                pass
            def do_POST(self):
                script = scripts.get(timeout=3)
                script.payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
                script.received.set()
                try:
                    time.sleep(script.header_delay)
                    self.send_response(script.status)
                    self.send_header("content-type", "text/event-stream" if script.body is None else "application/json")
                    self.send_header("connection", "close")
                    self.end_headers()
                    if script.body is not None:
                        self.wfile.write(json.dumps(script.body).encode())
                    for delay, data in script.chunks:
                        time.sleep(delay)
                        self.wfile.write(data)
                        self.wfile.flush()
                        if select.select([self.connection], [], [], 0)[0]:
                            if self.connection.recv(1, socket.MSG_PEEK) == b"":
                                script.disconnected.set()
                                break
                except (BrokenPipeError, ConnectionError, OSError):
                    script.disconnected.set()
                finally:
                    script.finished.set()
                    self.close_connection = True
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    @contextmanager
    def client_runtime(self, protocol):
        client = build_llm_client(api_key="local-test", base_url=self.url, protocol=protocol, max_retries=0)
        llm = runtime(protocol)
        del llm.__dict__["_create_completion"]
        llm.chat = ModelBundle(client, "local")
        llm.memcore_summary = llm.chat
        try:
            yield llm
        finally:
            close = getattr(client, "close", None)
            if close:
                close()

    def invoke(self, llm, *, mode="prefix", timeout=.15, cancelled=None, retries=0):
        adapter = build_akane_llm_client(llm, cancellation_requested=cancelled)
        captured = CapturedCompletionRequest.capture(llm.chat, {
            "model": "local", "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "source"}],
            "prompt_cache_key": "frozen-cache", "extra_body": {},
        })
        request = LLMRequest(TaskType.SUMMARY, "JSON summary", "source", fallback={}, max_retries=retries, timeout_s=timeout,
                             chat_prefix=prefix(captured, start=1, end=2) if mode == "prefix" else None)
        return adapter.call(request)

    def test_two_routes_four_protocols_incremental_total_longer_than_read(self):
        for protocol in PROTOCOLS:
            for mode in ("prefix", "independent"):
                with self.subTest(protocol=protocol, mode=mode), self.client_runtime(protocol) as llm:
                    self.warmup(llm, protocol)
                    script = Script([(0, wire(protocol, '{"summary":')), (.08, wire(protocol, '"complete"')), (.08, wire(protocol, '}'))] + [(0, x) for x in terminal(protocol)])
                    self.scripts.put(script)
                    result = self.invoke(llm, mode=mode)
                    self.assertTrue(result.ok, result)
                    self.assertEqual(result.data, {"summary": "complete"})
                    self.assertEqual(result.attempts, 1)
                    self.assertEqual(llm._metrics.get("memcore_body_events"), 3)
                    self.assertLess(llm._metrics.get("memcore_first_body_elapsed_ms", 1000), 150)
                    self.assertTrue(script.finished.wait(1))
                    self.assertTrue(script.payload.get("stream", protocol == "gemini"))
                    self.assertNotIn("chat_json_calls", llm._metrics)
                    self.assertNotIn("reported_input_tokens", llm._metrics)

    def test_reasoning_late_body_and_heartbeat_do_not_become_json(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                script = Script([(.06, wire(protocol, "not JSON", thought=True)), (.06, b": ping\n\n"), (.06, wire(protocol, "still thinking", thought=True)), (.06, wire(protocol, '{"summary":"late"}'))] + [(0, x) for x in terminal(protocol)])
                self.scripts.put(script)
                result = self.invoke(llm)
                self.assertTrue(result.ok, result)
                self.assertEqual(result.data["summary"], "late")
                self.assertGreater(llm._metrics.get("memcore_reasoning_events", 0), 0)
                self.assertGreater(llm._metrics.get("memcore_first_body_elapsed_ms", 0), 150)
                self.assertLess(llm._metrics.get("memcore_first_protocol_elapsed_ms", 1000), 150)

    def test_protocol_idle_is_not_total_or_first_body_timeout(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                self.warmup(llm, protocol)
                self.scripts.put(Script([(0, wire(protocol, "thinking", thought=True)), (.3, wire(protocol, '{"summary":"late"}'))]))
                with request_budget_scope(RequestBudget.maintenance(1)) as budget:
                    # Direct runtime keeps this scope; adapter intentionally creates its own.
                    with self.assertRaises(Exception) as raised:
                        llm.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, request_timeout_s=.1)
                self.assertEqual(budget.actual_requests, 1)
                fact = provider_failure_fact(raised.exception)
                self.assertEqual(fact.kind, "timeout", fact)
                self.assertEqual(fact.timeout_phase, "protocol_idle", fact)
                self.assertIsNone(fact.first_output_elapsed_s)

    def test_heartbeat_cannot_extend_total_budget_and_no_second_send(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                self.warmup(llm, protocol)
                script = Script([(.025, b": ping\n\n") for _ in range(24)])
                self.scripts.put(script)
                with request_budget_scope(RequestBudget.maintenance(2, window_s=.16)) as budget:
                    with self.assertRaises(Exception) as raised:
                        llm.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, request_timeout_s=.1)
                fact = provider_failure_fact(raised.exception)
                self.assertEqual(fact.kind, "budget_exhausted", fact)
                self.assertEqual(fact.timeout_phase, "total")
                self.assertEqual(budget.actual_requests, 1)
                self.assertEqual(llm._metrics.get("memcore_body_events", 0), 0)
                self.assertTrue(script.disconnected.wait(1), "provider socket was not closed")

    def test_partial_disconnect_invalid_length_tool_start_and_missing_terminal(self):
        for protocol in PROTOCOLS:
            scripts = {
                "partial": [(0, wire(protocol, '{"summary":'))],
                "invalid": [(0, wire(protocol, 'not json'))] + [(0, x) for x in terminal(protocol)],
                "length": [(0, wire(protocol, '{"summary":"complete"}')), (0, wire(protocol, reason="length"))],
                "tool": [(0, wire(protocol, tool=True)), (.3, wire(protocol, '{"summary":"wrong"}'))],
                "unterminated": [(0, wire(protocol, '{"summary":"looks complete"}'))],
            }
            for name, chunks in scripts.items():
                with self.subTest(protocol=protocol, fault=name), self.client_runtime(protocol) as llm:
                    script = Script(chunks)
                    self.scripts.put(script)
                    result = self.invoke(llm)
                    self.assertFalse(result.ok, result)
                    self.assertEqual(result.attempts, 1)
                    self.assertFalse(result.data)
                    if name == "tool":
                        self.assertEqual(result.failure_code, "unexpected_tool_call")

    def test_single_explicit_stream_4xx_compatibility_counts_both_sends(self):
        body = {"id": "local", "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"summary":"compat"}'}, "finish_reason": "stop"}]}
        # OpenAI real endpoint proves request stream controls and shared count.
        with self.client_runtime("openai") as llm:
            first = Script(status=400, body={"error": {"message": "Streaming is not supported"}})
            second = Script(body=body)
            self.scripts.put(first)
            self.scripts.put(second)
            with request_budget_scope(RequestBudget.maintenance(2)) as budget:
                result = llm.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, request_timeout_s=.2)
            self.assertEqual(result, {"summary": "compat"})
            self.assertEqual(budget.actual_requests, 2)
            self.assertEqual(budget.compatibility_adjustments, 1)
            self.assertTrue(first.payload["stream"])
            self.assertNotIn("stream", second.payload)

    def test_no_compatibility_on_timeout_5xx_or_ambiguous_4xx(self):
        for status, message in ((503, "Streaming is not supported"), (400, "invalid parameter"), (401, "Streaming is not supported")):
            with self.subTest(status=status), self.client_runtime("openai") as llm:
                self.scripts.put(Script(status=status, body={"error": {"message": message}}))
                result = self.invoke(llm)
                self.assertFalse(result.ok)
                self.assertEqual(result.attempts, 1)

    def test_each_protocol_stream_unsupported_exactly_one_same_route_compatibility(self):
        replies = {
            "openai": {"id": "local", "choices": [{"index": 0, "message": {"content": '{"summary":"compat"}'}, "finish_reason": "stop"}]},
            "responses": {"id": "local", "status": "completed", "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": '{"summary":"compat"}', "annotations": []}]}]},
            "anthropic": {"id": "local", "model": "local", "content": [{"type": "text", "text": '{"summary":"compat"}'}], "stop_reason": "end_turn"},
            "gemini": {"candidates": [{"content": {"parts": [{"text": '{"summary":"compat"}'}]}, "finishReason": "STOP"}]},
        }
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                first = Script(status=400, body={"error": {"message": "Streaming is not supported"}})
                second = Script(body=replies[protocol])
                self.scripts.put(first)
                self.scripts.put(second)
                result = self.invoke(llm, retries=1, timeout=2)
                self.assertTrue(result.ok, result)
                self.assertEqual(result.attempts, 2)
                self.assertEqual(result.data["summary"], "compat")
                for key in ("model", "messages", "input", "contents", "prompt_cache_key", "system", "systemInstruction"):
                    self.assertEqual(first.payload.get(key), second.payload.get(key))

    def test_truncated_attempt_never_concatenates_with_next_attempt(self):
        for protocol in PROTOCOLS:
            for complete in (False, True):
                with self.subTest(protocol=protocol, complete=complete), self.client_runtime(protocol) as llm:
                    self.scripts.put(Script([(0, wire(protocol, '{"summary":"partial'))]))
                    content = '{"summary":"fresh"}' if complete else ' suffix"}'
                    self.scripts.put(Script([(0, wire(protocol, content))] + [(0, x) for x in terminal(protocol)]))
                    with patch("companion_v01.memcore_integration.adapters._wait_before_retry"):
                        result = self.invoke(llm, retries=1, timeout=2)
                    self.assertEqual(result.attempts, 2)
                    self.assertEqual(result.ok, complete, result)
                    if complete:
                        self.assertEqual(result.data, {"summary": "fresh"})
                    else:
                        self.assertEqual(result.data, {})

    def test_maintenance_cost_is_counted_without_chat_observation_or_usage(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                llm._record_cache_metrics = Mock()
                llm._notify_input_usage = Mock()
                chunks = [wire(protocol, '{"summary":"accounted"}')]
                ends = terminal(protocol)
                if protocol == "openai":
                    chunks += [ends[0], sse({"id": "u", "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}), ends[1]]
                elif protocol == "responses":
                    chunks += [sse({"type": "response.completed", "response": {"status": "completed", "output": [], "usage": {"input_tokens": 11, "output_tokens": 7}}}, "response.completed")]
                elif protocol == "anthropic":
                    chunks.insert(0, sse({"type": "message_start", "message": {"model": "local", "usage": {"input_tokens": 11}}}, "message_start"))
                    chunks += [sse({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}}, "message_delta"), ends[1]]
                else:
                    chunks += [sse({"usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7}}), *ends]
                self.scripts.put(Script([(0, chunk) for chunk in chunks]))
                result = self.invoke(llm, timeout=2)
                self.assertTrue(result.ok, result)
                self.assertEqual(llm._metrics.get("memcore_reported_input_tokens"), 11)
                self.assertEqual(llm._metrics.get("memcore_reported_output_tokens"), 7)
                self.assertNotIn("reported_input_tokens", llm._metrics)
                llm._record_cache_metrics.assert_not_called()
                llm._notify_input_usage.assert_not_called()
                llm._record_responses_request_audit_if_enabled.assert_not_called()

    def test_maintenance_ignores_soft_chat_limit_but_respects_physical_window(self):
        with self.client_runtime("openai") as llm:
            llm.settings = replace(llm.settings, llm_auto_compact_token_limit=1)
            self.scripts.put(Script([(0, wire("openai", '{"summary":"maintained"}'))] + [(0, x) for x in terminal("openai")]))
            result = self.invoke(llm, mode="independent", timeout=2)
            self.assertTrue(result.ok, result)
            llm.settings = replace(llm.settings, llm_context_window=1)
            # No script queued: physical overflow must be rejected before HTTP.
            result = self.invoke(llm, mode="independent", timeout=2)
            self.assertFalse(result.ok)
            self.assertEqual(result.failure_code, "context_window_exceeded")

    def test_lower_compatibility_send_does_not_inherit_previous_headers_or_terminal(self):
        observer = InternalStreamObservation("responses")
        with internal_stream_scope(observer):
            first = ProviderAttempt(None)
            first.start("request")
            observer.event("headers")
            observer.event("terminal")
            observer.event("closed")
            second = ProviderAttempt(None)
            second.start("compatibility")
            exc = httpx.ReadTimeout("")
            second.failure(exc)
        self.assertEqual(provider_failure_fact(exc).timeout_phase, "first_response")
        self.assertFalse(observer.terminal)
        self.assertFalse(observer.closed)
        self.assertIsNone(observer.first_protocol_at)
        self.assertGreater(observer.protocol_events, 0)  # Logical aggregate only.

    def test_typed_native_read_timeout_is_not_an_arbitrary_connection_error(self):
        nested = requests.ConnectionError(ReadTimeoutError(None, "/", "private"))
        self.assertEqual(provider_failure_fact(nested).kind, "timeout")
        ordinary = requests.ConnectionError("Read timed out 503 private")
        self.assertEqual(provider_failure_fact(ordinary).kind, "connection")
        with internal_stream_scope(InternalStreamObservation("anthropic")):
            attempt = ProviderAttempt(None)
            attempt.start("request")
            exc = httpx.ConnectTimeout("private")
            attempt.failure(exc)
        self.assertEqual(provider_failure_fact(exc).timeout_phase, "connect")

    def test_anthropic_orphan_tool_argument_fragment_rejects_both_maintenance_routes(self):
        fragment = sse({"type": "content_block_delta", "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": '{"x":'}}, "content_block_delta")
        for mode in ("prefix", "independent"):
            with self.subTest(mode=mode), self.client_runtime("anthropic") as llm:
                script = Script([(0, fragment), (.15, wire("anthropic", '{"summary":"must not publish"}'))]
                                + [(0, event) for event in terminal("anthropic")])
                self.scripts.put(script)
                result = self.invoke(llm, mode=mode, timeout=2)
                self.assertFalse(result.ok, result)
                self.assertEqual(result.failure_code, "unexpected_tool_call")
                self.assertEqual(result.attempts, 1)
                self.assertEqual(result.data, {})
                self.assertEqual(llm._metrics.get("memcore_body_events", 0), 0)
                self.assertTrue(script.disconnected.wait(1))

    def test_anthropic_orphan_argument_fragment_keeps_ordinary_chat_raw_event(self):
        fragment = sse({"type": "content_block_delta", "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": '{"x":'}}, "content_block_delta")
        with self.client_runtime("anthropic") as llm:
            script = Script([(0, fragment), (0, wire("anthropic", "ordinary chat body"))]
                            + [(0, event) for event in terminal("anthropic")])
            self.scripts.put(script)
            stream = llm.chat.client.chat.completions.create(
                model="local", messages=[{"role": "user", "content": "ordinary chat"}], stream=True, timeout=2)
            try:
                chunks = list(stream)
            finally:
                stream.close()
            raw = [chunk for chunk in chunks if isinstance(chunk, dict)]
            self.assertEqual(raw[0]["delta"]["type"], "input_json_delta")
            self.assertEqual(raw[0]["delta"]["partial_json"], '{"x":')
            self.assertTrue(any(getattr(getattr(chunk.choices[0], "delta", None), "content", None) == "ordinary chat body"
                                for chunk in chunks if hasattr(chunk, "choices")))
            self.assertTrue(script.finished.wait(1))

    def test_explicit_valid_terminal_and_standard_json_are_required(self):
        cases = [
            ("responses", [(0, wire("responses", '{"summary":"complete"}')), (0, sse({"type": "response.completed"}, "response.completed"))]),
            ("anthropic", [(0, wire("anthropic", '{"summary":"complete"}')), (0, wire("anthropic", reason="stop")), (0, b"event: message_stop\n\n")]),
            ("openai", [(0, wire("openai", '{"summary":NaN}'))] + [(0, x) for x in terminal("openai")]),
            ("openai", [(0, wire("openai", '{"summary":"complete"}')), (0, wire("openai", reason="stop"))]),
        ]
        for protocol, chunks in cases:
            with self.subTest(protocol=protocol, chunks=chunks), self.client_runtime(protocol) as llm:
                self.scripts.put(Script(chunks))
                result = self.invoke(llm, timeout=2)
                self.assertFalse(result.ok, result)
                self.assertEqual(result.attempts, 1)

    def test_first_protocol_response_read_timeout_not_first_body(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                self.warmup(llm, protocol)
                self.scripts.put(Script(header_delay=.25))
                with request_budget_scope(RequestBudget.maintenance(1)):
                    with self.assertRaises(Exception) as raised:
                        llm.call_memcore_json(system_prompt="s", user_prompt="u", fallback={}, request_timeout_s=.1)
                fact = provider_failure_fact(raised.exception)
                self.assertEqual(fact.kind, "timeout", fact)
                self.assertEqual(fact.timeout_phase, "first_response", fact)
                self.assertIsNone(fact.first_output_elapsed_s)

    def test_cancelled_adapter_closes_all_four_native_transports(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol), self.client_runtime(protocol) as llm:
                self.warmup(llm, protocol)
                script = Script([(.025, b": ping\n\n") for _ in range(30)])
                self.scripts.put(script)
                cancelled = threading.Event()
                def cancel_after_receipt():
                    if script.received.wait(2):
                        time.sleep(.18)
                        cancelled.set()
                timer = threading.Thread(target=cancel_after_receipt, daemon=True)
                timer.start()
                try:
                    start = time.monotonic()
                    result = self.invoke(llm, timeout=.12, cancelled=cancelled.is_set, retries=1)
                    self.assertFalse(result.ok)
                    self.assertEqual(result.failure_code, "cancelled")
                    self.assertEqual(result.attempts, 1)
                    self.assertLess(time.monotonic() - start, .5)
                    self.assertTrue(script.disconnected.wait(1))
                finally:
                    timer.join(timeout=2)

    def warmup(self, llm, protocol):
        # SDK Responses schema construction is lazy and may take longer than
        # these deliberately tiny transport budgets. Warm it outside the test
        # budget; otherwise cancellation can precede HTTP, leaving no socket.
        self.scripts.put(Script([(0, wire(protocol, '{"summary":"warm"}'))] + [(0, x) for x in terminal(protocol)]))
        result = self.invoke(llm, timeout=2)
        self.assertTrue(result.ok, result)
        llm._metrics.clear()


if __name__ == "__main__":
    unittest.main()
