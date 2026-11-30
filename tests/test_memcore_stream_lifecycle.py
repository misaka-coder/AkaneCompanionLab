"""Manager lifecycle predicates against real loopback SSE and temporary SQLite."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import threading
import unittest
from unittest.mock import patch

from memcore import SQLiteMemoryStore
from companion_v01.model_runtime.contracts import ModelBundle
from services.internal_stream_observation import InternalStreamObservation
from services.llm_client import build_llm_client
from tests import test_memcore_chat_prefix as fixtures
from tests import test_memcore_internal_stream as transport


class MemcoreStreamLifecycleTests(unittest.TestCase):
    # Borrow helper methods only: importing/deriving the TestCase would rerun its
    # unrelated suites and conflate manager and transport coverage.
    scope = fixtures.PrefixManagerTests.scope
    tools = fixtures.PrefixManagerTests.tools
    context = fixtures.PrefixManagerTests.context

    @classmethod
    def setUpClass(cls):
        transport.LoopbackTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        transport.LoopbackTests.tearDownClass.__func__(cls)

    def setUp(self):
        fixtures.PrefixManagerTests.setUp(self)
        self.db_path = self.manager.storage_path
        client = build_llm_client(api_key="offline-fixture", base_url=self.url,
                                  protocol="openai", max_retries=0)
        self.addCleanup(client.close)
        # Register after client cleanup so LIFO closes the manager first.
        self.addCleanup(self.manager.close)
        del self.llm.__dict__["_create_completion"]
        self.llm.chat = ModelBundle(client, "local")
        self.llm.memcore_summary = self.llm.chat
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        dispatch_patch = patch.object(self.llm, "_dispatch_provider", wraps=self.llm._dispatch_provider)
        self.dispatch = dispatch_patch.start()
        self.addCleanup(dispatch_patch.stop)
        self.body_seen = threading.Event()
        original_event = InternalStreamObservation.event

        def event(observer, kind):
            original_event(observer, kind)
            if kind == "body":
                self.body_seen.set()

        observer_patch = patch.object(InternalStreamObservation, "event", event)
        observer_patch.start()
        self.addCleanup(observer_patch.stop)

    def prepare_measured_history(self, *, child_id=""):
        current_id = "input"
        if child_id:
            self.scope = dict(profile_user_id=child_id, session_id=child_id, character_pack_id="")
            self.manager.bind_subagent_runtime(child_id, self.llm)
            current_id = fixtures.open_dialogue(
                self, source_id="child-input", text="child lifecycle task", timestamp=100,
            )
            self.system = self.manager._get_system(**self.scope)
        fixtures.seed_closed_history(self, current_source_id=current_id)
        fixtures.measure_history_fixture(self)
        self.dispatch.assert_not_called()

    def state(self, *, store=None, system=None):
        system = system or self.system
        store = store or system.store
        namespace = system.namespace
        return deepcopy({
            "generations": store.get_conversation_generations(namespace=namespace),
            "projection_rows": store.get_context_projection_rows(
                namespace=namespace,
                turn_ids=tuple(bundle.turn_id for bundle in store.list_compaction_bundles(namespace=namespace)),
                provider_profile="openai_chat"),
            "working": store.get_working_segments(namespace=namespace, provider_profile="openai_chat"),
            "summaries": store.get_visible_episodic_summaries(namespace=namespace, limit=20),
        })

    def start_stream(self):
        script = transport.Script(
            [(0, transport.wire("openai", '{"diary_summary":'))]
            + [(.025, b": ping\n\n") for _ in range(24)]
            + [(0, transport.wire("openai", '"Verified lifecycle summary."}'))]
            + [(0, event) for event in transport.terminal("openai")]
        )
        self.scripts.put(script)
        result = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["status"], "scheduled", result)
        self.assertTrue(script.received.wait(3), "request never reached loopback transport")
        self.assertTrue(self.body_seen.wait(3), "partial JSON body was not consumed")
        return script

    def wait_quiescent(self):
        with self.manager._jobs_condition:
            ready = self.manager._jobs_condition.wait_for(
                lambda: not self.manager._background_compactions, timeout=4)
        self.assertTrue(ready, "manager compactions never quiesced")

    def test_request_shutdown_closes_inflight_stream_without_publication(self):
        self.prepare_measured_history()
        before = self.state()
        script = self.start_stream()
        self.manager.request_shutdown()
        self.wait_quiescent()
        self.assertTrue(script.disconnected.wait(2), "shutdown left provider SSE open")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.llm._metrics.get("memcore_internal_requests"), 1)
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertTrue(self.manager.close(timeout=2))

    def test_close_cancels_inflight_stream_and_persistent_projection_is_unchanged(self):
        self.prepare_measured_history()
        before = self.state()
        script = self.start_stream()
        self.assertTrue(self.manager.close(timeout=3))
        self.assertTrue(script.disconnected.wait(2), "close left provider SSE open")
        reopened = SQLiteMemoryStore(str(self.db_path))
        try:
            self.assertEqual(self.state(store=reopened), before)
        finally:
            reopened.close()
        self.assertTrue(self.manager._closed)
        self.assertEqual(self.dispatch.call_count, 1)

    def test_forget_subagent_stops_only_its_stream_then_deletes_namespace(self):
        # Retain another namespace and prove the deletion predicate does not
        # become a manager-global cancellation signal.
        self.tools("parent", body="parent evidence must survive")
        parent_system = self.system
        parent_before = self.state()
        child_id = "subagent_stream_lifecycle"
        self.prepare_measured_history(child_id=child_id)
        child_before = self.state()
        script = self.start_stream()
        result = self.manager.forget_subagent(child_id)
        self.assertEqual(result["status"], "deleting", result)
        self.wait_quiescent()
        self.assertTrue(script.disconnected.wait(2), "namespace deletion left SSE open")
        self.assertEqual(self.state(), child_before, "cancelled child summary was published")
        result = self.manager.forget_subagent(child_id)
        self.assertEqual(result["status"], "deleted", result)
        self.assertEqual(self.state(system=parent_system), parent_before)
        self.assertFalse(self.manager._shutdown_event.is_set())
        self.assertNotIn((self.system.namespace.tenant_id, child_id, self.system.namespace.domain_id or "", child_id),
                         self.system.store.list_projection_namespaces())
        opened = self.manager.begin_input_turn(
            {"source_id": "still-live", "content": "parent continues", "timestamp": 103},
            **fixtures.PrefixManagerTests.scope,
        )
        self.assertTrue(opened["ok"], opened)
        self.assertEqual(self.dispatch.call_count, 1)

    def test_same_namespace_coalesces_without_duplicate_model_send(self):
        self.prepare_measured_history()
        script = self.start_stream()
        for _ in range(5):
            result = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
            self.assertEqual(result["status"], "coalesced", result)
        key = self.manager._compaction_namespace_key(self.system)
        with self.manager._lock:
            self.assertEqual(len(self.manager._background_compactions), 1)
            self.assertEqual(list(self.manager._pending_compactions), [key])
        self.wait_quiescent()
        self.assertTrue(script.finished.wait(2))
        state = self.state()
        self.assertEqual(len(state["summaries"]), 1)
        self.assertEqual(self.llm._metrics.get("memcore_internal_requests"), 1)
        self.assertEqual(self.llm._metrics.get("memcore_prefix_calls"), 1)
        self.assertEqual(self.dispatch.call_count, 1, "coalesced maintenance sent a duplicate model request")
        self.assertTrue(self.scripts.empty())
        with self.manager._lock:
            self.assertFalse(self.manager._pending_compactions)


if __name__ == "__main__":
    unittest.main()
