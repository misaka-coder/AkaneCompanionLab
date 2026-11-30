"""Live defaults and admission-time pinning through real handlers/providers/Jobs."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.protocol import ClientMode
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import TaskExecutionScope, ToolExecutionContext
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.handlers.execution import ExecRunToolHandler, ExecStatusToolHandler
from companion_v01.tools.handlers.generated_media import ManageGeneratedFileToolHandler, SendFileToolHandler
from companion_v01.tools.handlers.project_workspace import (
    ManageProjectWorkspaceToolHandler, ProjectInspectToolHandler,
    WorkspacePatchToolHandler, WorkspaceWriteToolHandler,
)
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.scheduling.wait import batch_wait_budget
from tests.test_tool_foreground_execution import Engine
from tests.test_execution_resources import _Harness


class ProjectDefaultCwdTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.execution = self.root / "execution"
        self.service = ProjectWorkspaceService(store=MemoryStore(self.root / "data"), execution_workspace_root=self.execution)
        self.provider = TrustedLocalExecutor(workspace_root=self.execution, run_log_dir=self.root / "logs")
        self.addCleanup(self.provider.request_shutdown)
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="s", client_mode="qq_text")
        self.a = self.service.create(scope=self.scope, display_name="A")
        self.b = self.service.create(scope=self.scope, display_name="B")
        self.a_root, self.b_root = (Path(item["working_directory"]) for item in (self.a, self.b))
        self.context = ToolExecutionContext("alice", "s", 0, {}, client_mode="qq_text", working_directory=str(self.a_root),
            request_context={"_turn_working_directory": str(self.a_root)})
        self.manager = ManageProjectWorkspaceToolHandler(service=self.service, execution_provider=self.provider)
        self.reader = ProjectInspectToolHandler(service=self.service, execution_provider=self.provider)
        self.writer = WorkspaceWriteToolHandler(service=self.service, execution_provider=self.provider)
        self.patcher = WorkspacePatchToolHandler(service=self.service, execution_provider=self.provider)
        self.runner = ExecRunToolHandler(execution_provider=self.provider, project_workspace_service=self.service)
        self.runner._permission_decision = lambda *_: SimpleNamespace(allowed=True)
        for root, text in ((self.a_root, "A"), (self.b_root, "B"), (self.execution, "ROOT")):
            (root / "marker.txt").write_text(text + "\nsecond\n", encoding="utf-8")

    def manage(self, action, **args):
        result = self.manager.execute(call={"action": action, **args}, context=self.context)
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        return result

    def run_python(self, code, **args):
        argv = [sys.executable, "-c", code]
        command = "& " + subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
        return self.runner.execute(call={"command": command, "initial_wait_seconds": 3, **args}, context=self.context)

    def test_same_context_select_close_repeated_switch_all_file_actions_and_real_shell(self):
        for record, root, marker in ((self.a, self.a_root, "A"), (self.b, self.b_root, "B"),
                                     (self.a, self.a_root, "A"), (None, self.execution, "ROOT")):
            with self.subTest(marker=marker):
                self.manage("select", workspace_id=record["workspace_id"]) if record else self.manage("close")
                for action, options in (("read", {"path": "marker.txt"}), ("search", {"query": marker, "file_glob": "marker.txt"}),
                                        ("list", {"pattern": "marker.txt"})):
                    result = self.reader.execute(call={"action": action, **options}, context=self.context)
                    self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
                    self.assertEqual(Path(result.followup_envelope.diagnostics["effective_cwd"]), root)
                written = self.writer.execute(call={"path": "output.txt", "content": "before\n"}, context=self.context)
                self.assertEqual(written.stream_events[0]["status"], "succeeded", written.followup_context)
                patched = self.patcher.execute(call={"patch": "*** Begin Patch\n*** Update File: output.txt\n@@\n-before\n+after\n*** End Patch"}, context=self.context)
                self.assertEqual(patched.stream_events[0]["status"], "succeeded", patched.followup_context)
                executed = self.run_python("from pathlib import Path; assert Path('output.txt').read_text().strip() == 'after'; print(Path.cwd())")
                self.assertEqual(executed.stream_events[0]["status"], "completed", executed.followup_context)
                self.assertEqual(Path(executed.state_updates["capability_execution"]["effective_cwd"]), root)

    def test_explicit_directory_workspace_and_absolute_path_are_one_shot(self):
        for options in ({"cwd": str(self.a_root)}, {"workspace_id": self.a["workspace_id"]},
                        {"path": str(self.a_root / "marker.txt")}):
            result = self.reader.execute(call={"action": "read", "path": "marker.txt", **options}, context=self.context)
            self.assertEqual(Path(result.followup_envelope.diagnostics["effective_cwd"]), self.a_root)
        executed = self.run_python("print('override')", cwd=str(self.a_root))
        self.assertEqual(Path(executed.state_updates["capability_execution"]["effective_cwd"]), self.a_root)
        self.assertEqual(self.service.current(scope=self.scope)["workspace_id"], self.b["workspace_id"])
        self.assertEqual(self.context.working_directory, str(self.a_root))

    def test_admitted_file_calls_pin_locations_and_absolute_paths_without_conflicts(self):
        for options in ({}, {"cwd": "alias:project"}, {"path": str(self.b_root / "marker.txt")}):
            self.manage("select", workspace_id=self.b["workspace_id"])
            admitted = self.reader.admit_execution(call={"action": "read", "path": "marker.txt", **options}, context=self.context)
            self.assertIsNone(admitted.result)
            self.manage("close")
            result = self.reader.execute_admitted(call=dict(admitted.call), context=self.context)
            self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
            self.assertEqual(Path(result.followup_envelope.diagnostics["effective_cwd"]), self.b_root)

    def test_default_read_and_search_pages_stay_bound_after_switch_and_close(self):
        (self.b_root / "long.txt").write_text(("needle " + "x" * 700 + "\n") * 100, encoding="utf-8")
        first = self.reader.execute(call={"action": "read", "path": "marker.txt", "line_count": 1}, context=self.context)
        search = self.reader.execute(call={"action": "search", "query": "needle"}, context=self.context)
        for call in (first.followup_envelope.diagnostics["next_range_call"], search.followup_envelope.continuation):
            self.manage("select", workspace_id=self.a["workspace_id"])
            self.manage("close")
            resumed = self.reader.execute(call=call, context=self.context)
            self.assertEqual(resumed.stream_events[0]["status"], "succeeded", resumed.followup_context)
            self.assertEqual(Path(resumed.followup_envelope.diagnostics["effective_cwd"]), self.b_root)

    def test_explicit_task_binding_survives_selection_changes(self):
        self.context = replace(self.context, execution_scope=TaskExecutionScope(str(self.a_root), "task-id"))
        self.manage("select", workspace_id=self.b["workspace_id"])
        result = self.reader.execute(call={"action": "read", "path": "marker.txt"}, context=self.context)
        self.assertEqual(Path(result.followup_envelope.diagnostics["effective_cwd"]), self.a_root)
        self.assertEqual(self.context.execution_scope.task_id, "task-id")

    def test_agent_current_selection_then_original_bound_root_not_parent_or_turn_cache(self):
        agent = AgentSessionScope("subagent_" + "a" * 32, "worker", "alice", "s", "", working_directory=str(self.a_root))
        self.context = replace(self.context, agent_session=agent, working_directory=str(self.b_root))
        for selected in (True, False):
            self.manage("select", workspace_id=self.b["workspace_id"]) if selected else self.manage("close")
            expected = self.b_root if selected else self.a_root
            result = self.reader.execute(call={"action": "read", "path": "marker.txt"}, context=self.context)
            self.assertEqual(Path(result.followup_envelope.diagnostics["effective_cwd"]), expected)
            coords = self.runner.working_directory_context(profile_user_id="alice", session_id="s", client_mode="qq_text", agent_session=agent)
            self.assertEqual(Path(coords["working_directory"]), expected)
        self.assertEqual(self.service.current(scope=self.scope)["workspace_id"], self.b["workspace_id"])

    def test_search_cancel_callback_is_propagated_as_cancellation_not_success(self):
        result = self.reader.execute(call={"action": "search", "query": "needle"},
            context=replace(self.context, cancel_requested=lambda: True))
        self.assertEqual(result.stream_events[0]["status"], "cancelled", result.followup_context)
        self.assertEqual(result.stream_events[0]["reason"], "search_cancelled")
        self.assertNotIn("before execution", result.followup_context)

    def native_runtime(self, extra_handlers=()):
        engine = Engine()
        background = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(background.close)
        store = HostJobStore(self.root / "jobs.db")
        runtime = HostToolJobRuntime(engine=engine, store=store, background_tasks=background,
            conversation_ref_issuer=lambda _: "signed-origin", terminal_callback=lambda _: True)
        engine.host_tool_jobs, engine.job_store = runtime, store
        for handler in (self.manager, self.reader, self.writer, self.patcher, self.runner, *extra_handlers):
            engine.tool_handlers[handler.tool_type] = handler
            handler.reference_store = store
        def invoke(name, args, call_id):
            return execute_tool_invocation(engine, invocation=ToolInvocation(name=name, id=call_id, arguments=args),
                profile_user_id="alice", session_id="s", now_ts=1, visual_payload={},
                request_context={"_turn_working_directory": str(self.a_root)},
                client_context=SimpleNamespace(effective_mode=ClientMode.QQ_TEXT))[0]
        return invoke, background, store

    def test_native_successive_calls_use_new_selection_despite_frozen_turn_snapshot(self):
        invoke, background, _ = self.native_runtime()
        result = invoke("manage_project_workspace", {"action": "select", "workspace_id": self.b["workspace_id"]}, "select-b")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        written = invoke("write_file", {"path": "native.txt", "content": "B"}, "write-b")
        self.assertEqual(written.stream_events[0]["status"], "succeeded", written.followup_context)
        self.assertTrue((self.b_root / "native.txt").is_file())
        self.assertFalse((self.a_root / "native.txt").exists())
        invoke("manage_project_workspace", {"action": "close"}, "close-b")
        result = invoke("write_file", {"path": "native-root.txt", "content": "root"}, "write-root")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertTrue((self.execution / "native-root.txt").is_file())
        self.assertTrue(background.wait_idle(lane="host-jobs", timeout=3))

    def test_managed_queue_pins_directory_before_worker_runs(self):
        invoke, background, store = self.native_runtime()
        release, started = threading.Event(), threading.Event()
        def hold():
            started.set()
            release.wait(5)
        self.addCleanup(release.set)
        background.submit(lane="host-jobs", name="hold", fn=hold)
        self.assertTrue(started.wait(2))
        with batch_wait_budget(.02):
            accepted = invoke("write_file", {"path": "queued.txt", "content": "B"}, "queued-b")
        job = store.get(accepted.state_updates["capability_execution"]["job_id"], owner=HostJobOwner("alice", "s"))
        self.assertEqual(job.payload["call"]["workspace_id"], self.b["workspace_id"])
        self.manage("select", workspace_id=self.a["workspace_id"])
        release.set()
        self.assertTrue(background.wait_idle(lane="host-jobs", timeout=4))
        self.assertTrue((self.b_root / "queued.txt").is_file())
        self.assertFalse((self.a_root / "queued.txt").exists())


    def test_running_command_keeps_admitted_directory_after_selection_changes(self):
        started = self.run_python("from pathlib import Path; import time; "
            "Path('started.txt').write_text(str(Path.cwd())); "
            "time.sleep(.3); Path('finished.txt').write_text(str(Path.cwd()))", background=True)
        state = started.state_updates["capability_execution"]
        self.assertEqual(state["status"], "running", started.followup_context)
        self.manage("select", workspace_id=self.a["workspace_id"])
        status = ExecStatusToolHandler(execution_provider=self.provider).execute(
            call={"run_id": state["run_id"], "wait_seconds": 5}, context=self.context)
        self.assertEqual(status.stream_events[0]["status"], "completed", status.followup_context)
        self.assertEqual((self.b_root / "finished.txt").read_text(), str(self.b_root))
        self.assertFalse((self.a_root / "finished.txt").exists())

    def test_path_registration_and_send_are_pinned_before_queue_without_side_effects(self):
        harness = _Harness(self.root / "materials")
        handlers = [kind(generated_file_service=harness.generated_service, project_workspace_service=self.service)
                    for kind in (ManageGeneratedFileToolHandler, SendFileToolHandler)]
        invoke, background, store = self.native_runtime(handlers)
        release, ready = threading.Event(), threading.Event()
        def hold():
            ready.set()
            release.wait(5)
        self.addCleanup(release.set)
        background.submit(lane="host-jobs", name="hold", fn=hold)
        self.assertTrue(ready.wait(2))
        with patch.object(harness.generated_service, "register_workspace_artifact",
                          wraps=harness.generated_service.register_workspace_artifact) as register:
            job_ids = []
            for handler in handlers:
                options = {"action": "register"} if handler.tool_type == "manage_generated_file" else {}
                with batch_wait_budget(.02):
                    accepted = invoke(handler.tool_type, {"path": "marker.txt", **options}, handler.tool_type)
                job = store.get(accepted.state_updates["capability_execution"]["job_id"], owner=HostJobOwner("alice", "s"))
                job_ids.append(job.job_id)
                self.assertEqual(Path(job.payload["call"]["cwd"]), self.b_root)
            register.assert_not_called()
            self.manage("select", workspace_id=self.a["workspace_id"])
            release.set()
            self.assertTrue(background.wait_idle(lane="host-jobs", timeout=4))
            for job_id in job_ids:
                job = store.get(job_id, owner=HostJobOwner("alice", "s"))
                self.assertEqual(job.status, "succeeded", job)
            self.assertEqual(register.call_count, 2)
            for call in register.call_args_list:
                self.assertEqual(call.kwargs["source"], self.b_root / "marker.txt")
                self.assertEqual(call.kwargs["root"], self.b_root)

    def test_handle_handoff_admission_does_not_require_project_or_rewrite_handle(self):
        handler = SendFileToolHandler(generated_file_service=None)
        call = {"target": "gen_001", "targets": ["gen_001"]}
        self.assertEqual(handler.admit_execution(call=call, context=self.context).call, call)


if __name__ == "__main__":
    unittest.main()
