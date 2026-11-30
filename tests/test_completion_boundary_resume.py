"""Completion presentation retries using real temporary MemCore and request receipts."""
from __future__ import annotations

import unittest
import threading
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.completions.collection import (
    _append_completion_evidence, completion_boundary_source_id, completion_boundary_job_id,
)
from companion_v01.jobs.results import completion_result
from companion_v01.agent.controls.cancellation import cancellation_scope
from tests import test_tool_completion_restart as fixtures


class CompletionBoundaryResumeTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ToolCompletionRestartTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def presentation(self, job):
        f = self.f
        engine = f.build_engine()
        turn = SimpleNamespace(
            identity=SimpleNamespace(**f.scope),
            memory=SimpleNamespace(turn_id=f.turn_id, source_id=f.source_id),
            prompt=SimpleNamespace(exclude_source_ids=[], execution_target=SimpleNamespace(protocol=f.profile)),
            request=SimpleNamespace(now_ts=104),
        )
        state = SimpleNamespace(tool_results=[], tool_events=[], tool_history_turns=[],
                                tool_turns=[], recent_raw_for_turn=[])
        result = completion_result(job, store=f.store)
        return engine, turn, state, [(job, result)]

    def advance_turn(self):
        f = self.f
        receipt = f.manager.abort_input_turn(turn_id=f.turn_id, reason="fixture_provider_failed", **f.scope)
        self.assertTrue(receipt["ok"], receipt)
        f.source_id = "resumed-completion-input"
        receipt = f.manager.begin_input_turn(
            {"source_id": f.source_id, "content": "continue completion", "timestamp": 104}, **f.scope)
        self.assertTrue(receipt["ok"], receipt)
        f.turn_id = receipt["turn_id"]

    def test_legacy_failed_attempt_can_present_again_in_idle_turn_and_only_response_consumes(self):
        f = self.f
        job, _ = f.managed_result()
        old_id = job.completion_event_id + ":boundary"
        receipt = f.manager.append_standalone_event(
            {"event_type": "task.work.completed", "source": "host.jobs", "fields": {"result": job.result_summary}},
            source_id=old_id, turn_id=f.turn_id, timestamp=102, **f.scope)
        self.assertTrue(receipt["ok"], receipt)
        f.freeze_before_restart()
        f.restart()
        f.run_restored(failure=True)
        f.assert_unread(job)
        self.assertTrue(f.runner.wait_idle(lane="host-job-completions", timeout=3))
        failed_delivery_receipt = f.store.get(job.job_id, owner=f.owner).delivery_receipt
        self.assertTrue(failed_delivery_receipt)
        self.advance_turn()
        new_id = completion_boundary_source_id(job.completion_event_id, f.turn_id)
        _append_completion_evidence(*self.presentation(job))
        f.assert_unread(job)
        self.assertIsNotNone(f.manager._store.get_record_by_source_id(old_id))
        self.assertIsNotNone(f.manager._store.get_record_by_source_id(new_id))
        f.freeze_before_restart()
        f.restart()
        f.run_restored(before_reply=lambda: f.assert_unread(job))
        saved = f.store.get(job.job_id, owner=f.owner)
        self.assertEqual(saved.model_consumed_by, f.turn_id)
        self.assertEqual(saved.completion_status, "delivered")
        # Model consumption must not erase the idle publisher's independent
        # failed-admission evidence; drain it before snapshotting the receipt.
        self.assertEqual(saved.delivery_receipt, failed_delivery_receipt)

    def test_successful_same_turn_reentry_does_not_duplicate_projection_or_delivery_events(self):
        job, _ = self.f.managed_result()
        args = self.presentation(job)
        _append_completion_evidence(*args)
        counts = (len(args[2].tool_results), len(args[2].tool_history_turns), len(args[2].tool_events))
        _append_completion_evidence(*args)
        self.assertEqual(counts, (len(args[2].tool_results), len(args[2].tool_history_turns), len(args[2].tool_events)))
        self.f.assert_unread(job)

    def test_projection_failure_reentry_reuses_exact_persisted_event(self):
        f = self.f
        job, _ = f.managed_result()
        args = self.presentation(job)
        with patch.object(args[0], "_append_tool_history_batch", return_value={"ok": False}):
            with self.assertRaisesRegex(RuntimeError, "completion_projection_failed"):
                _append_completion_evidence(*args)
        self.assertEqual(args[2].tool_results, [])
        self.assertEqual(args[1].prompt.exclude_source_ids, [])
        f.assert_unread(job)
        _append_completion_evidence(*args)
        self.assertEqual(len(args[2].tool_results), 1)
        f.freeze_before_restart()
        f.restart()
        f.run_restored()
        f.assert_consumed(job)

    def test_new_boundary_recovers_from_prior_turn_history(self):
        f = self.f
        job, _ = f.managed_result()
        _append_completion_evidence(*self.presentation(job))
        f.freeze_before_restart()
        receipt = f.manager.complete_input_turn(turn_id=f.turn_id,
            assistant_record={"source_id": "boundary-prior-final", "content": "prior reply", "timestamp": 103},
            memory_metadata={}, provider_output_raw='{"speech":"prior reply"}',
            provider_profile=f.profile, provider_projection={"role": "assistant", "content": "prior reply"}, **f.scope)
        self.assertTrue(receipt["ok"], receipt)
        f.source_id = "boundary-next-input"
        opened = f.manager.begin_input_turn(
            {"source_id": f.source_id, "content": "continue", "timestamp": 104}, **f.scope)
        self.assertTrue(opened["ok"], opened)
        f.turn_id = opened["turn_id"]
        f.restart()
        f.run_restored()
        f.assert_consumed(job)

    def test_new_boundary_omitted_from_actual_request_does_not_consume(self):
        f = self.f
        job, _ = f.managed_result()
        _append_completion_evidence(*self.presentation(job))
        f.freeze_before_restart()
        f.restart()
        f.run_restored(omit_results=True)
        f.assert_unread(job)

    def test_new_boundary_failed_response_does_not_consume(self):
        f = self.f
        job, _ = f.managed_result()
        _append_completion_evidence(*self.presentation(job))
        f.freeze_before_restart()
        f.restart()
        f.run_restored(failure=True)
        f.assert_unread(job)

    def test_new_boundary_cancelled_request_does_not_consume(self):
        f = self.f
        job, _ = f.managed_result()
        _append_completion_evidence(*self.presentation(job))
        f.freeze_before_restart()
        f.restart()
        cancelled = threading.Event()
        with cancellation_scope(cancelled.is_set):
            f.run_restored(cancelled=cancelled)
        self.assertTrue(cancelled.is_set())
        f.assert_unread(job)

    def test_partial_batch_write_failure_reentry_keeps_each_result_once(self):
        f = self.f
        first, _ = f.managed_result(1)
        second, _ = f.managed_result(2)
        engine, turn, state, evidence = self.presentation(first)
        evidence.append((second, completion_result(second, store=f.store)))
        append = f.manager.append_completion_boundary_event

        def fail_second(event, **kwargs):
            if event["fields"]["job_id"] == second.job_id:
                return {"ok": False, "reason": "fixture_write_failed"}
            return append(event, **kwargs)

        with patch.object(f.manager, "append_completion_boundary_event", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "completion_trace_not_saved:fixture_write_failed"):
                _append_completion_evidence(engine, turn, state, evidence)
        self.assertEqual(state.tool_results, [])
        self.assertEqual(turn.prompt.exclude_source_ids, [])
        _append_completion_evidence(engine, turn, state, evidence)
        self.assertEqual(len(state.tool_results), 2)
        f.assert_unread(first)
        f.assert_unread(second)

    def test_late_completion_body_is_bounded_before_agent_message_validation(self):
        from companion_v01.agent.completions.dispatch import _resume_body
        from companion_v01.conversation.agent_messages import (
            AgentMessageRequest,
            AgentMessageScope,
            normalize_request,
        )

        long_job = SimpleNamespace(job_id="job_fixture_long", result_summary="结果" * 20_000, last_error="")
        body = _resume_body(long_job)
        self.assertLess(len(body), 24_000)
        self.assertIn("job_fixture_long", body)
        self.assertIn("read_task_output", body)
        self.assertIsNotNone(normalize_request(AgentMessageRequest(
            message_id="msg_fixture_long", sender="host", sender_id="host.jobs",
            recipient="subagent", recipient_agent_id="subagent_fixture", body=body,
            scope=AgentMessageScope(profile_user_id="master", session_id="master"),
        ))[0])
        self.assertEqual(_resume_body(SimpleNamespace(
            job_id="job_fixture_short", result_summary="short answer", last_error="")), "short answer")
        self.assertEqual(_resume_body(SimpleNamespace(
            job_id="job_fixture_failed", result_summary="", last_error="fixture failed")), "fixture failed")

    def test_receipt_text_match_tolerates_projection_masking(self):
        from companion_v01.agent.completions.request_receipts import _receipt_text_matches

        literal = "sk-" + "a1b2c3d4e5f6" * 2
        host_text = "输出：api_key = '" + literal + "'"
        masked = "输出：api_key = '[secret value omitted]'"
        self.assertTrue(_receipt_text_matches(host_text, host_text))
        self.assertTrue(_receipt_text_matches(masked, host_text))
        self.assertFalse(_receipt_text_matches("输出：api_key = 'other'", host_text))

    def test_boundary_parser_accepts_only_exact_new_or_legacy_host_formats(self):
        job, _ = self.f.managed_result()
        legacy = job.completion_event_id + ":boundary"
        new = completion_boundary_source_id(job.completion_event_id, "turn:example-1")
        self.assertEqual(completion_boundary_job_id(legacy), job.job_id)
        self.assertEqual(completion_boundary_job_id(new), job.job_id)
        for invalid in (legacy + ":", legacy + "not-boundary", "quoted " + new, new + "\n", "job-completed:job_fake:boundary"):
            with self.subTest(source=invalid):
                self.assertEqual(completion_boundary_job_id(invalid), "")
        self.f.assert_unread(job)


if __name__ == "__main__":
    unittest.main()
