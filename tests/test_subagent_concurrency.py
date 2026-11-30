"""Real thread/SQLite concurrency and startup configuration; no external model calls."""
from __future__ import annotations

import ast
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

import config
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.configuration import catalog
from companion_v01.agent.subagents.contracts import SubagentRunResult
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.jobs.store.service import HostJobStore
from tests import test_host_subagent_jobs as job_fixtures
from tests import test_subagent_shared_conversation as shared_fixtures


class SubagentConcurrencyConfigTests(unittest.TestCase):
    def test_default_and_explicit_environment_values(self):
        self.assertEqual(config.Settings.model_fields["BACKGROUND_SUBAGENT_WORKERS"].default, 0)
        for value in (0, 1, 4, 32):
            with self.subTest(value=value), patch.dict("os.environ", {"BACKGROUND_SUBAGENT_WORKERS": str(value)}):
                settings = config.Settings(_env_file=None)
                self.assertEqual(settings.BACKGROUND_SUBAGENT_WORKERS, value)
                with patch.dict(config.__dict__):
                    config._apply_settings(settings)
                    self.assertEqual(config.BACKGROUND_SUBAGENT_WORKERS, value)

    def test_negative_and_invalid_values_are_rejected(self):
        for value in (-1, "bad", 1.5):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                config.Settings(_env_file=None, BACKGROUND_SUBAGENT_WORKERS=value)

    def test_engine_wires_independent_config_without_truthy_fallback(self):
        # Execute the real constructor's runner expression, without constructing
        # embeddings, MemCore or provider clients unrelated to lane admission.
        tree = ast.parse(Path("companion_v01/engine.py").read_text(encoding="utf-8"))
        node = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Attribute) and t.attr == "background_tasks" for t in node.targets))
        expression = compile(ast.Expression(node.value), "engine-runner", "eval")
        for value in (0, 4):
            with patch.object(config, "BACKGROUND_SUBAGENT_WORKERS", value), patch.object(
                    config, "BACKGROUND_HOST_JOB_WORKERS", 2, create=True):
                runner = eval(expression, {"config": config, "BackgroundTaskRunner": BackgroundTaskRunner})
                try:
                    self.assertEqual(runner._lane_workers["subagents"], value)
                    self.assertEqual(runner._lane_workers["host-jobs"], 2)
                finally:
                    self.assertTrue(runner.close())

    def test_catalog_includes_default_and_restart_description(self):
        entry = next(entry for group in catalog.build_settings_catalog()["categories"]
                     for entry in group["settings"] if entry["key"] == "BACKGROUND_SUBAGENT_WORKERS")
        self.assertEqual(entry["default"], 0)
        self.assertEqual(entry["scope"], catalog.SCOPE_RESTART_CLIENT)
        self.assertIn("0=不限制", entry["description"])
        self.assertFalse(entry["editable"])  # Existing startup-only env surface.


