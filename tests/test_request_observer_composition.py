"""Explicit observer assembly, real SDK wire and temporary Jobs consumption."""
from contextlib import ExitStack
from copy import deepcopy
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI
import requests
import config
from services.llm_client import AnthropicCompatClient
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.agent.completions.request_observation import build_completion_request_observer
from memcore import ChatCompactionPrefix, ChatContextSnapshot
from tests import test_tool_completion_restart as fixtures


class RequestObserverCompositionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(config, "MEMCORE_COMPACTION_REQUEST_MODE", "independent"))

    def scenario(self, protocol="openai", *, fail_attempts=0, omit_after_first=False,
                 response_text='{"speech":"fixture valid reply","tool_call":null}', cancelled=None,
                 idle=False):
        fixture = fixtures.ToolCompletionRestartTests()
        fixture.profile = "anthropic" if protocol == "anthropic" else "openai_chat"
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        job, result = fixture.managed_result()
        if not idle:
            fixture.record_result(job, result)
            fixture.freeze_before_restart()
        fixture.restart()
        if idle:
            fixture.source_id = "idle-completion-input"
            opened = fixture.manager.begin_input_turn({"source_id": fixture.source_id,
                "content": "process the completed task", "timestamp": 104}, **fixture.scope)
            self.assertTrue(opened["ok"], opened)
            fixture.turn_id = opened["turn_id"]
        engine = fixture.build_engine()
        wires = []

        def body(payload):
            wires.append(deepcopy(payload))
            if cancelled is not None:
                cancelled.set()
            if len(wires) <= fail_attempts:
                return 503, {"error": {"message": "controlled unavailable", "type": "server_error"}}
            if protocol == "anthropic":
                return 200, {"id": "controlled", "type": "message", "role": "assistant", "model": "fixture",
                    "content": [{"type": "text", "text": response_text}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5}}
            value = {"id": "controlled", "object": "chat.completion", "created": 1, "model": "fixture",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": response_text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
            if payload.get("stream"):
                chunk = {"id": "controlled", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
                    "choices": [{"index": 0, "delta": {"content": response_text}, "finish_reason": None}]}
                final = {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                return 200, "data: " + json.dumps(chunk) + "\n\ndata: " + json.dumps(final) + "\n\ndata: [DONE]\n\n"
            return 200, value

        if protocol == "openai":
            def send(request):
                payload = json.loads(request.content)
                status, value = body(payload)
                if isinstance(value, str):
                    return httpx.Response(status, content=value.encode(), headers={"content-type": "text/event-stream"})
                return httpx.Response(status, json=value)
            client = OpenAI(api_key="fixture", base_url="http://test.invalid/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(send)))
            client._akane_protocol = "openai"
            self.stack.callback(client.close)
        else:
            client = AnthropicCompatClient(api_key="fixture", base_url="http://test.invalid", max_retries=0)
            def post(url, **kwargs):
                status, value = body(kwargs["json"])
                response = requests.Response()
                response.status_code = status
                response.url = url
                response._content = json.dumps(value).encode()
                response._content_consumed = True
                return response
            self.stack.enter_context(patch("services.llm_client.requests.post", side_effect=post))
        bundle = ModelBundle(client, "fixture")
        with ExitStack() as setup:
            for name in ("_build_chat_bundle", "_build_aux_bundle", "_build_memcore_summary_bundle"):
                setup.enter_context(patch.object(LLMRuntime, name, return_value=bundle))
            setup.enter_context(patch.object(LLMRuntime, "_build_vision_bundle", return_value=None))
            runtime = LLMRuntime(settings=BotSettingsView(llm_auto_compact_token_limit=0), log_dir=fixture.root / "llm")
        engine.llm = runtime
        if omit_after_first:
            original = runtime._build_completion_kwargs
            def build(**kwargs):
                payload = original(**kwargs)
                if wires:
                    # Controlled second attempt drops tool evidence before the
                    # final provider observer; SDK encoding remains production.
                    indexes = [i for i, m in enumerate(payload["messages"])
                               if m.get("role") in {"system", "user"}
                               and not any(isinstance(b, dict) and b.get("type") == "tool_result"
                                           for b in (m.get("content") if isinstance(m.get("content"), list) else []))]
                    payload["messages"] = [payload["messages"][i] for i in indexes]
                    payload.persistent_message_indexes = tuple(i for i, m in enumerate(payload["messages"]) if m.get("role") == "user")
                return payload
            runtime._build_completion_kwargs = build
        def run_restored(*, mode="sync", payload=None):
            target = runtime.resolve_turn_execution_target(has_real_images=False)
            turn = fixtures.PreparedTurn(
                fixtures.TurnIdentity(fixture.owner.session_id, fixture.owner.profile_user_id, "fixture", "", "", "", "trace"),
                fixtures.TurnRequest(mode, payload or {}, SimpleNamespace(effective_mode=fixtures.ClientMode.QQ_TEXT),
                    "finish the fixture task", 100, "", "", "", "", None),
                fixtures.TurnPersistence(False, False, False, True, False, None, "qq_private"),
                fixtures.TurnPromptState(
                    resource_manifest=None,
                    chat_model_override="",
                    extra_user_context="",
                    user_images=[],
                    execution_target=target,
                    final_debug_enabled=False,
                    recent_raw=[],
                    confirmed_snippets=[],
                    exclude_source_ids=[],
                    request_projection_state={"current_user_source_id": fixture.source_id, "turn_id": fixture.turn_id},
                ),
                fixtures.TurnMemoryState({}, fixture.source_id, fixture.turn_id, None),
                fixtures.TurnDiagnostics({}, {}, {}, {}, {}))
            return fixtures.exhaust(fixtures.run_turn_rounds(engine, turn))
        fixture.run_restored = run_restored
        return fixture, engine, job, wires

    def test_owned_evidence_consumed_by_openai_stream_and_anthropic_sync(self):
        for protocol, mode in (("openai", "stream"), ("anthropic", "sync")):
            with self.subTest(protocol=protocol):
                fixture, _, job, wires = self.scenario(protocol)
                fixture.run_restored(mode=mode)
                fixture.assert_consumed(job)
                self.assertTrue(wires)
                self.assertIn("terminal-fixture-1-END", str(wires[-1]["messages"]))

    def test_retry_consumes_only_successful_attempt_not_candidate_union(self):
        for protocol in ("openai", "anthropic"):
            with self.subTest(protocol=protocol):
                fixture, _, job, wires = self.scenario(protocol, fail_attempts=1, omit_after_first=True)
                fixture.run_restored()
                fixture.assert_unread(job)
                self.assertEqual(len(wires), 2)
                self.assertIn("terminal-fixture-1-END", str(wires[0]["messages"]))
                self.assertNotIn("terminal-fixture-1-END", str(wires[-1]["messages"]))

    def test_retry_same_input_consumes_once_after_success(self):
        fixture, _, job, wires = self.scenario(fail_attempts=1)
        fixture.run_restored()
        fixture.assert_consumed(job)
        self.assertEqual(len(wires), 2)
        self.assertEqual(wires[0]["messages"][:3], wires[-1]["messages"][:3])
        # Idempotent persisted identity is preserved by the original Store.
        saved = fixture.store.get(job.job_id, owner=job.owner)
        self.assertEqual(saved.model_consumed_by, fixture.turn_id)

    def test_parsing_refusal_does_not_commit(self):
        fixture, _, job, wires = self.scenario(response_text="{}")
        fixture.run_restored()
        fixture.assert_unread(job)
        self.assertTrue(wires)

    def test_cancellation_after_transport_does_not_commit(self):
        stopped = threading.Event()
        fixture, _, job, wires = self.scenario(cancelled=stopped)
        with cancellation_scope(stopped.is_set):
            try:
                fixture.run_restored(mode="stream")
            except ModelRequestCancelled:
                pass
        fixture.assert_unread(job)
        self.assertTrue(wires)

    def live_observer(self):
        fixture, engine, job, wires = self.scenario()
        work = fixture.runtime.completion_work.begin(owner=fixture.owner, character_pack_id="fixture",
            channel="qq_text", turn_id=fixture.turn_id, request_bound=True)
        self.addCleanup(fixture.runtime.completion_work.close, work)
        projection = fixture.projection(engine)
        context = {"memcore_projection_read": projection}
        return fixture, engine, job, wires, work, context

    def test_prefix_maintenance_send_preserves_main_candidates_without_consumption(self):
        fixture, engine, job, wires, work, context = self.live_observer()
        work.observe_request([job])
        bundle = engine.llm.chat
        captured = CapturedCompletionRequest.capture(bundle, {"model": bundle.model, "messages": [
            {"role": "system", "content": "fixture"}, {"role": "user", "content": "finish the fixture task"},
        ]})
        snapshot = ChatContextSnapshot("openai_chat", tuple(captured.public_messages()),
                                       ((), (fixture.source_id,)), captured)
        engine.llm.call_memcore_prefix_json(chat_prefix=ChatCompactionPrefix(snapshot, 1, 2, "raw"),
                                            contract='Return {"speech":"..."}.', fallback={})
        self.assertEqual(list(work.request_jobs), [job.job_id])
        self.assertEqual(len(wires), 1, "maintenance transport was actually entered")
        self.assertIn("Internal memory maintenance", wires[0]["messages"][-1]["content"])
        fixture.assert_unread(job)

    def test_binding_rejection_clears_old_candidate_before_return(self):
        fixture, engine, job, wires, work, context = self.live_observer()
        order = []
        work.observe_request([job])
        def reject(request):
            order.append(list(work.request_jobs))
            return {"ok": False, "reason": "controlled_binding_rejection"}
        observer = build_completion_request_observer(engine, binding_observer=reject, model_client=engine.llm,
            generation_context=context, **fixture.scope)
        receipt = observer({"history_messages": []})
        self.assertFalse(receipt["ok"])
        self.assertEqual(order, [[]])
        work.commit()
        fixture.assert_unread(job)
        self.assertEqual(wires, [])

    def test_legacy_no_observer_remains_explicit_weak_mode(self):
        fixture, engine, job, _, work, context = self.live_observer()
        # Historical clients without observer support retain the old queried /
        # offered contract. This is not a production wire-consumption guarantee.
        legacy = type("LegacyClient", (), {"supports_request_observer": False})()
        self.assertIsNone(build_completion_request_observer(engine, binding_observer=None, model_client=legacy,
            generation_context=context, **fixture.scope))
        self.assertTrue(work.request_bound)
        fixture.assert_unread(job)
        fixture.runtime.completion_work.close(work)
        legacy_work = fixture.runtime.completion_work.begin(owner=fixture.owner, character_pack_id="fixture",
            channel="qq_text", turn_id=fixture.turn_id, request_bound=False)
        self.addCleanup(fixture.runtime.completion_work.close, legacy_work)
        legacy_work.query(job)
        legacy_work.commit()
        fixture.assert_consumed(job)

    def test_binding_support_uses_actual_frozen_model_not_base_runtime(self):
        for base_support, actual_support in ((True, False), (False, True)):
            with self.subTest(base=base_support, actual=actual_support):
                fixture, engine, _, _ = self.scenario()
                engine.host_tool_jobs = None
                context = {"memcore_projection_read": fixture.projection(engine)}
                engine.llm = SimpleNamespace(supports_request_observer=base_support)
                actual = SimpleNamespace(supports_request_observer=actual_support)
                observer = engine._build_memcore_request_observer(generation_context=context,
                    request_projection_state={"_agent_config": SimpleNamespace(model_client=actual)}, **fixture.scope)
                self.assertEqual(observer is not None, actual_support)

    def test_visible_text_without_source_owned_descriptor_is_not_consumed(self):
        fixture, engine, job, wires = self.scenario()
        original = engine._prepare_generation_context
        def context(**kwargs):
            prepared = original(**kwargs)
            prepared.pop("memcore_projection_read")
            return prepared
        engine._prepare_generation_context = context
        fixture.run_restored()
        self.assertIn("terminal-fixture-1-END", str(wires[-1]["messages"]))
        fixture.assert_unread(job)


if __name__ == "__main__":
    unittest.main()
