"""C: actual SDK loopback payloads, common-loop tool boundary and cancellable waits.

Only loopback TCP, httpx.MockTransport and temporary SQLite; no production service or delivery.
"""
from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
import json
from pathlib import Path
import socket
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import httpx
import openai
from memcore import LLMRequest, TaskType

from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.generation.retry import (wait_for_retry, GenerationRetryMixin,
    GenerationRetryFinished, generation_scope)
from companion_v01.jobs.observations import observation_scope
from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.retry import RequestBudget, current_request_budget, request_budget_scope
from tests.test_model_failure_facts import GENERATION_ARGS, generation_engine
from tests.test_model_retry_budget import Clock, response_payload, runtime, summary_stream_response
from tests.test_stream_final_nonstream_fallback import exhaust_generator_return as drain


class Loopback:
    """A real socket/SDK boundary; explicitly scripted status, payload and cutoff."""
    def __init__(self, outcomes):
        self.outcomes, self.sent, self.failures = list(outcomes), [], []
        owner = self
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args):
                pass
            def do_POST(self):
                try:
                    payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    owner.sent.append(payload)
                    outcome = owner.outcomes.pop(0)
                    if callable(outcome):
                        outcome = outcome(payload)
                    response, cut = outcome if isinstance(outcome, tuple) else (outcome, False)
                    self.send_response(response.status_code)
                    for key, value in response.headers.items():
                        if key.lower() not in {"content-length", "connection"}:
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(response.content) + (100 if cut else 0)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(response.content)
                    self.wfile.flush()
                    self.close_connection = True
                    if cut:
                        self.connection.shutdown(socket.SHUT_RDWR)
                except Exception as exc:
                    owner.failures.append(type(exc).__name__)
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def client(self):
        client = openai.OpenAI(api_key="loopback-fixture", max_retries=0,
            base_url=f"http://127.0.0.1:{self.server.server_port}/v1",
            http_client=httpx.Client(trust_env=False))
        client._akane_protocol = "openai"
        client._akane_bundle_role = "chat"
        return client

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


def error(status=503, *, message="temporary", code=None, retry_after=None):
    return httpx.Response(status, json={"error": {"message": message, **({"code": code} if code else {})}},
                          headers={"retry-after": str(retry_after)} if retry_after is not None else {})


class GenerationRetryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sent, self.waits = [], []
        self.wait = patch("companion_v01.agent.generation.retry.wait_for_retry", side_effect=self.advance)
        self.wait.start()
        self.addCleanup(self.wait.stop)
        maintenance_wait = patch("companion_v01.memcore_integration.adapters.wait_for_retry", side_effect=self.advance)
        maintenance_wait.start()
        self.addCleanup(maintenance_wait.stop)
        self.jitter = patch("companion_v01.agent.generation.retry.random.random", return_value=.5)
        self.jitter.start()
        self.addCleanup(self.jitter.stop)

    def advance(self, seconds, **kwargs):
        self.waits.append(seconds)
        self.clock.advance(seconds)

    def make(self, outcomes):
        def handler(request):
            self.sent.append(json.loads(request.content))
            response = outcomes.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        return runtime(self, handler)

    def tcp(self, outcomes, llm=None):
        server = Loopback(outcomes)
        self.addCleanup(server.close)
        client = server.client()
        self.addCleanup(client.close)
        if llm is None:
            llm = runtime(self, lambda _: self.fail("unexpected mock send"))
        llm.chat.client = client
        return llm, server

    def test_tcp_sdk_sync_and_stream_keep_payloads_and_actual_send_counts(self):
        for mode in ("sync", "stream"):
            with self.subTest(mode=mode):
                body = '{"speech":"TCP recovered.","tool_call":null}'
                llm, server = self.tcp([error(503), summary_stream_response(body) if mode == "stream"
                                       else httpx.Response(200, json=response_payload(body))])
                events, frame, budget = self.run_generation(llm, mode=mode)
                self.assertEqual(frame["speech"], "TCP recovered.")
                self.assertEqual(budget.actual_requests, 2)
                self.assertEqual(len(server.sent), 2)
                self.assertEqual(server.sent[0], server.sent[1])
                self.assertEqual(bool(server.sent[0].get("stream")), mode == "stream")
                self.assertFalse(server.failures)

    def test_tcp_public_partial_cutoff_never_uses_scripted_second_answer(self):
        body = '{"speech":"Already presented.","tool_call":null}'
        chunk = {"id": "partial", "created": 0, "model": "test-model", "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"content": '{"speech":"Already presented.","tool_call":'}, "finish_reason": None}]}
        partial = httpx.Response(200, headers={"content-type": "text/event-stream"},
                                 content=("data: " + json.dumps(chunk) + "\n\n").encode())
        llm, server = self.tcp([(partial, True), summary_stream_response(body)])
        events, frame, budget = self.run_generation(llm, mode="stream")
        self.assertEqual(budget.actual_requests, 1)
        self.assertEqual(len(server.sent), 1)
        self.assertEqual(len([e for e in events if e["type"] == "speech_segment"]), 1)
        self.assertEqual(frame["_model_recovery"]["partial"], {"presented": True, "resumable": False})
        self.assertFalse(frame["_model_recovery"]["eligible_for_defer"])

    def test_tcp_partial_protocols_replay_through_actual_desktop_controllers(self):
        scenarios = [
            ("legacy_sentence_tail", '{"speech":"已完成第一句。未闭的尾巴',
             ["已完成第一句。", "未闭的尾巴"], ["已完成第一句。", "未闭的尾巴"], False),
            ("legacy_chunk_only", '{"speech":"仅有未闭的尾巴',
             ["仅有未闭的尾巴"], ["仅有未闭的尾巴"], False),
            ("native_voice", '{"utterances":[{"text":"显示一次。","say":"Speak once.","style":""}',
             ["显示一次。"], ["Speak once."], True),
            ("native_text_only", '{"utterances":[{"text":"仅显示一次。","say":null,"style":""}',
             ["仅显示一次。"], [], True),
        ]
        captures = []
        for name, body, visible, audio, units in scenarios:
            with self.subTest(name=name):
                chunk = {"id": "partial", "created": 1, "model": "test-model", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"content": body}, "finish_reason": None}]}
                partial = httpx.Response(200, headers={"content-type": "text/event-stream"},
                    content=("data: " + json.dumps(chunk) + "\n\n").encode())
                llm, server = self.tcp([(partial, True), error()])
                events, frame, budget = self.run_generation(llm, mode="stream")
                self.assertEqual((budget.actual_requests, len(server.sent)), (1, 1))
                self.assertFalse(server.failures)
                self.assertEqual(frame["speech"], "".join(visible))
                self.assertEqual(frame["_model_recovery"]["partial"], {"presented": True, "resumable": False})
                self.assertFalse(frame["_model_recovery"]["eligible_for_defer"])
                self.assertFalse(any(e.get("type") == "speech_reset" for e in events))
                captures.append({"name": name, "events": events + [
                    {"type": "assistant_stage_decision"}, {"type": "final_ui", "payload": frame}]})
        root = Path(__file__).resolve().parents[1]
        replay = subprocess.run(["node", str(root / "tests/generation_partial_controller.mjs")],
            cwd=root / "desktop_pet_next", input=json.dumps(captures), text=True, encoding="utf-8",
            capture_output=True, timeout=45)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        rendered = json.loads(replay.stdout.strip().splitlines()[-1])
        self.assertEqual(len(rendered), len(scenarios))
        for row, (name, _, visible, audio, units) in zip(rendered, scenarios):
            with self.subTest(name=name):
                self.assertTrue(row["rendered"])
                self.assertEqual(row["visible"], visible)
                self.assertEqual(row["audio"], audio)
                self.assertEqual(row["legacyTexts"], [] if units else visible)
                self.assertEqual(row["unitTexts"], visible if units else [])
                self.assertEqual(row["legacyAudio"], [] if units else audio)
                self.assertEqual(row["unitAudio"], audio if units else [])

    def test_tcp_maintenance_stream_retries_in_independent_budget(self):
        llm, server = self.tcp([error(503), summary_stream_response('{"summary":"complete"}')])
        outer = RequestBudget.generation(max_requests=1)
        with request_budget_scope(outer):
            result = build_akane_llm_client(llm).call(LLMRequest(task_type=TaskType.SUMMARY,
                system_prompt="summary", user_prompt="source", max_retries=1, fallback={}))
        self.assertTrue(result.ok, result)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(outer.actual_requests, 0)
        self.assertEqual(server.sent[0], server.sent[1])
        self.assertTrue(all(payload["stream"] for payload in server.sent))

    def test_slow_retry_wake_preserves_real_failure_and_does_not_attempt_send(self):
        llm = self.make([error(503), httpx.Response(200, json=response_payload())])
        with patch("companion_v01.agent.generation.retry.wait_for_retry", side_effect=lambda *_a, **_k: self.clock.advance(130)):
            _, frame, budget = self.run_generation(llm)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(budget.actual_requests, 1)
        self.assertEqual(frame["_model_recovery"]["failure"]["status_code"], 503)
        self.assertTrue(frame["_model_recovery"]["eligible_for_defer"])

    def test_common_working_agent_tcp_retry_does_not_repeat_tool_or_delivery(self):
        from tests.test_agent_session_runtime import AgentSessionRuntimeTests, native
        from tests.test_subagent_engine import http_completion
        from companion_v01.tools.contracts import ToolExecutionResult
        case = AgentSessionRuntimeTests("test_common_sync_entry_accepts_plain_text_and_native_tools_without_json_repair")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.wire_model([])
        _, server = self.tcp([
            lambda payload: http_completion(payload, native("web_search", {"query": "once"}, "owned-tool-once")),
            error(503),
            lambda payload: http_completion(payload, {"role": "assistant", "content": "Tool result verified."}),
        ], case.engine.llm)
        from companion_v01.agent.subagents.model_route import model_route_fingerprint
        target = case.engine.llm.resolve_turn_execution_target(has_real_images=False)
        case.request = replace(case.request, execution_context={**case.request.execution_context,
            "route_fingerprint": model_route_fingerprint(target)})
        executions, deliveries = [], []
        def execute(**kwargs):
            executions.append(kwargs["call"])
            # A confirmed tool-side delivery must not occur on the model retry.
            deliveries.append("confirmed-delivery-owned-by-tool")
            return ToolExecutionResult(tool_type="web_search", followup_context="CONFIRMED_ONCE_RESULT")
        case.engine.tool_handlers["web_search"].execute = execute
        result = case.driver(case.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(len(executions), 1)
        self.assertEqual(deliveries, ["confirmed-delivery-owned-by-tool"])
        self.assertEqual(len(server.sent), 3)
        self.assertEqual(server.sent[1], server.sent[2])
        self.assertIn("CONFIRMED_ONCE_RESULT", str(server.sent[-1]["messages"]))
        self.assertIn("owned-tool-once", str(server.sent[-1]["messages"]))
        self.assertFalse(server.sent[-1].get("response_format"))

    def test_common_agent_plain_unclosed_chunk_is_retained_without_replay(self):
        from tests.test_agent_session_runtime import AgentSessionRuntimeTests
        from companion_v01.agent.subagents.model_route import model_route_fingerprint
        case = AgentSessionRuntimeTests("test_common_sync_entry_accepts_plain_text_and_native_tools_without_json_repair")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.wire_model([])
        text = "Visible unclosed fragment"
        wire = "data: " + json.dumps({"id": "partial", "object": "chat.completion.chunk", "created": 1,
            "model": "deepseek-fixture", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}) + "\n\n"
        partial = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())
        _, server = self.tcp([(partial, True), error(503)], case.engine.llm)
        target = case.engine.llm.resolve_turn_execution_target(has_real_images=False)
        case.request = replace(case.request, execution_context={**case.request.execution_context,
            "route_fingerprint": model_route_fingerprint(target)})
        published = []
        case.engine.publish_subagent_progress = lambda **kwargs: published.append(kwargs["event"])
        result = case.driver(case.request, cancelled=lambda: False)
        self.assertEqual(result.status, "failed", result)
        self.assertEqual(len(server.sent), 1)
        self.assertEqual("".join(e["text"] for e in published if e.get("type") == "speech_chunk"), text)
        final = next(e["payload"] for e in published if e.get("type") == "final")
        self.assertEqual(final["speech"], text)
        self.assertTrue(final["_transient_final_failure"])
        self.assertFalse(final["_model_recovery"]["eligible_for_defer"])

    def test_common_loop_owns_steer_stop_and_revocation_during_retry_wait(self):
        from tests.test_agent_session_runtime import AgentSessionRuntimeTests, native
        from tests.test_subagent_engine import http_completion
        from companion_v01.tools.contracts import ToolExecutionResult
        from companion_v01.agent.subagents.model_route import model_route_fingerprint
        for action in ("steer", "stop", "revoke"):
            with self.subTest(action=action):
                case = AgentSessionRuntimeTests("test_common_sync_entry_accepts_plain_text_and_native_tools_without_json_repair")
                self.addCleanup(case.doCleanups)
                case.setUp()
                case.wire_model([])
                _, server = self.tcp([
                    lambda payload: http_completion(payload, native("web_search", {"query": "once"}, "owned-tool-once")),
                    error(503),
                    lambda payload: http_completion(payload, {"role": "assistant", "content": "Revised answer."}),
                ], case.engine.llm)
                target = case.engine.llm.resolve_turn_execution_target(has_real_images=False)
                case.request = replace(case.request, execution_context={**case.request.execution_context,
                    "route_fingerprint": model_route_fingerprint(target)})
                executions, woke = [], []
                released = []
                async def release_inputs(*, turn_token, steers):
                    released.extend(steers)
                case.engine.turn_coordinator.bind_input_release_listener(release_inputs)
                revoked = threading.Event()
                case.engine.tool_handlers["web_search"].execute = lambda **_k: executions.append(1) or ToolExecutionResult(
                    tool_type="web_search", followup_context="OWNED_TOOL_EVIDENCE")
                def interrupt(seconds, *, coordinator=None, control_id=""):
                    woke.append(control_id)
                    self.assertTrue(control_id)
                    if action == "revoke":
                        revoked.set()
                    else:
                        args = dict(profile_user_id=case.request.child_session_id,
                                    session_id=case.request.child_session_id, actor_id="qq:101")
                        receipt = (coordinator.offer_steer(**args, content="C_STEER_NEW_INPUT", source_id="c-owned-steer")
                                   if action == "steer" else coordinator.request_stop(**args))
                        self.assertTrue(receipt["ok"], receipt)
                    wait_for_retry(min(seconds, .03), coordinator=coordinator, control_id=control_id)
                with patch("companion_v01.agent.generation.retry.wait_for_retry", side_effect=interrupt):
                    result = case.driver(case.request, cancelled=revoked.is_set)
                self.assertEqual(executions, [1])
                self.assertEqual(len(woke), 1)
                self.assertEqual(len(server.sent), 3 if action == "steer" else 2)
                self.assertEqual(result.status, "succeeded" if action == "steer" else "cancelled", result)
                if action == "steer":
                    self.assertNotIn("C_STEER_NEW_INPUT", str(server.sent[-1]["messages"]))
                    self.assertIn("OWNED_TOOL_EVIDENCE", str(server.sent[-1]["messages"]))
                    self.assertEqual([item.content for item in released], ["C_STEER_NEW_INPUT"])

    def run_generation(self, llm, *, mode="sync", max_requests=5, **kwargs):
        engine = generation_engine(llm)
        budget = RequestBudget.generation(clock=self.clock, max_requests=max_requests)
        with request_budget_scope(budget):
            events, output = drain(engine._generate_round(
                mode=mode,
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                    **kwargs,
                ),
            ))
        self.assertIsNone(current_request_budget())
        return events, output, budget

    def test_sync_503_repeats_identical_payload_with_wait(self):
        llm = self.make([error(), httpx.Response(200, json=response_payload())])
        _, output, budget = self.run_generation(llm)
        self.assertEqual(output["speech"], "A safe answer.")
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertFalse(self.sent[0].get("stream"))
        self.assertEqual(self.waits, [5])
        self.assertEqual((budget.actual_requests, budget.transport_failures, budget.format_repairs), (2, 1, 0))

    def test_stream_503_cache_echo_stays_stream_cached(self):
        llm = self.make([error(message="unsupported prompt_cache_key"), summary_stream_response(response_payload()["choices"][0]["message"]["content"])])
        _, output, budget = self.run_generation(llm, mode="stream")
        self.assertEqual(output["speech"], "A safe answer.")
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertTrue(all(p["stream"] for p in self.sent))
        self.assertTrue(self.sent[0].get("prompt_cache_key"))
        self.assertEqual(budget.compatibility_adjustments, 0)

    def test_unknown_500_and_401_cache_echo_do_not_compat_or_retry(self):
        for status in (500, 401):
            with self.subTest(status=status):
                self.sent.clear(); self.waits.clear()
                llm = self.make([error(status, message="unknown parameter prompt_cache_key")])
                _, output, budget = self.run_generation(llm, mode="stream")
                self.assertEqual(len(self.sent), 1)
                self.assertFalse(self.waits)
                self.assertFalse(output["_model_recovery"]["eligible_for_defer"])
                self.assertEqual(budget.compatibility_adjustments, 0)

    def test_explicit_400_cache_compatibility_preserves_other_fields(self):
        llm = self.make([error(400, message="unknown parameter prompt_cache_key"), httpx.Response(200, json=response_payload())])
        _, output, budget = self.run_generation(llm)
        self.assertEqual(output["speech"], "A safe answer.")
        self.assertEqual(budget.compatibility_adjustments, 1)
        self.assertNotIn("prompt_cache_key", self.sent[1])
        self.assertEqual({k:v for k,v in self.sent[0].items() if not k.startswith("prompt_cache_")}, self.sent[1])
        self.assertFalse(self.waits)

    def test_explicit_stream_rejection_switches_once_and_then_stays_nonstream(self):
        llm = self.make([error(400, message="streaming is not supported"), error(), httpx.Response(200, json=response_payload())])
        _, output, budget = self.run_generation(llm, mode="stream")
        self.assertEqual(output["speech"], "A safe answer.")
        self.assertEqual([p.get("stream", False) for p in self.sent], [True, False, False])
        self.assertEqual(self.sent[1], self.sent[2])
        self.assertEqual((budget.actual_requests, budget.compatibility_adjustments), (3, 1))
        self.assertEqual(self.waits, [5])

    def test_retry_after_larger_than_window_is_not_shortened_or_sent(self):
        llm = self.make([error(429, retry_after=300)])
        _, output, budget = self.run_generation(llm)
        handoff = output["_model_recovery"]
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.waits)
        self.assertEqual(handoff["reason"], "wait_exceeds_budget")
        self.assertTrue(handoff["eligible_for_defer"])
        self.assertEqual(handoff["failure"]["retry_after_s"], 300)
        self.assertEqual(handoff["budget"], budget.snapshot())
        self.assertEqual(handoff["action"], "finish")
        self.assertNotIn("waiting_service", json.dumps(output))
        self.assertTrue(output["_transient_final_failure"])

    def test_timeout_allows_only_one_extra_send_even_if_second_failure_is_503(self):
        llm = self.make([httpx.ReadTimeout(""), error()])
        _, output, budget = self.run_generation(llm)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(budget.timeout_followup_requests, 1)
        self.assertEqual(output["_model_recovery"]["reason"], "timeout_allowance_exhausted")
        self.assertEqual(self.waits, [5])

    def test_outer_probe_one_send_budget_is_not_reset(self):
        llm = self.make([error()])
        _, output, budget = self.run_generation(llm, max_requests=1)
        self.assertEqual(budget.actual_requests, 1)
        self.assertTrue(output["_model_recovery"]["eligible_for_defer"])
        self.assertEqual(output["_model_recovery"]["budget"]["max_requests"], 1)
        self.assertFalse(self.waits)

    def test_known_500_overload_retries_but_quota_does_not(self):
        llm = self.make([error(500, code="overloaded_error"), httpx.Response(200, json=response_payload())])
        _, output, _ = self.run_generation(llm)
        self.assertEqual(output["speech"], "A safe answer.")
        self.sent.clear(); self.waits.clear()
        _, output, _ = self.run_generation(self.make([error(429, code="insufficient_quota")]))
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.waits)
        self.assertFalse(output["_model_recovery"]["eligible_for_defer"])

    def test_format_failure_keeps_original_bounded_json_repair(self):
        llm = self.make([httpx.Response(200, json=response_payload('{"speech":')),
                         httpx.Response(200, json=response_payload())])
        _, output, budget = self.run_generation(llm)
        self.assertEqual(output["speech"], "A safe answer.")
        self.assertEqual(budget.format_repairs, 1)
        self.assertEqual(budget.transport_failures, 0)
        self.assertEqual(self.waits, [])
        self.assertEqual(self.sent[0]["prompt_cache_key"], self.sent[1]["prompt_cache_key"])

    def test_full_request_cap_uses_real_sends_and_5_10_20_40_waits(self):
        llm = self.make([error() for _ in range(5)])
        observed = []
        with observation_scope(lambda kind, data, content: observed.append(data) if kind == 'model_retry' else None):
            _, output, budget = self.run_generation(llm, mode="stream")
        self.assertEqual(budget.actual_requests, 5)
        self.assertEqual(len(self.sent), 5)
        self.assertEqual(self.waits, [5, 10, 20, 40])
        self.assertTrue(output["_model_recovery"]["eligible_for_defer"])
        self.assertEqual([e['stage'] for e in observed], ['retrying', 'retry_wait_ended'] * 4)
        self.assertEqual(len({e['wait_id'] for e in observed}), 4)
        self.assertEqual(len({e['logical_request_id'] for e in observed}), 1)
        orders = [e['wait_order'] for e in observed[::2]]
        self.assertEqual(orders, sorted(set(orders)))
        for start, end in zip(observed[::2], observed[1::2]):
            self.assertEqual(start['wait_id'], end['wait_id'])
            self.assertEqual(start['wait_order'], end['wait_order'])
            self.assertEqual(start['logical_request_id'], end['logical_request_id'])
            self.assertEqual(start['actual_attempts'], end['actual_attempts'])
            self.assertIsNone(start['next_retry_at'])
            self.assertIsNone(end['next_retry_at'])

    def test_maintenance_has_independent_600_scope_and_same_mode_retry(self):
        llm = self.make([error(), summary_stream_response('{"summary":"usable"}')])
        client = build_akane_llm_client(llm)
        outer = RequestBudget.generation(clock=self.clock, max_requests=1)
        with request_budget_scope(outer), patch("companion_v01.memcore_integration.adapters._wait_before_retry", side_effect=self.advance):
            result = client.call(LLMRequest(task_type=TaskType.SUMMARY, system_prompt="system", user_prompt="user",
                                            max_retries=2, fallback={"summary":""}))
            self.assertIs(current_request_budget(), outer)
        self.assertTrue(result.ok, result)
        self.assertEqual(outer.actual_requests, 0)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], self.sent[1])
        self.assertTrue(self.sent[0]["stream"])

    def test_public_speech_chunk_then_disconnect_is_preserved_without_replay(self):
        class BrokenSSE(httpx.SyncByteStream):
            closed = False
            def __iter__(self):
                chunk = {"id":"local", "created":0, "model":"test-model", "object":"chat.completion.chunk",
                    "choices":[{"index":0, "delta":{"content":'{"speech":"Already visible, unfinished'}, "finish_reason":None}]}
                yield ("data: " + json.dumps(chunk) + "\n\n").encode()
                raise httpx.ReadError("disconnected")
            def close(self):
                self.closed = True
        stream = BrokenSSE()
        llm = self.make([httpx.Response(200, headers={"content-type":"text/event-stream"}, stream=stream)])
        events, output, budget = self.run_generation(llm, mode="stream")
        chunks = [e for e in events if e.get("type") == "speech_chunk"]
        self.assertTrue(chunks, events)
        self.assertIn("Already visible", output["speech"])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.waits)
        self.assertTrue(stream.closed)
        self.assertEqual(output["_model_recovery"]["partial"], {"presented":True, "resumable":False})
        self.assertFalse(output["_model_recovery"]["eligible_for_defer"])
        self.assertEqual(budget.actual_requests, 1)
        self.assertFalse(any(e.get("type") == "speech_reset" for e in events))

    def test_native_tool_argument_fragment_then_disconnect_never_becomes_new_call(self):
        class BrokenToolSSE(httpx.SyncByteStream):
            def __iter__(self):
                chunk = {"id":"local", "created":0, "model":"test-model", "object":"chat.completion.chunk",
                    "choices":[{"index":0, "delta":{"tool_calls":[{"index":0, "id":"incomplete-call", "type":"function",
                        "function":{"name":"lookup", "arguments":'{"query":'}}]}, "finish_reason":None}]}
                yield ("data: " + json.dumps(chunk) + "\n\n").encode()
                raise httpx.ReadError("disconnected")
        llm = self.make([httpx.Response(200, headers={"content-type":"text/event-stream"}, stream=BrokenToolSSE())])
        _, output, budget = self.run_generation(llm, mode="stream")
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(output["tool_call"])
        self.assertFalse(output["_model_recovery"]["eligible_for_defer"])
        self.assertTrue(output["_model_recovery"]["partial"]["presented"])
        self.assertEqual(budget.actual_requests, 1)
        self.assertFalse(self.waits)


