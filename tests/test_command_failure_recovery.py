"""Actual command result -> frozen tool card -> original output, without rerunning."""
from __future__ import annotations

import tempfile
import unittest

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.execution.runs.failure_hint import command_failure_hint
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD
from tests.memcore_historical_projection_fixture import seed_historical_settlement
from tests.test_memcore_retention_anchor_slice import _manager


def result(status="failed", ref="cmd431", name="run_command", output="19 | AssertionError: seed 17"):
    return ToolExecutionResult(tool_type=name, stream_events=[{"type": "capability_execution_result", "status": status}],
        state_updates={"capability_execution": {"status": status, "task_ref": ref, "exit_code": 1,
            "output": output, "output_view": {"output_source": "command_log"}}})


class CommandFailureRecoveryTests(unittest.TestCase):
    def test_only_failed_command_runs_and_no_guessed_error_line(self):
        def hint(r, status="failed"):
            return command_failure_hint(r, status=status, sanitize=str)
        for r in (result("running"), result("execution_unknown"), result(ref="task8"), result(name="web_search")):
            self.assertEqual(hint(r), "")
        self.assertEqual(hint(result(), "success"), "")
        self.assertIn('output_view="tail"', hint(result(output="loading…")))
        self.assertNotIn("log=", hint(result(output="loading…")))
        self.assertNotIn("test-secret", hint(result(output="31 | ValueError: api_key=test-secret")))
        self.assertIn("start_line=18", hint(result(name="read_task_output")))

    def test_original_run_is_recoverable_from_rendered_card(self):
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp, closing(_manager(tmp)) as manager:
            scope = dict(profile_user_id="u1", session_id="s1", character_pack_id="char")
            turn = manager.begin_input_turn({"source_id": "u", "content": "Test the map", "timestamp": 100}, **scope)["turn_id"]
            engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
            engine.memcore_manager = manager
            body = "original-seed-17\n" + "passed\n" * 700 + "19 | AssertionError: seed 17"
            ids, failure = engine._record_memcore_tool_batch(
                items=[({"type": "run_command", TOOL_INVOCATION_ID_FIELD: "call-failed"}, result(), body)],
                **scope, now_ts=101, current_user_source_id="u", memcore_turn_id=turn, recorded_tool_call_ids=set())
            self.assertIsNone(failure)
            manager.build_context_projection(provider_profile="openai", **scope)
            self.assertTrue(manager.complete_input_turn(turn_id=turn, assistant_record={"source_id": "f", "content": "Failed.", "timestamp": 102},
                memory_metadata={}, provider_output_raw="Failed.", provider_profile="openai",
                provider_projection={"role": "assistant", "content": "Failed."}, **scope)["ok"])
            seed_historical_settlement(manager._get_system(**scope), turn_id=turn)
            card = next(p["content"] for p in manager.build_context_projection(provider_profile="openai", **scope)["payloads"] if p.get("role") == "tool")
            for text in ("[compact_reloadable]", "exit_code=1", 'task_ref="cmd431"', "start_line=18", "AssertionError: seed 17", ids[1]):
                self.assertIn(text, card)
            self.assertNotIn("original-seed-17", card)
            self.assertIn(body, manager.open_memory(arguments={"memory_id": ids[1], "view": "content"}, **scope)["text"])
