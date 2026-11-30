"""Outstanding task facts survive final and remain readable behind old cards."""
from __future__ import annotations

import tempfile
import unittest

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.jobs.tools.receipts import _job_accepted_result
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD
from tests.memcore_historical_projection_fixture import seed_historical_settlement
from tests.test_memcore_retention_anchor_slice import _manager


class PendingToolTraceProjectionTests(unittest.TestCase):
    def test_pending_receipts_survive_final_and_historical_projection(self):
        for status in ("running", "queued", "paused", "accepted"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                manager = _manager(tmp)
                try:
                    coordinates = dict(profile_user_id="u1", session_id="s1", character_pack_id="char")
                    opened = manager.begin_input_turn(
                        {"source_id": "user-1", "content": "Run a task", "timestamp": 100}, **coordinates)
                    turn_id = opened["turn_id"]
                    engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
                    engine.memcore_manager = manager
                    body = 'task_ref=task1; status=' + status + '\n' + 'log-evidence|' * 200
                    result = (ToolExecutionResult(tool_type="run_command", stream_events=[
                        {"type": "capability_execution_result", "status": "running"}]) if status == "running"
                        else _job_accepted_result("run_command", job_id="job-test", task_ref="task1",
                            duplicate=False, job_status="succeeded" if status == "accepted" else status))
                    sources, failure = engine._record_memcore_tool_batch(
                        items=[({"type": "run_command", TOOL_INVOCATION_ID_FIELD: "call-task"}, result, body)],
                        **coordinates, now_ts=101, current_user_source_id="user-1", memcore_turn_id=turn_id,
                        recorded_tool_call_ids=set())
                    self.assertIsNone(failure)
                    self.assertEqual(len(sources), 2)
                    stored = manager._store.get_record_by_source_id(sources[1])
                    self.assertEqual(stored["trace_metadata"]["status"], "accepted")
                    manager.build_context_projection(provider_profile="openai", **coordinates)
                    completed = manager.complete_input_turn(turn_id=turn_id,
                        assistant_record={"source_id": "final-1", "content": "Still pending.", "timestamp": 102},
                        memory_metadata={}, provider_output_raw="Still pending.", provider_profile="openai",
                        provider_projection={"role": "assistant", "content": "Still pending."}, **coordinates)
                    self.assertTrue(completed["ok"], completed)
                    full = manager.build_context_projection(provider_profile="openai", **coordinates)
                    full_tool = next(p for p in full["payloads"] if p.get("role") == "tool")
                    self.assertIn(body, full_tool["content"])
                    self.assertNotIn("[compact_reloadable]", full_tool["content"])

                    seed_historical_settlement(manager._get_system(**coordinates), turn_id=turn_id)
                    projection = manager.build_context_projection(provider_profile="openai", **coordinates)
                    payload = next(p for p in projection["payloads"] if p.get("role") == "tool")
                    card = payload["content"]
                    self.assertIn("[compact_reloadable]", card)
                    self.assertIn("status: accepted", card)
                    self.assertNotIn("status: success", card)
                    self.assertIn(sources[1], card)
                    self.assertEqual(payload["tool_call_id"], "call-task")
                    # The historical card never replaces the raw source or invents task coordinates.
                    raw = manager._store.get_record_by_source_id(sources[1])
                    self.assertIn("task_ref=task1", str(raw))
                    self.assertIn(body, raw["semantic_text"])
                    reload = manager.open_memory(
                        arguments={"memory_id": sources[1], "view": "content"}, **coordinates)
                    self.assertTrue(reload["ok"], reload)
                    self.assertIn(body, reload["text"])
                    again = manager.build_context_projection(provider_profile="openai", **coordinates)
                    self.assertEqual(payload, next(p for p in again["payloads"] if p.get("role") == "tool"))
                finally:
                    manager.close()


if __name__ == "__main__":
    unittest.main()