class RetryWaitControlTests(unittest.TestCase):
    def test_real_wait_close_on_cancel_boundary_budget_pause_and_normal(self):
        from companion_v01.model_runtime.retry import RetryDecision
        from companion_v01.model_runtime.failures import ModelFailure
        async def scenario(mode):
            coordinator = TurnCoordinator()
            runtime = GenerationRetryMixin()
            runtime.turn_coordinator = coordinator
            runtime._record_generation_metric = lambda _: None
            observed, controls = [], []
            budget = RequestBudget.generation(window_s=.06 if mode in {'budget', 'pause'} else 120)
            budget.admit()
            failure = ModelFailure(kind='http_status', status_code=503)
            async with coordinator.hold('p', 's', actor_id='a', channel='desktop') as token:
                if mode == 'pause':
                    self.assertTrue(coordinator.control_token(token, 'pause')['ok'])
                def control():
                    if mode == 'cancel':
                        controls.append(coordinator.request_stop_token(token))
                    else:
                        controls.append(coordinator.offer_steer(profile_user_id='p', session_id='s',
                            actor_id='a', content='new input'))
                timer = threading.Timer(.02, control) if mode in {'cancel', 'boundary'} else None
                if timer:
                    timer.start()
                try:
                    with request_budget_scope(budget), generation_scope(ContextRequest(session_id="s", profile_user_id="u", user_message="", recent_raw=[], confirmed_snippets=[], now_ts=0, request_projection_state={'turn_control_id':token})), \
                         observation_scope(lambda kind, data, content: observed.append(data) if kind == 'model_retry' else None), \
                         coordinator.execution_scope(token, cancelled=lambda: False):
                        decision = RetryDecision('retry', 'temporary', delay_s=.04 if mode == 'boundary' else
                                                 0 if mode == 'normal' else 60)
                        if mode in {'budget', 'pause'}:
                            with self.assertRaises(GenerationRetryFinished) as caught:
                                runtime._wait_generation_retry(decision, failure)
                            self.assertIs(caught.exception.failure, failure)
                            self.assertEqual(caught.exception.decision.reason, 'budget_exhausted')
                        elif mode == 'cancel':
                            with self.assertRaises(ModelRequestCancelled):
                                runtime._wait_generation_retry(decision, failure)
                        else:
                            runtime._wait_generation_retry(decision, failure)
                    self.assertEqual(budget.actual_requests, 1)  # No new SDK admission or provider invocation.
                    self.assertEqual([e['stage'] for e in observed], ['retrying', 'retry_wait_ended'])
                    self.assertTrue(observed[0]['logical_request_id'])
                    self.assertEqual(observed[0]['wait_id'], observed[1]['wait_id'])
                    self.assertEqual(observed[0]['wait_order'], observed[1]['wait_order'])
                    self.assertTrue(all(e['next_retry_at'] is None for e in observed))
                    if mode == 'boundary':
                        self.assertTrue(controls[0]['ok'])
                        self.assertTrue(coordinator.has_pending_controls(token))
                        self.assertEqual(len(coordinator.drain(token)['steers']), 1)
                    if mode == 'cancel':
                        self.assertEqual(controls, [True])
                    if mode == 'pause':
                        self.assertTrue(coordinator.is_paused(token))
                finally:
                    if timer:
                        timer.cancel()
                        timer.join()
        for mode in ('normal', 'cancel', 'boundary', 'budget', 'pause'):
            with self.subTest(mode=mode):
                asyncio.run(scenario(mode))

    def test_paused_wait_rechecks_budget_even_without_resume(self):
        async def scenario():
            coordinator = TurnCoordinator()
            async with coordinator.hold("p", "s", actor_id="a", channel="desktop") as token:
                coordinator.control_token(token, "pause")
                budget = RequestBudget.generation(window_s=.03)
                budget.admit()
                start = time.monotonic()
                with request_budget_scope(budget):
                    wait_for_retry(.01, coordinator=coordinator, control_id=token)
                self.assertLess(time.monotonic() - start, .5)
                self.assertEqual(budget.remaining_s, 0)
                self.assertTrue(coordinator.is_paused(token))
        asyncio.run(scenario())

    def test_pause_does_not_consume_controls_and_revocation_wakes_without_resume(self):
        async def scenario():
            coordinator = TurnCoordinator()
            async with coordinator.hold("p", "s", actor_id="a", channel="desktop") as token:
                self.assertTrue(coordinator.control_token(token, "pause")["ok"])
                cancelled, entered, stopped = threading.Event(), threading.Event(), threading.Event()
                errors = []
                def run():
                    try:
                        with cancellation_scope(cancelled.is_set):
                            entered.set()
                            wait_for_retry(.02, coordinator=coordinator, control_id=token)
                    except ModelRequestCancelled:
                        errors.append("cancelled")
                    finally:
                        stopped.set()
                thread = threading.Thread(target=run)
                thread.start()
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(stopped.wait(.08), "paused wait must not proceed when retry delay elapses")
                    cancelled.set()
                    self.assertTrue(stopped.wait(.5), "revocation must not require resume")
                    self.assertEqual(errors, ["cancelled"])
                    self.assertTrue(coordinator.is_paused(token))
                    self.assertFalse(coordinator.has_pending_controls(token))
                finally:
                    cancelled.set()
                    thread.join(1)
        asyncio.run(scenario())

    def test_external_cancellation_wakes_bounded_wait_without_busy_spin(self):
        cancelled = threading.Event()
        calls = []
        def check():
            calls.append(1)
            return cancelled.is_set()
        timer = threading.Timer(.04, cancelled.set)
        timer.start()
        try:
            start = time.monotonic()
            with cancellation_scope(check), self.assertRaises(ModelRequestCancelled):
                wait_for_retry(60)
            self.assertLess(time.monotonic() - start, 1)
            self.assertLess(len(calls), 12)
        finally:
            timer.cancel(); timer.join()

    def test_pending_input_preserves_the_frozen_request_during_retry(self):
        async def exercise():
            coordinator = TurnCoordinator()
            sent = []
            def respond(request):
                sent.append(json.loads(request.content))
                return error() if len(sent) == 1 else httpx.Response(200, json=response_payload())
            llm = runtime(self, respond)
            engine = generation_engine(llm)
            engine.turn_coordinator = coordinator
            async with coordinator.hold("u", "s", actor_id="owner") as token:
                accepted = []
                def steer():
                    accepted.append(coordinator.offer_steer(profile_user_id="u", session_id="s", actor_id="owner", content="new input"))
                timer = threading.Timer(.05, steer)
                timer.start()
                try:
                    with coordinator.execution_scope(token, cancelled=lambda:False), patch(
                            'companion_v01.agent.generation.retry.wait_for_retry',
                            side_effect=lambda seconds, **kwargs: wait_for_retry(min(seconds, .08), **kwargs)):
                        _, output = drain(engine._generate_round(
                            mode="sync",
                            inputs=ContextRequest(
                                **GENERATION_ARGS,
                                request_projection_state={"turn_control_id":token},
                            ),
                        ))
                    self.assertEqual(len(sent), 2)
                    self.assertEqual(sent[0], sent[1])
                    self.assertFalse(output.get("_transient_final_failure"))
                    self.assertTrue(coordinator.has_pending_controls(token))
                    self.assertTrue(accepted[0]["ok"])
                    self.assertEqual(len(coordinator.drain(token)["steers"]), 1)
                finally:
                    timer.cancel(); timer.join()
        asyncio.run(exercise())
