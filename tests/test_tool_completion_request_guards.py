"""Independent integration guards around the restarted-request receipt path."""
from __future__ import annotations

import threading
import unittest

from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.agent.controls.cancellation import cancellation_scope
from tests import test_tool_completion_restart as fixtures


class RestartedCompletionRequestGuardTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ToolCompletionRestartTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def restored_result(self):
        fixture = self.fixture
        job, result = fixture.managed_result()
        fixture.record_result(job, result)
        fixture.freeze_before_restart()
        fixture.restart()
        return job

    def plugin_result_after_restart(self, *, mode):
        from akane_plugin.results import Result
        fixture = self.fixture
        job, result = fixture.managed_result(capability_result=Result(
            value={"artifact": "fixture.png"}, followup="none"))
        fixture.record_result(job, result)
        fixture.freeze_before_restart()
        fixture.restart()
        fixture.run_restored(mode=mode)
        self.assertTrue(fixture.requests, "the restored result must reach the model transport")
        fixture.assert_consumed(job)

    def test_plugin_result_followup_reaches_sync_model_after_restart(self):
        self.plugin_result_after_restart(mode="sync")

    def test_plugin_result_followup_reaches_streaming_model_after_restart(self):
        self.plugin_result_after_restart(mode="stream")

    def test_provider_failure_does_not_consume_restored_result(self):
        job = self.restored_result()
        fixture = self.fixture
        fixture.run_restored(failure=True)
        fixture.assert_unread(job)
        self.assertGreaterEqual(len(fixture.requests), 1)

    def test_cancelled_request_does_not_consume_restored_result(self):
        job = self.restored_result()
        stopped = threading.Event()
        with cancellation_scope(stopped.is_set):
            try:
                self.fixture.run_restored(cancelled=stopped)
            except ModelRequestCancelled:
                pass
        self.fixture.assert_unread(job)
        self.assertTrue(stopped.is_set())

    def test_omitted_result_is_not_acknowledged_from_context_alone(self):
        job = self.restored_result()
        self.fixture.run_restored(omit_results=True)
        self.fixture.assert_unread(job)

    def test_only_the_result_in_the_request_is_consumed_other_notice_survives(self):
        fixture = self.fixture
        observed, result = fixture.managed_result(1)
        unseen, _ = fixture.managed_result(2)
        fixture.record_result(observed, result)
        fixture.freeze_before_restart()
        fixture.restart()
        fixture.run_restored()
        fixture.assert_consumed(observed)
        fixture.assert_unread(unseen)
        self.assertEqual(fixture.runtime.recover(), 1)
        self.assertTrue(fixture.runner.wait_idle(lane="host-job-completions", timeout=3))
        self.assertEqual([job.job_id for job in fixture.published], [unseen.job_id])

    def test_request_content_without_owned_projection_cannot_restore_receipt(self):
        from companion_v01.agent.completions.request_receipts import request_completion_jobs
        job = self.restored_result()
        fixture = self.fixture
        engine = fixture.build_engine()
        projection = fixture.projection(engine)
        work = fixture.runtime.completion_work.begin(owner=fixture.owner, character_pack_id="fixture",
            channel="qq_text", turn_id=fixture.turn_id, request_bound=True)
        self.addCleanup(fixture.runtime.completion_work.close, work)
        request = {"history_messages": [message["payload"] for message in projection["current_turn_messages"]]}
        self.assertEqual(request_completion_jobs(engine, work, {}, request), [])
        work.observe_request([])
        work.commit()
        fixture.assert_unread(job)

    def test_running_query_does_not_consume_a_job_that_finished_later(self):
        from companion_v01.tools.contracts import ToolExecutionResult
        fixture = self.fixture
        job, _ = fixture.managed_result()
        query_result = ToolExecutionResult(tool_type="read_task_output",
            followup_context=f"job_id={job.job_id}; tool=project_inspect; status=running\nstill working")
        fixture.record_result(job, query_result, name="read_task_output", call_id="running-status-query",
                              arguments={"run_id": job.job_id})
        fixture.freeze_before_restart()
        fixture.restart()
        fixture.run_restored()
        fixture.assert_unread(job)

    def test_generic_running_query_remains_unread(self):
        from companion_v01.tools.contracts import ToolExecutionResult
        fixture = self.fixture
        job, _ = fixture.managed_result()
        query_result = ToolExecutionResult(tool_type="read_task_output",
            followup_context=f"job_id={job.job_id}; tool=project_inspect; status=running\nstill working")
        fixture.record_result(job, query_result, name="capability_invoke", call_id="wrapped-running-query",
            arguments={"capability_id": "read_task_output", "arguments": {"run_id": job.job_id}})
        fixture.freeze_before_restart()
        fixture.restart()
        fixture.run_restored()
        fixture.assert_unread(job)

    def test_invalid_generic_arguments_do_not_resolve_a_job(self):
        fixture = self.fixture
        job, result = fixture.managed_result()
        fixture.record_result(job, result, name="capability_invoke",
            arguments={"capability_id": "project_inspect", "arguments": "invalid"})
        fixture.freeze_before_restart()
        fixture.restart()
        fixture.run_restored()
        fixture.assert_unread(job)


if __name__ == "__main__":
    unittest.main()
