from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.execution.runs.feedback import execution_progress
from companion_v01.execution.runs.mapping import map_exec_run_outcome
from companion_v01.execution.runs.models import ExecutionRunOwner
from companion_v01.execution.runs.output import new_run_id
from companion_v01.execution.runs.store import ExecutionRunStore
from companion_v01.execution.runs.views import with_output_view


class ExecutionProgressTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.store = ExecutionRunStore(now=lambda: self.now)
        self.owner = ExecutionRunOwner("alice", "session", "local")
        self.run_id = new_run_id()
        self.store.register(self.run_id, owner=self.owner)

    def facts(self):
        with patch("companion_v01.execution.runs.mapping.time.time", return_value=self.now):
            return map_exec_run_outcome(self.store.window_snapshot(self.run_id, owner=self.owner)).data["progress"]

    def test_silence_read_and_cancel_request_do_not_reset_capture_age(self):
        self.now += 65
        self.assertEqual(self.facts(), {"elapsed_seconds": 65, "output_bytes": 0, "output_idle_seconds": 65})
        self.store.read(self.run_id, owner=self.owner)
        self.store.request_cancel(self.run_id, owner=self.owner)
        self.now += 5
        self.assertEqual(self.facts()["output_idle_seconds"], 70)
        self.store.append_output(self.run_id, "stdout", "", owner=self.owner)
        self.assertEqual(self.facts()["output_idle_seconds"], 70)

    def test_only_new_bytes_reset_age_and_terminal_snapshot_freezes(self):
        self.now += 25
        self.store.append_output(self.run_id, "stdout", "你好\n", owner=self.owner)
        self.now += 10
        status = self.store.read(self.run_id, owner=self.owner)
        self.assertEqual(status.output_bytes, len("你好\n".encode()))
        self.assertEqual(status.last_output_at, 1025)
        self.assertEqual(self.facts(), {"elapsed_seconds": 35, "output_bytes": 7, "output_idle_seconds": 10})
        self.store.mark_terminal(self.run_id, "completed", owner=self.owner, exit_code=0)
        before = self.facts()
        self.now += 100
        self.assertEqual(self.facts(), before)
        hidden = self.store.read(self.run_id, owner=replace(self.owner, session_id="other"))
        self.assertEqual(hidden.status, "unknown")
        self.assertIsNone(hidden.output_bytes)
        self.assertIsNone(hidden.last_output_at)

    def test_unknown_provider_facts_are_not_filled_in(self):
        self.assertEqual(execution_progress(started_at=0, finished_at=0, observed_at=2000), {})
        self.assertEqual(execution_progress(started_at=1000, finished_at=0, observed_at=1060, output_bytes=42),
                         {"elapsed_seconds": 60, "output_bytes": 42})
        self.assertEqual(execution_progress(started_at=float("nan"), finished_at=0, observed_at=1060,
                                           output_bytes=-1, last_output_at=1000), {})

    def test_log_view_uses_its_own_new_snapshot_and_retained_total(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            provider = TrustedLocalExecutor(workspace_root=root, run_log_dir=root / "logs", now=lambda: self.now)
            run_id = new_run_id()
            ref = provider._open_run_log(run_id)
            provider.store.register(run_id, owner=self.owner, output_ref=ref)
            try:
                old = map_exec_run_outcome(provider.store.window_snapshot(run_id, owner=self.owner))
                self.now += 20
                provider._record_output(run_id, self.owner, "stdout", "later\n")
                self.now += 5
                provider.store.mark_terminal(run_id, "completed", owner=self.owner, exit_code=0)
                result = with_output_view(old, provider, self.owner, {"output_view": "tail"})
                self.assertEqual(result.data["progress"], {"elapsed_seconds": 25, "output_bytes": 6, "output_idle_seconds": 5})
                self.assertEqual(result.data["progress"], result.data["output_view"]["progress"])
                provider._record_output(run_id, self.owner, "stdout", "ignored after completion")
                self.assertEqual(provider.status(owner=self.owner, run_id=run_id).output_bytes, 6)
            finally:
                provider._cleanup(run_id)


if __name__ == "__main__":
    unittest.main()
