"""Real public file-tool locations and complete coding-task recovery."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.execution import ExecRunToolHandler
from companion_v01.tools.handlers.project_workspace import (
    ProjectInspectToolHandler, WorkspacePatchToolHandler,
)


class ProjectLocationConsistencyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.execution = self.root / "execution"
        self.service = ProjectWorkspaceService(
            store=MemoryStore(self.root / "data"), execution_workspace_root=self.execution,
        )
        self.provider = TrustedLocalExecutor(workspace_root=self.execution, run_log_dir=self.root / "logs")
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="s", client_mode="qq_text")
        self.context = ToolExecutionContext("alice", "s", 0, {}, client_mode="qq_text")
        self.record = self.service.create(scope=self.scope, display_name="first")
        self.cwd = Path(self.record["working_directory"])
        self.read = ProjectInspectToolHandler(service=self.service, execution_provider=self.provider)
        self.patch = WorkspacePatchToolHandler(service=self.service, execution_provider=self.provider)
        references = HostJobStore(self.root / "jobs.db")
        self.read.reference_store = references
        self.patch.reference_store = references

    def inspect(self, **args):
        return self.read.execute(call={"type": "project_inspect", **args}, context=self.context)

    def test_absolute_file_and_directory_search_keep_execution_authority(self):
        target = self.cwd / "空 格[1].py"
        target.write_text("head\n中文 needle\ntail\n", encoding="utf-8")
        for mode in ("lines", "files", "count"):
            with self.subTest(mode=mode):
                result = self.inspect(action="search", path=str(target), query="needle", result_mode=mode)
                self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
                self.assertIn(target.name, result.followup_context)
        directory = self.inspect(action="search", path=str(self.cwd), query="needle")
        self.assertIn("空 格[1].py:2:4", directory.followup_context)
        self.assertEqual(Path(directory.followup_envelope.diagnostics["effective_cwd"]), self.cwd)
        missing = self.inspect(action="search", path=str(self.cwd / "missing.py"), query="needle")
        self.assertIn("source_missing", missing.followup_context)
        conflict = self.inspect(action="search", cwd=str(self.cwd), path=str(target), query="needle")
        self.assertIn("cwd_and_absolute_path_conflict", conflict.followup_context)

    def test_alias_next_range_is_pinned_after_selection_switch(self):
        (self.cwd / "a.py").write_text("a1\na2\na3\n", encoding="utf-8")
        first = self.inspect(action="read", cwd="alias:project", path="a.py", line_count=1)
        next_call = first.followup_envelope.diagnostics["next_range_call"]
        self.assertEqual(Path(next_call["cwd"]), self.cwd)
        second = self.service.create(scope=self.scope, display_name="second")
        (Path(second["working_directory"]) / "a.py").write_text("b1\nb2\nb3\n", encoding="utf-8")
        resumed = self.read.execute(call=next_call, context=self.context)
        self.assertIn("2 | a2", resumed.followup_context)
        self.assertNotIn("2 | b2", resumed.followup_context)

    def test_alias_suffix_is_pinned_to_resolved_subdirectory(self):
        sub = self.cwd / "src"
        sub.mkdir()
        (sub / "a.py").write_text("first\nsecond\n", encoding="utf-8")
        first = self.inspect(action="read", cwd="alias:project/src", path="a.py", line_count=1)
        next_call = first.followup_envelope.diagnostics["next_range_call"]
        self.assertEqual(Path(next_call["cwd"]), sub)
        self.service.close(scope=self.scope)
        resumed = self.read.execute(call=next_call, context=self.context)
        self.assertIn("2 | second", resumed.followup_context)

    def test_host_bound_alias_next_range_survives_selection_switch(self):
        external = self.root / "external"
        external.mkdir()
        (external / "a.py").write_text("external1\nexternal2\n", encoding="utf-8")
        self.service.bind_existing(scope=self.scope, host_directory=str(external), display_name="external")
        first = self.inspect(action="read", cwd="alias:project", path="a.py", line_count=1)
        next_call = first.followup_envelope.diagnostics["next_range_call"]
        self.assertEqual(Path(next_call["cwd"]), external)
        self.service.select(scope=self.scope, workspace_id=self.record["workspace_id"])
        resumed = self.read.execute(call=next_call, context=self.context)
        self.assertIn("2 | external2", resumed.followup_context)

    def test_absolute_read_continuation_is_relative_to_authorized_original_root(self):
        target = self.cwd / "long.py"
        target.write_text("x" * 120_000, encoding="utf-8")
        first = self.inspect(action="read", path=str(target), line_count=1)
        next_call = first.followup_envelope.continuation
        self.assertEqual(Path(next_call["cwd"]), self.cwd)
        self.assertEqual(next_call["path"], target.name)
        resumed = self.read.execute(call=next_call, context=self.context)
        self.assertEqual(resumed.stream_events[0]["status"], "succeeded")
        target.write_text("changed\n", encoding="utf-8")
        self.assertIn("stale_cursor", self.read.execute(call=next_call, context=self.context).followup_context)

    def test_entry_pages_pin_alias_and_validate_new_root_even_with_same_content(self):
        source = "needle " + "x" * 700 + "\n"
        (self.cwd / "many.py").write_text(source * 90, encoding="utf-8")
        for action, options in (("search", {"query": "needle"}), ("list", {})):
            if action == "list":
                for index in range(420):
                    (self.cwd / ("longname" * 12 + str(index) + ".txt")).touch()
            with self.subTest(action=action):
                self.service.select(scope=self.scope, workspace_id=self.record["workspace_id"])
                first = self.inspect(action=action, cwd="alias:project", **options)
                next_call = first.followup_envelope.continuation
                self.assertIsNotNone(next_call)
                self.assertEqual(Path(next_call["cwd"]), self.cwd)
                other = self.service.create(scope=self.scope, display_name="other")
                resumed = self.read.execute(call=next_call, context=self.context)
                self.assertEqual(resumed.stream_events[0]["status"], "succeeded", resumed.followup_context)
                self.assertIn(str(self.cwd), resumed.followup_context)
                forged = {**next_call, "cwd": other["working_directory"]}
                self.assertIn("page_reference_mismatch", self.read.execute(call=forged, context=self.context).followup_context)

    def test_content_only_old_cursor_is_rejected_instead_of_rebound(self):
        (self.cwd / "same.py").write_text("x" * 120_000, encoding="utf-8")
        call = {"action": "read", "cwd": "alias:project", "path": "same.py", "line_count": 1}
        raw = self.service.inspect_read(scope=self.scope, path="same.py")
        old_cursor = self.read._make_cursor(call=call, context=self.context,
                                           payload={"l": 0, "c": 20, "f": raw["sha256"]})
        other = self.service.create(scope=self.scope, display_name="other")
        (Path(other["working_directory"]) / "same.py").write_bytes((self.cwd / "same.py").read_bytes())
        resumed = self.read.execute(call={**call, "cursor": old_cursor}, context=self.context)
        self.assertIn("stale_cursor", resumed.followup_context)

    def test_complete_coding_task_uses_current_revision_and_real_test_failure_recovery(self):
        target = self.cwd / "calc.py"
        target.write_bytes(b"class Calc:\r\n    def value(self):\r\n        return 1")
        listing = self.inspect(action="list", pattern="*.py")
        self.assertIn("calc.py", listing.followup_context)
        search = self.inspect(action="search", query="def value", file_glob="*.py")
        self.assertIn("calc.py:2:5", search.followup_context)
        first = self.inspect(action="read", path="calc.py")
        old_rev = re.search(r"revision：(rev\d+)", first.followup_context)[1]
        target.write_bytes(target.read_bytes().replace(b"return 1", b"return 2"))
        patch_text = "*** Begin Patch\n*** Update File: calc.py\n@@     def value(self):\n-        return 2\n+        return 3\n*** End Patch"
        stale = self.patch.execute(call={"patch": patch_text, "expected_files": {"calc.py": old_rev}}, context=self.context)
        self.assertIn("base_hash_mismatch", stale.followup_context)
        self.assertIn(b"return 2", target.read_bytes())
        current = self.inspect(action="read", path="calc.py")
        new_rev = re.search(r"revision：(rev\d+)", current.followup_context)[1]
        changed = self.patch.execute(call={"patch": patch_text, "expected_files": {"calc.py": new_rev}}, context=self.context)
        self.assertEqual(changed.state_updates["project_workspace"]["status"], "succeeded", changed.followup_context)
        self.assertEqual(target.read_bytes(), b"class Calc:\r\n    def value(self):\r\n        return 3")
        runner = ExecRunToolHandler(execution_provider=self.provider, project_workspace_service=self.service)
        runner._permission_decision = lambda *_args: SimpleNamespace(allowed=True)
        def execute_test(expected):
            args = [sys.executable, "-c", f"from calc import Calc; assert Calc().value() == {expected}; print('test passed')"]
            command = "& " + subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
            return runner.execute(call={"type": "run_command", "command": command, "initial_wait_seconds": 3}, context=self.context)
        failed = execute_test(4)
        self.assertEqual(failed.stream_events[0]["status"], "failed", failed.followup_context)
        passed = execute_test(3)
        self.assertEqual(passed.stream_events[0]["status"], "completed", passed.followup_context)
        self.assertIn("test passed", passed.followup_context)
        self.assertEqual(target.read_bytes(), b"class Calc:\r\n    def value(self):\r\n        return 3")


if __name__ == "__main__":
    unittest.main()