class UnlimitedLaneTests(unittest.TestCase):
    def test_unlimited_starts_six_blocked_tasks_and_close_can_retry(self):
        runner = BackgroundTaskRunner({"subagents": 0})
        release = threading.Event()
        entered = [threading.Event() for _ in range(6)]
        try:
            for event in entered:
                runner.submit(lane="subagents", name="blocked", fn=lambda event=event: (event.set(), release.wait(5)))
            self.assertTrue(all(event.wait(2) for event in entered))
            snapshot = runner.snapshot()["lanes"]["subagents"]
            self.assertEqual(snapshot["workers"], 0)
            self.assertEqual(snapshot["queued_or_running"], 6)
            self.assertEqual(snapshot["queue_size"], 0)
            self.assertFalse(runner.wait_idle(timeout=0.01))
            self.assertFalse(runner.close(timeout=0.01))
            with self.assertRaises(RuntimeError):
                runner.submit(lane="subagents", name="late", fn=lambda: None)
            release.set()
            self.assertTrue(runner.close(timeout=2))
            self.assertTrue(runner.wait_idle(timeout=1))
            self.assertEqual(runner.snapshot()["lanes"]["subagents"]["alive_workers"], 0)
        finally:
            release.set()
            runner.close()

    def test_positive_limit_still_queues_and_does_not_share_other_lane(self):
        runner = BackgroundTaskRunner({"subagents": 3, "host-jobs": 1})
        release = threading.Event()
        entered = [threading.Event() for _ in range(4)]
        other = threading.Event()
        try:
            for event in entered:
                runner.submit(lane="subagents", name="blocked", fn=lambda event=event: (event.set(), release.wait(5)))
            self.assertTrue(all(event.wait(2) for event in entered[:3]))
            self.assertFalse(entered[3].wait(0.05))
            runner.submit(lane="host-jobs", name="independent", fn=other.set)
            self.assertTrue(other.wait(1))
            release.set()
            self.assertTrue(runner.wait_idle(timeout=2))
            self.assertTrue(entered[3].is_set())
        finally:
            release.set()
            runner.close()

    def test_exception_does_not_leak_drain_or_block_next_task(self):
        runner = BackgroundTaskRunner({"subagents": 0})
        try:
            def fail():
                raise RuntimeError("test failure")
            with self.assertLogs("akane.background_tasks", level="ERROR"):
                runner.submit(lane="subagents", name="failing", fn=fail)
                self.assertTrue(runner.wait_idle(timeout=2))
            done = threading.Event()
            runner.submit(lane="subagents", name="next", fn=done.set)
            self.assertTrue(done.wait(1))
            self.assertTrue(runner.wait_idle(timeout=2))
        finally:
            self.assertTrue(runner.close())

    def test_thread_start_failure_rolls_back_and_completed_threads_are_pruned(self):
        runner = BackgroundTaskRunner({"subagents": 0})
        try:
            with patch("threading.Thread.start", side_effect=RuntimeError("no threads")):
                with self.assertRaisesRegex(RuntimeError, "no threads"):
                    runner.submit(lane="subagents", name="failed", fn=lambda: None)
            self.assertTrue(runner.wait_idle(timeout=1))
            for _ in range(8):
                runner.submit(lane="subagents", name="short", fn=lambda: None)
                self.assertTrue(runner.wait_idle(timeout=1))
                for thread in runner._lanes["subagents"].threads:
                    thread.join(1)
            self.assertEqual(len(runner._lanes["subagents"].threads), 1)
        finally:
            self.assertTrue(runner.close())

    def test_zero_lane_can_spawn_another_lane_while_waiting(self):
        runner = BackgroundTaskRunner({"subagents": 0})
        release = threading.Event()
        entered = threading.Event()
        child_release = threading.Event()
        child_entered = threading.Event()
        wait_entered = threading.Event()
        wait_done = threading.Event()
        results = []
        waiter = None
        try:
            def child():
                child_entered.set()
                child_release.wait(5)

            def parent():
                entered.set()
                release.wait(5)
                runner.submit(lane="child", name="child", fn=child)

            runner.submit(lane="subagents", name="parent", fn=parent)
            self.assertTrue(entered.wait(1))
            lane = runner._lanes["subagents"]
            original_wait = lane.wait_idle

            def observe_wait(*, timeout):
                wait_entered.set()
                return original_wait(timeout=timeout)

            def wait_all():
                results.append(runner.wait_idle(timeout=3))
                wait_done.set()

            with patch.object(lane, "wait_idle", side_effect=observe_wait):
                waiter = threading.Thread(target=wait_all, daemon=True)
                waiter.start()
                self.assertTrue(wait_entered.wait(1))
                release.set()
                self.assertTrue(child_entered.wait(1))
                self.assertFalse(wait_done.wait(0.05))
                child_release.set()
                self.assertTrue(wait_done.wait(2))
            self.assertEqual(results, [True])
            self.assertEqual(runner.snapshot()["lanes"]["child"]["queued_or_running"], 0)
        finally:
            release.set()
            child_release.set()
            if waiter is not None:
                waiter.join(3)
            runner.close()

    def test_negative_lane_rejected_instead_of_becoming_unlimited(self):
        runner = BackgroundTaskRunner({"subagents": -1})
        try:
            with self.assertRaises(ValueError):
                runner.submit(lane="subagents", name="invalid", fn=lambda: None)
        finally:
            runner.close()


class SubagentConcurrencyRuntimeTests(unittest.TestCase):
    def test_four_real_jobs_run_before_any_of_them_completes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = HostJobStore(Path(directory) / "jobs.db")
            runner = BackgroundTaskRunner({"subagents": 0})
            release = threading.Event()
            entered = [threading.Event() for _ in range(4)]
            jobs = []
            def provider(request, **kwargs):
                entered[int(request.task)].set()
                release.wait(5)
                return SubagentRunResult("succeeded", request.child_session_id, summary="done")
            runtime = HostSubagentJobRuntime(store=store, providers=job_fixtures._providers(provider),
                                            provider_name="in_process", background_tasks=runner)
            try:
                for index in range(4):
                    receipt = runtime.submit(owner=job_fixtures.HostSubagentJobRuntimeTests.owner, task=str(index),
                                             label="parallel", working_directory=directory,
                                             conversation_ref="parent", idempotency_key=f"job-{index}")
                    self.assertTrue(receipt["ok"], receipt)
                    jobs.append(receipt["job_id"])
                self.assertTrue(all(event.wait(2) for event in entered))
                self.assertEqual([store.get(job, owner=job_fixtures.HostSubagentJobRuntimeTests.owner).status
                                  for job in jobs], ["running"] * 4)
                release.set()
                self.assertTrue(runner.wait_idle(timeout=3))
                self.assertEqual([store.get(job, owner=job_fixtures.HostSubagentJobRuntimeTests.owner).status
                                  for job in jobs], ["succeeded"] * 4)
            finally:
                release.set()
                runtime.request_shutdown()
                runner.close()

    def test_same_session_remains_serial_with_unlimited_lane(self):
        # Reuse the cross-actor fixture to prove owner steering and least-privilege
        # queued turns stay isolated even with no cross-session worker cap.
        case = shared_fixtures.SharedSubagentRunsTests("test_other_actor_waits_and_never_enters_privileged_active_run")
        case.setUp()
        runner = BackgroundTaskRunner({"subagents": 0})
        original_build = case.build
        try:
            with patch.object(case, "build", side_effect=lambda provider: original_build(provider, background=runner)):
                case.test_other_actor_waits_and_never_enters_privileged_active_run()
        finally:
            case.doCleanups()
            runner.close()


if __name__ == "__main__":
    unittest.main()
