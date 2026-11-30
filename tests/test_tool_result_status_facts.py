"""Tool outcome consumers use execution facts, never strings in command output."""

from __future__ import annotations

import unittest

from akane_plugin import CapabilityResult
from companion_v01.engine_services.tool_hooks import ToolHooksMixin
from companion_v01.engine_services.tool_trace import ToolTraceMixin
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.handlers.qq_onebot import OneBotActionToolHandler


class ToolResultStatusFactsTests(unittest.TestCase):
    def setUp(self):
        self.trace = ToolTraceMixin()

    def test_successful_source_read_containing_error_tag_is_success(self):
        result = ToolExecutionResult(
            tool_type="run_command",
            followup_context='if "<tool_use_error>" in feedback:\n    return True\n[exit code: 0]',
            stream_events=[{"type": "capability_execution_result", "status": "completed"}],
        )
        self.assertFalse(self.trace._tool_result_is_error(result))
        self.assertEqual(self.trace._tool_result_trace_status(result), "success")
        self.assertEqual(ToolHooksMixin._tool_hook_result_status(result), ("succeeded", ""))

    def test_structured_terminal_states_survive_without_error_words(self):
        for status in ("failed", "timed_out", "execution_unknown", "cancelled", "approval_required"):
            with self.subTest(status=status):
                result = ToolExecutionResult(
                    tool_type="run_command", followup_context="command receipt",
                    stream_events=[{"type": "capability_execution_result", "status": status, "reason": "fixture"}],
                )
                self.assertEqual(self.trace._tool_result_trace_status(result), status)
                self.assertNotEqual(ToolHooksMixin._tool_hook_result_status(result)[0], "succeeded")

    def test_business_failure_is_not_dependent_on_rendered_preview(self):
        result = ToolExecutionResult(
            tool_type="plugin.lookup", followup_context="partial preview",
            capability_result=CapabilityResult(is_error=True, status="error", reason="provider_rate_limited"),
        )
        self.assertEqual(self.trace._tool_result_trace_status(result), "error")
        self.assertEqual(ToolHooksMixin._tool_hook_result_status(result), ("failed", "provider_rate_limited"))

    def test_canonical_outcome_keeps_real_state_without_public_events(self):
        for status in ("failed", "timed_out", "execution_unknown", "cancelled", "approval_required"):
            with self.subTest(status=status):
                result = ToolExecutionResult(tool_type="plugin.exec", capability_result=CapabilityResult(
                    is_error=True, status=status, reason="fixture"))
                self.assertEqual(self.trace._tool_result_trace_status(result), status)
                self.assertEqual(ToolHooksMixin._tool_hook_result_status(result), (status, "fixture"))

    def test_failure_event_type_is_still_failure_with_nonterminal_detail_status(self):
        result = ToolExecutionResult(
            tool_type="read_task_output", followup_context="task not found",
            stream_events=[{"type": "tool_execution_failed", "status": "unknown", "reason": "host_job_not_found"}],
        )
        self.assertEqual(self.trace._tool_result_trace_status(result), "error")
        self.assertEqual(ToolHooksMixin._tool_hook_result_status(result), ("failed", "host_job_not_found"))

    def test_onebot_failure_declares_outcome_at_producer(self):
        handler = OneBotActionToolHandler.__new__(OneBotActionToolHandler)
        result = handler._result({"ok": False, "status": "failed", "action": "send_msg", "reason": "onebot_unreachable"})
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(result.stream_events, [])
        self.assertTrue(self.trace._tool_result_is_error(result))
        self.assertEqual(ToolHooksMixin._tool_hook_result_status(result), ("failed", "onebot_unreachable"))

    def test_outstanding_execution_snapshot_is_not_transport_success(self):
        for status in ("running", "queued", "paused", "cancelling", "pending"):
            with self.subTest(status=status):
                result = ToolExecutionResult(tool_type="run_command", stream_events=[
                    {"type": "capability_execution_result", "status": status}])
                self.assertEqual(self.trace._tool_result_trace_status(result), "accepted")
                self.assertFalse(self.trace._tool_result_is_error(result))

    def test_admission_is_not_terminal_result_even_if_job_has_finished(self):
        from companion_v01.jobs.tools.receipts import _job_accepted_result
        for status in ("queued", "running", "paused", "succeeded", "failed", "cancelled"):
            with self.subTest(status=status):
                result = _job_accepted_result("project_inspect", job_id="job-test", duplicate=False,
                                              job_status=status, task_ref="task1")
                self.assertEqual(self.trace._tool_result_trace_status(result), "accepted")

    def test_pending_state_never_masks_failure(self):
        result = ToolExecutionResult(tool_type="run_command", stream_events=[
            {"type": "capability_execution_result", "status": "running"},
            {"type": "tool_execution_failed", "status": "unknown"}])
        self.assertEqual(self.trace._tool_result_trace_status(result), "error")

    def test_untrusted_body_or_unrelated_event_does_not_invent_pending_state(self):
        result = ToolExecutionResult(tool_type="project_inspect", followup_context="status: running",
                                     stream_events=[{"type": "source_preview", "status": "running"}])
        self.assertEqual(self.trace._tool_result_trace_status(result), "success")

    def test_canonical_pending_outcome_without_public_events(self):
        result = ToolExecutionResult(tool_type="plugin.exec", capability_result=CapabilityResult(
            status="running", is_error=False))
        self.assertEqual(self.trace._tool_result_trace_status(result), "accepted")


if __name__ == "__main__":
    unittest.main()
