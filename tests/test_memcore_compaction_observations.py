"""F owner snapshots against real loopback maintenance and temporary SQLite."""
import time
import unittest
from unittest.mock import Mock, patch

from companion_v01.jobs.observations import observation_scope
from companion_v01.model_runtime.retry import RequestBudget
from tests import test_memcore_chat_prefix as fixtures
from tests import test_memcore_internal_stream as transport
from tests import test_memcore_stream_lifecycle as lifecycle


class MaintenanceSnapshotTests(unittest.TestCase):
    scope = fixtures.PrefixManagerTests.scope
    tools = fixtures.PrefixManagerTests.tools
    context = fixtures.PrefixManagerTests.context
    prepare_measured_history = lifecycle.MemcoreStreamLifecycleTests.prepare_measured_history
    state = lifecycle.MemcoreStreamLifecycleTests.state
    start_stream = lifecycle.MemcoreStreamLifecycleTests.start_stream
    wait_quiescent = lifecycle.MemcoreStreamLifecycleTests.wait_quiescent
    setUp = lifecycle.MemcoreStreamLifecycleTests.setUp

    @classmethod
    def setUpClass(cls):
        transport.LoopbackTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        transport.LoopbackTests.tearDownClass.__func__(cls)

    def snapshot(self):
        return self.manager.compaction_recovery_snapshot(**self.scope)

    def test_reopen_during_stream_then_only_core_commit_is_success_and_costs_stay_separate(self):
        self.prepare_measured_history()
        before = self.state()
        self.llm._metrics.update(reported_input_tokens=17, reported_output_tokens=9,
                                 memcore_reported_input_tokens=1000)
        self.llm._notify_input_usage = Mock()
        events = []
        script = transport.Script([
            (0, transport.wire("openai", '{"diary_summary":')),
            (.35, transport.wire("openai", '"Verified maintenance."}')),
            (0, transport.wire("openai", reason="stop")),
            (0, transport.sse({"id": "u", "choices": [], "usage": {
                "prompt_tokens": 11, "completion_tokens": 7}})),
            (0, transport.sse("[DONE]"))])
        self.scripts.put(script)
        with observation_scope(lambda *args: events.append(args)):
            receipt = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "scheduled")
        self.assertTrue(self.body_seen.wait(3))
        deadline = time.monotonic() + 2
        while self.snapshot()["state"] != "receiving_summary" and time.monotonic() < deadline:
            time.sleep(.001)
        during = self.snapshot()
        self.assertEqual(during["state"], "receiving_summary", during)
        self.assertEqual(during["actual_attempts"], 1)
        self.assertEqual(during["attempts_basis"], "sdk_admissions")
        self.assertFalse(during["committed"])
        self.assertTrue(during["history_preserved"])
        self.assertEqual(self.state(), before, "partial JSON published a summary")
        reopened_window = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(reopened_window, during, "query required browser/event reconstruction")
        reopened_window["state"] = "forged"
        self.assertEqual(self.snapshot()["state"], "receiving_summary", "query exposed mutable owner data")
        self.wait_quiescent()
        after = self.snapshot()
        self.assertEqual(after["state"], "compacted", after)
        self.assertTrue(after["committed"])
        self.assertGreater(after["revision"], during["revision"])
        self.assertEqual(after["operation_id"], during["operation_id"])
        self.assertEqual(len(self.state()["summaries"]), 1)
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertEqual(self.llm._metrics["memcore_reported_input_tokens"], 1011)
        self.assertEqual(self.llm._metrics["memcore_reported_output_tokens"], 7)
        self.assertEqual(self.llm._metrics["reported_input_tokens"], 17)
        self.assertEqual(self.llm._metrics["reported_output_tokens"], 9)
        self.llm._notify_input_usage.assert_not_called()
        self.assertEqual(events, [])
        self.assertNotIn("usage", after, "global maintenance counters became scope cost")

    def test_real_auth_failure_reopens_needs_attention_with_original_history(self):
        self.prepare_measured_history()
        before = self.state()
        self.scripts.put(transport.Script(status=401, body={"error": {"message": "private provider body"}}))
        receipt = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "scheduled")
        self.wait_quiescent()
        failed = self.snapshot()
        self.assertEqual(failed["state"], "needs_attention", failed)
        self.assertEqual(failed["actual_attempts"], 1)
        self.assertEqual(failed["last_reason"], "http_error")
        self.assertIsNone(failed["next_attempt_at"])
        self.assertTrue(failed["history_preserved"])
        self.assertFalse(failed["committed"])
        self.assertEqual(self.state(), before)
        self.assertEqual(self.snapshot(), failed)
        self.assertNotIn("private provider body", str(failed))
        self.assertEqual(self.dispatch.call_count, 1)

    def test_namespace_delete_and_late_observer_cannot_recreate_or_report_success(self):
        child = "subagent_snapshot_deleted"
        self.prepare_measured_history(child_id=child)
        script = self.start_stream()
        before = self.snapshot()
        key = (child, child, "")
        epoch = self.manager._namespace_epochs[key]
        observer = self.manager._compaction_phase_observer(key, epoch, RequestBudget.maintenance(1))
        receipt = self.manager.forget_subagent(child)
        self.assertEqual(receipt["status"], "deleting")
        retired = self.snapshot()
        self.assertEqual(retired["state"], "cancelled")
        self.assertGreater(retired["revision"], before["revision"])
        observer("receiving_summary")
        self.wait_quiescent()
        self.assertTrue(script.disconnected.wait(2))
        self.assertEqual(self.manager.forget_subagent(child)["status"], "deleted")
        deleted = self.snapshot()
        observer("validating_summary")
        self.assertEqual(self.snapshot(), deleted)
        self.assertNotIn(key, self.manager._systems)
        self.assertFalse(deleted["committed"])
        self.assertEqual(self.dispatch.call_count, 1)

    def test_read_is_side_effect_free_and_new_operation_route_epoch_reject_late_updates(self):
        unknown = dict(profile_user_id="unknown", session_id="unknown", character_pack_id="unknown")
        with patch.object(self.manager, "_get_system", side_effect=AssertionError("query loaded system")):
            self.assertEqual(self.manager.compaction_recovery_snapshot(**unknown)["state"], "idle")
        self.assertEqual(self.dispatch.call_count, 0)
        key = (self.scope["profile_user_id"], self.scope["session_id"], self.scope["character_pack_id"])
        epoch = self.manager._namespace_epochs[key]
        with self.manager._lock:
            first = self.manager._begin_compaction_observation_locked(self.system)
        old = self.manager._compaction_phase_observer(key, epoch, RequestBudget.maintenance(1))
        with self.manager._lock:
            second = self.manager._begin_compaction_observation_locked(self.system)
        self.assertNotEqual(first, second)
        current = self.snapshot()
        old("needs_attention", last_reason="timeout")
        with self.manager._lock:
            self.manager._finish_compaction_observation_locked(self.system, first, {"status": "compacted"})
        self.assertEqual(self.snapshot(), current)
        self.manager.set_compaction_chat_model_override(**self.scope, chat_model_override="new-model")
        changed = self.snapshot()
        self.assertEqual(changed["state"], "cancelled")
        self.assertGreater(changed["revision"], current["revision"])
        old("receiving_summary")
        self.assertEqual(self.snapshot(), changed)
        self.manager._available = False
        self.assertEqual(self.manager.compaction_recovery_snapshot(**unknown)["state"], "unavailable")
        self.assertEqual(self.dispatch.call_count, 0)


if __name__ == "__main__":
    unittest.main()
