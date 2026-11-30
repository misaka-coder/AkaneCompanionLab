from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from companion_v01.tools.definitions.delivery import SEND_FILE_TOOL_SPEC
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.execution.runs.models import ExecutionRunOwner
from companion_v01.execution.contracts import (
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_RUNNING,
)
from companion_v01.skills.registry import SkillRegistry
from tests.test_execution_local import _python_command

ROOT = Path(__file__).resolve().parents[1]
SKILL_SOURCE = ROOT / "skills" / "coding-project"


class CodingProjectSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.bundled = root / "bundled"
        managed = root / "managed"
        workspace = root / "workspace"
        for path in (self.bundled, managed, workspace):
            path.mkdir(parents=True, exist_ok=True)
        target = self.bundled / "coding-project"
        target.mkdir()
        (target / "SKILL.md").write_text(
            (SKILL_SOURCE / "SKILL.md").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        self.registry = SkillRegistry(
            bundled_root=self.bundled,
            managed_root=managed,
            execution_workspace_root=workspace,
        )

    def test_catalog_first_round_exposes_only_routing_metadata(self) -> None:
        catalog = self.registry.prompt_catalog(
            available_tool_names={
                "manage_project_workspace",
                "project_inspect",
                "write_file",
                "apply_patch",
                "run_command",
                "read_task_output",
                "cancel_task",
            }
        )
        entry = self.registry.snapshot().by_name()["coding-project"]
        self.assertIn(entry.name, catalog)
        self.assertIn(entry.description, catalog)
        self.assertNotIn(entry.instructions, catalog)
        self.assertEqual(entry.source, "bundled")
        self.assertEqual(entry.execution_cwd, "alias:bundled_skills")
        self.assertEqual(
            entry.required_tools,
            (
                "project_inspect",
                "write_file",
                "apply_patch",
                "run_command",
                "read_task_output",
                "cancel_task",
            ),
        )

    def test_catalog_hides_skill_when_project_toolchain_is_incomplete(self) -> None:
        catalog = self.registry.prompt_catalog(
            available_tool_names={"load_skill", "run_command", "read_task_output", "cancel_task"}
        )
        self.assertNotIn("coding-project：", catalog)
        self.assertNotIn("write_file", catalog)

    def test_load_skill_returns_the_complete_source_body_and_mount(self) -> None:
        source = (SKILL_SOURCE / "SKILL.md").read_text(encoding="utf-8")
        loaded = self.registry.load("coding-project")
        self.assertEqual(loaded.status, "loaded")
        self.assertEqual(loaded.content, source.split("\n---\n", 1)[1].strip())
        self.assertEqual(loaded.resource, "SKILL.md")
        self.assertEqual(loaded.execution_cwd, "alias:bundled_skills")
        self.assertEqual(loaded.files, ())

    def test_loading_skill_preserves_available_tool_contracts(self) -> None:
        from companion_v01.tools.definitions.execution import EXEC_TOOL_SPECS

        before = tuple(EXEC_TOOL_SPECS)
        self.registry.load("coding-project")
        after = tuple(EXEC_TOOL_SPECS)
        self.assertEqual(before, after)

    def test_hot_edit_takes_effect_next_snapshot(self) -> None:
        skill_dir = self.bundled / "coding-project"
        skill_path = skill_dir / "SKILL.md"
        original = skill_path.read_text(encoding="utf-8")
        before = self.registry.load("coding-project")
        catalog_revision = self.registry.snapshot().catalog_revision
        addition = "Local validation note for this temporary skill copy."
        try:
            skill_path.write_text(original.rstrip() + "\n\n" + addition + "\n", encoding="utf-8")
            after = self.registry.load("coding-project")
            self.assertEqual(after.content, before.content + "\n\n" + addition)
            self.assertNotEqual(after.revision, before.revision)
            self.assertEqual(self.registry.snapshot().catalog_revision, catalog_revision)
        finally:
            skill_path.write_text(original, encoding="utf-8")
        restored = self.registry.load("coding-project")
        self.assertEqual(restored.content, before.content)
        self.assertEqual(restored.revision, before.revision)


class ToolDescriptionBoundaryTests(unittest.TestCase):
    def test_send_file_spec_keeps_queue_vs_receipt_distinction(self) -> None:
        from companion_v01.tools.protocol.schema import build_openai_native_tool_from_spec

        description = SEND_FILE_TOOL_SPEC.description
        self.assertIn("已经存在", description)
        self.assertNotIn("不会生成、修改或转码文件", description)
        native_description = build_openai_native_tool_from_spec(SEND_FILE_TOOL_SPEC)["function"]["description"]
        self.assertIn("投递队列", native_description)
        self.assertIn("入队不等于用户已收到", native_description)


class CodingLoopSmokeTests(unittest.TestCase):
    """Real subprocess loop in a throwaway workspace, never the user project."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.workspace = Path(self._tmp.name) / "workspace"
        self.workspace.mkdir()
        self.run_log_dir = Path(self._tmp.name) / "runlogs"
        self.owner = ExecutionRunOwner(profile_user_id="alice", session_id="s1", provider_id="local")
        self.executor = TrustedLocalExecutor(
            workspace_root=self.workspace,
            run_log_dir=self.run_log_dir,
            provider_id="local",
        )

    def _run(self, command: str, *, cwd: str = "", initial_wait_seconds: int = 3, timeout_seconds: int = 30) -> object:
        return self.executor.run(
            owner=self.owner,
            command=command,
            cwd=cwd,
            initial_wait_seconds=initial_wait_seconds,
            timeout_seconds=timeout_seconds,
        )

    def test_smoke_a_syntax_error_loop_ends_with_real_success(self) -> None:
        project = self.workspace / "tiny"
        project.mkdir()
        (project / "hello.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
        check = _python_command("import py_compile; py_compile.compile('hello.py', doraise=True)")
        first = self._run(check, cwd="tiny", initial_wait_seconds=5)
        self.assertEqual(first.status, EXEC_STATUS_FAILED, first)
        self.assertIn("SyntaxError", first.stdout + first.stderr)
        (project / "hello.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
        second = self._run(check, cwd="tiny", initial_wait_seconds=5)
        self.assertEqual(second.status, EXEC_STATUS_COMPLETED, second)
        self.assertEqual(second.exit_code, 0)

    def test_smoke_b_long_task_reports_running_then_terminal_with_full_output(self) -> None:
        from companion_v01.execution.runs.commands import execute_exec_status

        command = _python_command(
            "import time,sys;"
            "[(sys.stdout.write(f'line {i}\\n'), sys.stdout.flush(), time.sleep(0.15)) for i in range(30)]"
        )
        start = self._run(command, initial_wait_seconds=1, timeout_seconds=120)
        self.assertEqual(start.status, EXEC_STATUS_RUNNING, start)
        self.assertTrue(start.run_id)
        waited = execute_exec_status(
            self.executor,
            owner=self.owner,
            run_id=start.run_id,
            cursor=start.next_cursor,
            wait_seconds=30,
        )
        self.assertEqual(waited.event_status, EXEC_STATUS_COMPLETED, waited.data)
        self.assertIn("line 29", str(waited.model_feedback or "") + str(waited.data or {}))
        self.assertIn("line ", str(waited.data.get("tail") or ""))

    def test_smoke_b_cancel_returns_real_cancelled_confirmation(self) -> None:
        command = _python_command(
            "import time,sys;"
            "[(sys.stdout.write(f'line {i}\\n'), sys.stdout.flush(), time.sleep(0.15)) for i in range(400)]"
        )
        start = self._run(command, initial_wait_seconds=1, timeout_seconds=120)
        self.assertEqual(start.status, EXEC_STATUS_RUNNING, start)
        cancelled = self.executor.cancel(owner=self.owner, run_id=start.run_id)
        self.assertEqual(cancelled.status, EXEC_STATUS_CANCELLED, cancelled)
        final = self.executor.status(owner=self.owner, run_id=start.run_id)
        self.assertEqual(final.status, EXEC_STATUS_CANCELLED)

    def test_smoke_c_compound_command_masks_failure_then_propagates_it(self) -> None:
        fail = _python_command("import sys;sys.exit(3)")
        ok = _python_command("print('last-step-ok')")
        if os.name == "nt":
            masked = self._run(f"{fail}; {ok}", initial_wait_seconds=5)
            propagated = self._run(
                f"{fail}; if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}; {ok}",
                initial_wait_seconds=5,
            )
        else:
            masked = self._run(f"{fail}; {ok}", initial_wait_seconds=5)
            propagated = self._run(f"set -e; {fail}; {ok}", initial_wait_seconds=5)
        self.assertEqual(masked.status, EXEC_STATUS_COMPLETED, masked)
        self.assertEqual(masked.exit_code, 0)
        self.assertIn("last-step-ok", masked.stdout)
        self.assertEqual(propagated.status, EXEC_STATUS_FAILED, propagated)
        self.assertEqual(propagated.exit_code, 3)

    @unittest.skipUnless(shutil.which("node"), "node is not installed on this host")
    def test_smoke_d_web_file_javascript_syntax_check_loop(self) -> None:
        project = self.workspace / "web"
        project.mkdir()
        (project / "app.js").write_text("const broken = (;\n", encoding="utf-8")
        node = shutil.which("node") or "node"
        if os.name == "nt":
            check = subprocess.list2cmdline([node, "--check", "app.js"])
        else:
            check = f"{shlex.quote(node)} --check app.js"
        first = self._run(check, cwd="web", initial_wait_seconds=5)
        self.assertEqual(first.status, EXEC_STATUS_FAILED, first)
        self.assertIn("SyntaxError", first.stdout + first.stderr)
        (project / "app.js").write_text("const ok = () => 1;\n", encoding="utf-8")
        second = self._run(check, cwd="web", initial_wait_seconds=5)
        self.assertEqual(second.status, EXEC_STATUS_COMPLETED, second)

    def test_smoke_e_output_globs_register_gen_then_enter_delivery_queue(self) -> None:
        from companion_v01.materials.inbox.service import AttachmentInboxService
        from companion_v01.execution.resources.bridge import ExecutionResourceBridge
        from companion_v01.materials.generated.service import GeneratedFileService
        from companion_v01.capabilities.configuration.approval import save_capability_approval_modes
        from companion_v01.store import MemoryStore
        from companion_v01.tools.handlers.execution import ExecRunToolHandler
        from companion_v01.tools.contracts import ToolExecutionContext

        root = Path(self._tmp.name)
        managed = root / "managed"
        store = MemoryStore(root / "db")
        attachment_service = AttachmentInboxService(store=store, base_dir=root)
        generated_service = GeneratedFileService(
            base_dir=managed,
            store=store,
            attachment_service=attachment_service,
        )
        bridge = ExecutionResourceBridge(
            generated_file_service=generated_service,
            workspace_root=self.workspace,
        )
        save_capability_approval_modes(
            base_dir=root,
            profile_user_id="alice",
            modes={"ops": "trusted_auto_allow", "extensions": "trusted_auto_allow"},
        )
        handler = ExecRunToolHandler(
            execution_provider=self.executor,
            config_base_dir=root,
            approval_store=None,
            resource_bridge=bridge,
        )
        context = ToolExecutionContext(
            profile_user_id="alice",
            session_id="s1",
            now_ts=0,
            visual_payload={},
            client_mode="qq",
        )
        result = handler.execute(
            call={
                "type": "run_command",
                "command": _python_command("open('snake.py','w').write('print(1)')"),
                "initial_wait_seconds": 2,
                "output_globs": ["snake.py"],
            },
            context=context,
        )
        state = result.state_updates["capability_execution"]
        self.assertEqual(state["status"], "completed", result.followup_context)
        self.assertEqual(state["artifact_status"], "registered")
        handle = state["generated_resources"][0]["handle"]
        self.assertTrue(handle.startswith("gen_"))
        delivery = generated_service.send_file(
            profile_user_id="alice",
            session_id="s1",
            target=handle,
            targets=[handle],
            timestamp=1,
        )
        self.assertTrue(delivery["ok"], delivery)
        self.assertTrue(delivery["send_to_user"])
        self.assertIn("投递队列", delivery["followup_context"])
        self.assertIn("入队不代表送达", delivery["followup_context"])


if __name__ == "__main__":
    unittest.main()
