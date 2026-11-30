"""Real command/provider/resource handoff for registered host project outputs."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest

from companion_v01.capabilities.configuration.approval import save_capability_approval_modes
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.tools.handlers.execution import ExecRunToolHandler
from tests.test_execution_resources import _Harness, _context, _python_command


class ExecutionOutputHandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.h = _Harness(Path(temporary.name))
        self.provider = TrustedLocalExecutor(workspace_root=self.h.workspace, run_log_dir=self.h.root / "logs")
        self.addCleanup(self.provider.request_shutdown)
        self.service = ProjectWorkspaceService(store=self.h.store, execution_workspace_root=self.h.workspace)
        self.context = _context()
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="s1", client_mode="qq")
        self.host = self.h.root / "existing-host-project"
        self.host.mkdir()
        self.project = self.service.bind_existing(scope=self.scope, host_directory=self.host)
        save_capability_approval_modes(base_dir=self.h.root, profile_user_id="alice", modes={"ops": "trusted_auto_allow"})
        self.handler = ExecRunToolHandler(execution_provider=self.provider, config_base_dir=self.h.root,
            resource_bridge=self.h.bridge, project_workspace_service=self.service)

    def run_output(self, *, context=None, **options):
        call = self.handler.normalize_call({"type": "run_command", "command": _python_command(
            "from pathlib import Path; Path('out.txt').write_text('fresh output', encoding='utf-8'); print(Path.cwd())"),
            "initial_wait_seconds": 10, "output_globs": ["*.txt"], **options})
        self.assertIsNotNone(call)
        return self.handler.execute(call=call, context=context or self.context)

    def assert_registered(self, result, directory):
        state = result.state_updates["capability_execution"]
        self.assertEqual(state["status"], "completed", result.followup_context)
        self.assertEqual(state["artifact_status"], "registered", result.followup_context)
        self.assertEqual(state["effective_cwd"], str(directory.resolve()))
        self.assertEqual([item["name"] for item in state["generated_resources"]], ["out.txt"])
        self.assertEqual(state["generated_resources"][0]["sha256"], hashlib.sha256(b"fresh output").hexdigest())
        self.assertEqual(state["generated_resources"][0]["size_bytes"], len(b"fresh output"))
        self.assertEqual((directory / "out.txt").read_text(encoding="utf-8"), "fresh output")
        self.assertFalse((self.h.workspace / "out.txt").exists())
        self.assertEqual(self.service.current(scope=self.scope)["workspace_id"], self.project["workspace_id"])

    def test_selected_host_project_default_cwd_registers_only_changed_files(self):
        (self.host / "keep.txt").write_text("unchanged", encoding="utf-8")
        self.assert_registered(self.run_output(), self.host)
        self.assertEqual((self.host / "keep.txt").read_text(encoding="utf-8"), "unchanged")

    def test_explicit_project_alias_registers_outputs(self):
        self.assert_registered(self.run_output(cwd="alias:project"), self.host)

    def test_project_alias_subdirectory_registers_outputs(self):
        child = self.host / "child"
        child.mkdir()
        self.assert_registered(self.run_output(cwd="alias:project/child"), child)

    def test_frozen_turn_coordinate_and_explicit_absolute_cwd_stay_one_shot(self):
        other = self.h.root / "other-project"
        other.mkdir()
        self.service.bind_existing(scope=self.scope, host_directory=other, select=False)
        context = replace(self.context, working_directory=str(self.host))
        self.assert_registered(self.run_output(context=context, cwd=str(other)), other)
        self.assert_registered(self.run_output(context=context), self.host)

    def test_managed_project_and_execution_root_relative_cwd_still_register(self):
        managed = self.service.create(scope=self.scope, display_name="managed")
        result = self.run_output(cwd="alias:project")
        self.assertEqual(result.state_updates["capability_execution"]["artifact_status"], "registered")
        self.assertTrue((Path(managed["working_directory"]) / "out.txt").is_file())
        relative = self.h.workspace / "relative"
        relative.mkdir()
        result = self.run_output(cwd="relative")
        self.assertEqual(result.state_updates["capability_execution"]["artifact_status"], "registered")
        self.assertTrue((relative / "out.txt").is_file())

    def test_resolved_mount_still_requires_output_directory_authority(self):
        outside = self.h.root / "unregistered"
        outside.mkdir()
        self.provider.bind_authorized_mount("outside", outside)
        result = self.run_output(cwd="alias:outside")
        state = result.state_updates["capability_execution"]
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(state["reason"], "output_cwd_not_registered")
        self.assertFalse((outside / "out.txt").exists())

    def test_inputs_remain_isolated_despite_selected_host_project(self):
        item = self.h.register_input()
        result = self.run_output(input_resources=[{"handle": item["attachment_handle"], "as": "in.txt"}])
        state = result.state_updates["capability_execution"]
        self.assertEqual(state["status"], "completed", result.followup_context)
        self.assertEqual(state["artifact_status"], "registered")
        self.assertFalse((self.host / "out.txt").exists())
        self.assertFalse((self.host / "in.txt").exists())
        self.assertEqual(self.service.current(scope=self.scope)["workspace_id"], self.project["workspace_id"])


    def test_unknown_alias_rejects_before_execution(self):
        result = self.run_output(cwd="alias:missing")
        state = result.state_updates["capability_execution"]
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(state["reason"], "unknown_mount_alias")
        self.assertFalse((self.host / "out.txt").exists())


if __name__ == "__main__":
    unittest.main()
