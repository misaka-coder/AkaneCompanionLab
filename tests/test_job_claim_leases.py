from __future__ import annotations

import gc
import tempfile
import threading
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.leases import JobClaimLease
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.jobs.workflows.assets import WorkflowJobAssetStore
from companion_v01.jobs.workflows.runtime import HostWorkflowJobRuntime
from companion_v01.tools.contracts import ToolExecutionResult
from tests import test_host_execution_jobs as execution_fixtures


class JobClaimLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.store = HostJobStore(Path(self.temp.name) / "jobs.db", clock=lambda: self.now)
        self.owner = HostJobOwner("profile", "session")

    def create(self, source="lease-test"):
        return self.store.create(owner=self.owner, capability_source=source,
            capability_id="test", payload={}, idempotency_key=str(self.now),
            argument_fingerprint="test", completion_mode="silent")

    def lease(self, seconds=900):
        created = self.create()
        claimed = self.store.claim(created["job_id"], worker_id="test", lease_seconds=seconds)
        lease = JobClaimLease(self.store, claimed["job"], claimed["claim_token"], lease_seconds=seconds)
        self.addCleanup(lease.close)
        return lease

    def test_renewal_keeps_work_live_across_original_lease_with_unrelated_claim(self):
        for seconds in (300, 900, 3600):
            with self.subTest(seconds=seconds):
                lease = self.lease(seconds)
                self.now += seconds - 1
                self.assertTrue(lease.renew())
                self.now += 2
                unrelated = self.create("unrelated")
                self.assertTrue(self.store.claim(unrelated["job_id"], worker_id="other")["ok"])
                self.assertEqual(self.store.get(lease.job.job_id, owner=self.owner).status, "running")
                self.assertTrue(self.store.succeed(lease.job.job_id, claim_token=lease.claim_token)["ok"])

    def test_cancel_request_keeps_lease_until_real_provider_terminal(self):
        lease = self.lease()
        self.store.request_cancel(lease.job.job_id, owner=self.owner)
        self.now += 899
        self.assertTrue(lease.renew())
        current = self.store.get(lease.job.job_id, owner=self.owner)
        self.assertEqual((current.status, current.control_state), ("running", "stopping"))
        self.assertTrue(self.store.confirm_cancelled(current.job_id, claim_token=lease.claim_token)["ok"])
        self.assertFalse(lease.renew())
        self.assertFalse(lease.lost)

    def test_expired_claim_is_not_reclaimed_or_replayed_by_guard(self):
        lease = self.lease()
        self.now += 901
        self.assertFalse(lease.renew())
        self.assertTrue(lease.lost)
        with self.assertRaisesRegex(RuntimeError, "host_job_claim_not_owned"):
            lease.raise_if_lost()
        unrelated = self.create("unrelated")
        self.store.claim(unrelated["job_id"], worker_id="other")
        current = self.store.get(lease.job.job_id, owner=self.owner)
        self.assertEqual((current.status, current.recovery_state), ("failed", "unknown"))
        self.assertFalse(self.store.succeed(current.job_id, claim_token=lease.claim_token)["ok"])

    def test_transient_exception_does_not_prove_loss_or_leak_exception_text(self):
        lease = self.lease()
        with patch.object(self.store, "renew_claim", side_effect=RuntimeError("secret-no-log")), \
                self.assertLogs("akane.host_job_leases", level="WARNING") as logs:
            self.assertFalse(lease.renew())
        self.assertFalse(lease.lost)
        self.assertNotIn("secret-no-log", "".join(logs.output))
        self.assertEqual(lease.reason, "host_job_lease_renewal_failed")
        self.assertTrue(lease.renew())
        self.assertEqual(lease.reason, "")

    def test_thread_retries_after_transient_store_error(self):
        lease = self.lease()
        lease.interval_seconds = 0.01
        retried = threading.Event()
        original = self.store.renew_claim
        count = 0
        def renew(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                raise RuntimeError("transient_database_busy")
            result = original(*args, **kwargs)
            retried.set()
            return result
        with patch.object(self.store, "renew_claim", side_effect=renew), \
                self.assertLogs("akane.host_job_leases", level="WARNING"):
            lease.start()
            try:
                self.assertTrue(retried.wait(2))
                self.assertFalse(lease.lost)
            finally:
                lease.close()

    def test_recovery_unknown_swept_before_heartbeat_still_fences_worker(self):
        lease = self.lease()
        self.now += 901
        unrelated = self.create("unrelated")
        self.store.claim(unrelated["job_id"], worker_id="other")
        self.assertFalse(lease.renew())
        self.assertTrue(lease.lost)
        self.assertEqual(lease.reason, "host_job_claim_not_owned")

    def test_expired_renewal_persists_unknown_without_unrelated_admission(self):
        lease = self.lease()
        self.now += 901
        self.assertFalse(lease.renew())
        for _ in range(2):
            current = self.store.get(lease.job.job_id, owner=self.owner)
            self.assertEqual((current.status, current.recovery_state), ("failed", "unknown"))
            self.assertEqual(current.recovery_reason, "lease_expired_outcome_unknown")
            self.assertEqual(current.attempts, 1)

    def test_expiry_fence_is_exact_token_and_does_not_sweep_other_jobs(self):
        lease = self.lease()
        other = self.create("other")
        self.store.claim(other["job_id"], worker_id="other", lease_seconds=900)
        self.now += 901
        self.assertFalse(self.store.renew_claim(lease.job.job_id, claim_token="wrong-token"))
        self.assertEqual(self.store.get(lease.job.job_id, owner=self.owner).status, "running")
        self.assertFalse(lease.renew())
        self.assertEqual(self.store.get(lease.job.job_id, owner=self.owner).recovery_state, "unknown")
        self.assertEqual(self.store.get(other["job_id"], owner=self.owner).status, "running")

    def test_unknown_fence_error_rolls_back_and_is_retried_not_reported_as_loss(self):
        lease = self.lease()
        self.now += 901
        original = self.store._fail_lost_claims
        def write_then_fail(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("simulated_commit_failure")
        with patch.object(self.store, "_fail_lost_claims", side_effect=write_then_fail), \
                self.assertLogs("akane.host_job_leases", level="WARNING"):
            self.assertFalse(lease.renew())
        current = self.store.get(lease.job.job_id, owner=self.owner)
        self.assertFalse(lease.lost)
        self.assertEqual((current.status, current.claim_token), ("running", lease.claim_token))
        self.assertFalse(lease.renew())
        self.assertTrue(lease.lost)
        self.assertEqual(self.store.get(lease.job.job_id, owner=self.owner).recovery_state, "unknown")

    def test_rejected_renewal_remains_loss_when_followup_read_fails(self):
        lease = self.lease()
        with patch.object(self.store, "renew_claim", return_value=False), \
                patch.object(self.store, "get", side_effect=RuntimeError("unreadable")), \
                self.assertLogs("akane.host_job_leases", level="WARNING"):
            self.assertFalse(lease.renew())
        self.assertTrue(lease.lost)
        self.assertEqual(lease.reason, "host_job_claim_not_owned")

    def test_close_waits_for_inflight_store_io(self):
        lease = self.lease()
        lease.interval_seconds = 0.01
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        original = self.store.renew_claim
        def renew(*args, **kwargs):
            entered.set()
            release.wait(3)
            return original(*args, **kwargs)
        def close():
            lease.close()
            closed.set()
        closer = threading.Thread(target=close)
        with patch.object(self.store, "renew_claim", side_effect=renew):
            lease.start()
            try:
                self.assertTrue(entered.wait(2))
                closer.start()
                self.assertFalse(closed.wait(0.05))
            finally:
                release.set()
                if closer.ident is not None:
                    closer.join(3)
                lease.close()
        self.assertTrue(closed.is_set())
        self.assertFalse(lease._thread.is_alive())

    def test_failed_thread_start_is_safe_to_close(self):
        lease = self.lease()
        with patch("companion_v01.jobs.leases.threading.Thread.start", side_effect=RuntimeError("no_thread")):
            with self.assertRaisesRegex(RuntimeError, "no_thread"):
                lease.start()
        lease.close()

    def test_close_stops_thread_and_no_further_renewal(self):
        lease = self.lease()
        lease.interval_seconds = 0.01
        renewed = threading.Event()
        original = self.store.renew_claim
        def renew(*args, **kwargs):
            value = original(*args, **kwargs)
            renewed.set()
            return value
        with patch.object(self.store, "renew_claim", side_effect=renew) as call:
            lease.start()
            self.assertTrue(renewed.wait(2))
            lease.close()
            count = call.call_count
            self.assertFalse(lease._thread.is_alive())
            self.assertFalse(lease.renew())
            self.assertEqual(call.call_count, count)

    def test_daemon_does_not_keep_abandoned_runtime_lease_alive(self):
        lease = self.lease()
        # addCleanup holds a bound method in other tests; deliberately remove it.
        self._cleanups.pop()
        lease.start()
        thread = lease._thread
        reference = weakref.ref(lease)
        del lease
        gc.collect()
        thread.join(1)
        self.assertIsNone(reference())
        self.assertFalse(thread.is_alive())

    def test_worker_tool_uses_shared_guard_and_closes_on_result(self):
        created = self.create("tool")
        runtime = HostToolJobRuntime(engine=SimpleNamespace(
            _tool_hook_result_status=lambda _result: ("succeeded", "")), store=self.store,
            background_tasks=None)
        leases = []
        def guard(*args, **kwargs):
            lease = JobClaimLease(*args, **kwargs)
            leases.append(lease)
            return lease
        def execute(_job):
            self.now += 3599
            self.assertTrue(leases[0].renew())
            self.now += 2
            other = self.create("unrelated")
            self.store.claim(other["job_id"], worker_id="other")
            return ToolExecutionResult(tool_type="test", followup_context="done")
        with patch("companion_v01.jobs.tools.execution.JobClaimLease", side_effect=guard), \
                patch.object(runtime, "_execute", side_effect=execute):
            runtime._run(created["job_id"])
        self.assertEqual(self.store.get(created["job_id"], owner=self.owner).status, "succeeded")
        self.assertEqual(len(leases), 1)
        self.assertFalse(leases[0]._thread.is_alive())

    def test_workflow_uses_shared_guard_and_closes_on_result(self):
        created = self.create("workflow")
        leases = []
        def guard(*args, **kwargs):
            lease = JobClaimLease(*args, **kwargs)
            leases.append(lease)
            return lease
        def execute(_request):
            self.now += 3599
            self.assertTrue(leases[0].renew())
            self.now += 2
            other = self.create("unrelated")
            self.store.claim(other["job_id"], worker_id="other")
            return {"ok": True, "outputs": []}
        runtime = HostWorkflowJobRuntime(store=self.store,
            asset_store=WorkflowJobAssetStore(Path(self.temp.name) / "assets"),
            workflow_runner=SimpleNamespace(execute_workflow=execute), background_tasks=None,
            executor_broker=ExecutorBroker(None))
        with patch("companion_v01.jobs.workflows.runtime.JobClaimLease", side_effect=guard):
            runtime._run(created["job_id"])
        self.assertEqual(self.store.get(created["job_id"], owner=self.owner).status, "succeeded")
        self.assertEqual(len(leases), 1)
        self.assertFalse(leases[0]._thread.is_alive())


    def test_completed_worker_with_expired_claim_is_unknown_without_another_task(self):
        created = self.create("tool")
        runtime = HostToolJobRuntime(engine=SimpleNamespace(
            _tool_hook_result_status=lambda _result: ("succeeded", "")), store=self.store,
            background_tasks=None)
        leases = []
        def guard(*args, **kwargs):
            lease = JobClaimLease(*args, **kwargs)
            leases.append(lease)
            return lease
        def execute(_job):
            self.now += 3601
            self.assertFalse(leases[0].renew())
            return ToolExecutionResult(tool_type="test", followup_context="outcome_after_expiry")
        with patch("companion_v01.jobs.tools.execution.JobClaimLease", side_effect=guard), \
                patch.object(runtime, "_execute", side_effect=execute), \
                self.assertLogs("akane.host_tool_jobs", level="ERROR"):
            runtime._run(created["job_id"])
        current = self.store.get(created["job_id"], owner=self.owner)
        self.assertEqual((current.status, current.recovery_state), ("failed", "unknown"))
        self.assertNotEqual(current.completion_status, "waiting")

    def test_tool_persists_real_success_after_transient_renewal_error(self):
        created = self.create("tool")
        runtime = HostToolJobRuntime(engine=SimpleNamespace(
            _tool_hook_result_status=lambda _result: ("succeeded", "")), store=self.store,
            background_tasks=None)
        leases = []
        def guard(*args, **kwargs):
            lease = JobClaimLease(*args, **kwargs)
            leases.append(lease)
            return lease
        def execute(_job):
            with patch.object(self.store, "renew_claim", side_effect=RuntimeError("transient_database_busy")), \
                    self.assertLogs("akane.host_job_leases", level="WARNING"):
                self.assertFalse(leases[0].renew())
            return ToolExecutionResult(tool_type="test", followup_context="real_success")
        with patch("companion_v01.jobs.tools.execution.JobClaimLease", side_effect=guard), \
                patch.object(runtime, "_execute", side_effect=execute):
            runtime._run(created["job_id"])
        self.assertEqual(self.store.get(created["job_id"], owner=self.owner).status, "succeeded")
        self.assertFalse(leases[0].lost)


class ExecutionLeaseTests(unittest.TestCase):
    setUp = execution_fixtures.HostExecutionJobRuntimeTests.setUp
    _begin = execution_fixtures.HostExecutionJobRuntimeTests._begin
    _terminal = execution_fixtures.HostExecutionJobRuntimeTests._terminal

    def test_command_renewal_prevents_expiry_and_stops_after_terminal(self):
        now = [1000.0]
        self.store._clock = lambda: now[0]
        run_id = "lease-command"
        started = self._begin(run_id)
        tracked = self.runtime._runs[run_id]
        lease = tracked.lease
        self.addCleanup(lease.close)
        self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")
        now[0] += 899
        self.assertTrue(lease.renew())
        now[0] += 2
        other = self.store.create(owner=self.job_owner, capability_source="other", capability_id="test",
            idempotency_key="other", argument_fingerprint="other", payload={})
        self.assertTrue(self.store.claim(other["job_id"], worker_id="other")["ok"])
        self.runtime.observe_terminal(self._terminal(run_id))
        self.assertEqual(self.store.get(started["job_id"], owner=self.job_owner).status, "succeeded")
        self.assertFalse(lease._thread.is_alive())

    def test_rejected_command_settlement_is_not_reported_as_silent_success(self):
        run_id = "stale-command"
        self._begin(run_id)
        self.store.recover_abandoned_claims()
        with self.assertLogs("akane.host_execution_jobs", level="WARNING"):
            result = self.runtime.observe_start(run_id, status="completed", exit_code=0, reason="")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "host_job_claim_not_owned")
        self.assertEqual(self.published, [])

    def test_runtime_close_retains_guard_until_real_process_terminal(self):
        started = self._begin("closed-runtime")
        lease = self.runtime._runs["closed-runtime"].lease
        self.assertFalse(self.runtime.close())
        self.assertTrue(lease._thread.is_alive())
        self.assertEqual(self.store.get(started["job_id"], owner=self.job_owner).status, "running")
        self.assertFalse(self._begin("must-not-start")["ok"])
        self.runtime.observe_terminal(self._terminal("closed-runtime", status="cancelled"))
        self.assertEqual(self.store.get(started["job_id"], owner=self.job_owner).status, "cancelled")
        self.assertTrue(self.runtime.close())
        self.assertFalse(lease._thread.is_alive())

    def test_observed_terminal_persistence_failure_can_close_after_store_recovers(self):
        from companion_v01.execution.runs.output import new_run_id
        from companion_v01.execution.runs.store import ExecutionRunStore
        runs = ExecutionRunStore()
        self.runtime.bind_provider(SimpleNamespace(store=runs))
        run_id = new_run_id()
        started = self._begin(run_id)
        runs.register(run_id, owner=self.owner)
        self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")
        tracked = self.runtime._runs[run_id]
        with patch.object(self.store, "succeed", side_effect=RuntimeError("transient_store_failure")), \
                self.assertLogs("akane.execution_run", level="ERROR"), \
                self.assertLogs("akane.host_execution_jobs", level="WARNING"):
            runs.mark_terminal(run_id, "completed", owner=self.owner, exit_code=0)
            self.assertFalse(self.runtime.close())
        self.assertEqual(runs.get(run_id, owner=self.owner).status, "completed")
        self.assertIsNotNone(tracked.terminal)
        self.assertIsNone(tracked.settlement)
        self.assertTrue(tracked.lease._thread.is_alive())
        self.assertTrue(self.runtime.close())
        self.assertEqual(self.store.get(started["job_id"], owner=self.job_owner).status, "succeeded")
        self.assertFalse(tracked.lease._thread.is_alive())

    def test_unknown_durable_status_is_not_proof_of_process_exit_during_close(self):
        started = self._begin("unknown-but-still-running")
        self.store.recover_abandoned_claims()
        self.assertFalse(self.runtime.close())
        self.assertIn("unknown-but-still-running", self.runtime._runs)
        with self.assertLogs("akane.host_execution_jobs", level="WARNING"):
            self.runtime.observe_terminal(self._terminal("unknown-but-still-running"))
        self.assertTrue(self.runtime.close())
        self.assertEqual(self.store.get(started["job_id"], owner=self.job_owner).recovery_state, "unknown")

    def test_runtime_closed_during_admission_cannot_attach_another_live_guard(self):
        original = self.store.claim
        claimed = []
        def claim(*args, **kwargs):
            result = original(*args, **kwargs)
            claimed.append(result)
            self.runtime.close()
            return result
        with patch.object(self.store, "claim", side_effect=claim):
            result = self._begin("raced-close")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "execution_job_runtime_closed")
        self.assertEqual(self.runtime._runs, {})
        current = self.store.get(claimed[0]["job"].job_id, owner=self.job_owner)
        self.assertEqual(current.status, "failed")


if __name__ == "__main__":
    unittest.main()
