"""Real file dispatch and rhythm consumption share the same mutation facts."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.agent.execution_rhythm.evaluator import record_batch_into_round_state
from companion_v01.agent.execution_rhythm.telemetry import summarize_tool_batch
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.handlers.project_workspace import WorkspacePatchToolHandler, WorkspaceWriteToolHandler
from companion_v01.tools.protocol.invocation import ToolInvocation


class FileDispatchRhythmIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = ProjectWorkspaceService(
            store=MemoryStore(self.root / "data"), execution_workspace_root=self.root / "work")
        scope = self.service.scope_for(profile_user_id="alice", session_id="s", client_mode="qq_text")
        created = self.service.create(scope=scope, display_name="dispatch-rhythm")
        self.cwd = Path(created["working_directory"])
        provider = TrustedLocalExecutor(workspace_root=self.root / "work", run_log_dir=self.root / "logs")
        self.engine = SimpleNamespace(tool_handlers={
            "write_file": WorkspaceWriteToolHandler(service=self.service, execution_provider=provider),
            "apply_patch": WorkspacePatchToolHandler(service=self.service, execution_provider=provider),
        })

    def dispatch(self, name, **args):
        # Typed host call: do not manufacture native provider provenance.
        args.setdefault("cwd", str(self.cwd))
        result, _ = execute_tool_invocation(
            self.engine, invocation=ToolInvocation(name=name, arguments=args),
            profile_user_id="alice", session_id="s", visual_payload={}, now_ts=1)
        self.assertIsNotNone(result)
        return result

    def consume(self, calls, results):
        telemetry = summarize_tool_batch(round_index=8, calls=calls, results=results)
        state = {"read_streak": 6, "rounds_since_anchor": 6}
        record_batch_into_round_state(state, telemetry)
        return telemetry, state

    def test_null_write_rejected_without_content_loss_or_progress_reset(self):
        path = self.cwd / "target.txt"
        original = b"important_content\r\n"
        path.write_bytes(original)
        call = {"type": "write_file", "path": "target.txt", "content": None}
        result = self.dispatch("write_file", path="target.txt", content=None)
        self.assertEqual(path.read_bytes(), original)
        self.assertIn("content", result.followup_context)
        telemetry, state = self.consume([call], [result])
        self.assertTrue(telemetry.has_failure)
        self.assertFalse(telemetry.has_anchoring)
        self.assertEqual(state["rounds_since_anchor"], 7)
        self.assertEqual(state["error_streak"], 1)

    def test_rejected_multifile_patch_keeps_every_file_and_does_not_anchor(self):
        (self.cwd / "first.txt").write_bytes(b"before\r\n")
        (self.cwd / "second.txt").write_bytes(b"actual\n")
        patch = ("*** Begin Patch\n*** Update File: first.txt\n@@\n-before\n+after\n"
                 "*** Update File: second.txt\n@@\n-missing\n+after\n*** End Patch")
        result = self.dispatch("apply_patch", patch=patch)
        self.assertEqual((self.cwd / "first.txt").read_bytes(), b"before\r\n")
        self.assertEqual((self.cwd / "second.txt").read_bytes(), b"actual\n")
        telemetry, state = self.consume([{"type": "apply_patch", "patch": patch}], [result])
        self.assertTrue(telemetry.has_failure)
        self.assertFalse(telemetry.has_anchoring)
        self.assertEqual(state["rounds_since_anchor"], 7)

    def test_explicit_empty_string_still_writes_and_success_can_anchor_mixed_batch(self):
        (self.cwd / "target.txt").write_text("old", encoding="utf-8")
        failure = self.dispatch("write_file", path="target.txt", content=None)
        success = self.dispatch("write_file", path="target.txt", content="")
        self.assertEqual((self.cwd / "target.txt").read_bytes(), b"")
        telemetry, state = self.consume(
            [{"type": "write_file", "path": "target.txt", "content": None},
             {"type": "write_file", "path": "target.txt", "content": ""}],
            [failure, success])
        self.assertTrue(telemetry.has_failure)
        self.assertTrue(telemetry.has_anchoring)
        self.assertEqual(state["rounds_since_anchor"], 0)
        self.assertEqual(state["error_streak"], 1)


if __name__ == "__main__":
    unittest.main()
