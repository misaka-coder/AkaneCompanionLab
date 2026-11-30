from __future__ import annotations

import tempfile
import threading
import os
import shlex
import sys
import unittest
from pathlib import Path

from companion_v01.channels.protocol import ClientMode
from companion_v01.execution.runs.models import ExecutionRunOwner, ExecutionRunTerminalEvent
from companion_v01.execution.runs.output import new_run_id
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.jobs.processes import HostExecutionJobRuntime
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.execution import ExecRunToolHandler


def _sleep_command(seconds: float) -> str:
    code = f"import time; time.sleep({seconds})"
    if os.name == "nt":
        executable = str(sys.executable).replace("'", "''")
        return f"& '{executable}' -c '{code}'"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _detached_child_command(seconds: float) -> str:
    """A command that leaves a child holding the stdout/stderr pipes it inherited.

    ``stdout=sys.stdout`` hands the child the very pipe the executor gave the
    command, which is what a Windows ``Start-Process`` launch does to a detached
    grandchild: the command exits while the child keeps the write end open.
    """

    child = "\n".join(("import time", f"time.sleep({seconds})"))
    outer = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}], "
        f'cwd=r"{Path(__file__).resolve().parent}", '
        "stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr); "
        "print('parent complete', flush=True)"
    )
    if os.name == "nt":
        executable = str(sys.executable).replace("'", "''")
        return f"& '{executable}' -c '{outer.replace(chr(39), chr(39) * 2)}'"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(outer)}"


def _context() -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id="profile-a",
        session_id="session-a",
        now_ts=123,
        visual_payload={},
        character_pack_id="reimu",
        current_user_source_id="message-a",
        client_mode=ClientMode.QQ_TEXT.value,
    )


class HostExecutionJobRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HostJobStore(Path(self.temp.name) / "jobs.db")
        self.owner = ExecutionRunOwner("profile-a", "session-a", "local")
        self.job_owner = HostJobOwner("profile-a", "session-a")
        self.published = []
        self.runtime = HostExecutionJobRuntime(
            store=self.store,
            conversation_ref_issuer=lambda _context: "signed-conversation-ref",
            completion_publisher=lambda job: self.published.append(job),
        )
        def cleanup_runtime():
            # These fixtures use synthetic provider observations, not processes.
            for run_id in tuple(self.runtime._runs):
                self.runtime.observe_terminal(self._terminal(run_id, status="cancelled"))
            self.runtime.close()
        self.addCleanup(cleanup_runtime)

    def _begin(self, run_id: str) -> dict:
        return self.runtime.begin(
            run_id=run_id,
            run_owner=self.owner,
            context=_context(),
            argument_fingerprint="sha256:command",
        )

    def _terminal(self, run_id: str, *, status: str = "completed") -> ExecutionRunTerminalEvent:
        return ExecutionRunTerminalEvent(
            run_id=run_id,
            owner=self.owner,
            status=status,
            exit_code=0 if status == "completed" else 1,
            reason="",
            finished_at=130.0,
        )

    def test_short_command_is_durable_but_does_not_publish_duplicate_completion(self) -> None:
        run_id = new_run_id()
        started = self._begin(run_id)

        self.runtime.observe_terminal(self._terminal(run_id))
        self.runtime.observe_start(run_id, status="completed", exit_code=0, reason="")

        job = self.store.get(started["job_id"], owner=self.job_owner)
        self.assertEqual(job.status, "succeeded")
        self.assertEqual(job.completion_status, "silent")
        self.assertEqual(job.payload, {"run_id": run_id, "request_context": {}})
        self.assertEqual(self.published, [])

    def test_running_command_publishes_one_agent_completion(self) -> None:
        run_id = new_run_id()
        started = self._begin(run_id)
        self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")

        self.runtime.observe_terminal(self._terminal(run_id))
        self.runtime.observe_terminal(self._terminal(run_id))

        job = self.store.get(started["job_id"], owner=self.job_owner)
        self.assertEqual(job.status, "succeeded")
        self.assertEqual(job.completion_status, "pending")
        self.assertEqual([item.job_id for item in self.published], [started["job_id"]])
        self.assertIn(run_id, job.result_summary)
        self.assertIn("read_task_output", job.result_summary)

    def test_working_process_completion_and_stop_keep_exact_agent_destination(self) -> None:
        from dataclasses import replace
        from companion_v01.agent.contracts import AgentSessionScope
        from companion_v01.agent.controls.coordinator import TurnCoordinator
        from companion_v01.jobs.agent_sessions import restore_session

        coordinator = TurnCoordinator()
        self.runtime.turn_coordinator = coordinator
        scopes = [AgentSessionScope("subagent_" + name * 32, name, "profile-a", "session-a", "reimu",
            conversation_ref="parent-ref") for name in ("a", "b")]
        contexts = [replace(_context(), agent_session=scope, request_context={
            "actor_stable_id": "qq:101", "authorization_profile_user_id": "guest"}) for scope in scopes]

        async def scenario():
            async with coordinator.hold(scopes[0].agent_id, scopes[0].agent_id, actor_id="qq:101", channel="qq_text") as token:
                started = []
                for context in contexts:
                    run_id = new_run_id()
                    result = self.runtime.begin(run_id=run_id, run_owner=self.owner, context=context,
                                                argument_fingerprint="different-process")
                    self.assertTrue(result["ok"], result)
                    self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")
                    started.append((run_id, result["job_id"]))
                revoked = self.store.revoke_turn(owner=HostJobOwner(scopes[0].agent_id, scopes[0].agent_id), turn_token=token)
                self.assertEqual([job.job_id for job in revoked], [started[0][1]])
                for run_id, _ in started:
                    self.runtime.observe_terminal(self._terminal(run_id))
                first, second = [self.store.get(job_id, owner=self.job_owner) for _, job_id in started]
                self.assertEqual(restore_session(first).agent_id, scopes[0].agent_id)
                self.assertEqual(restore_session(second).agent_id, scopes[1].agent_id)
                self.assertEqual(first.scope_revoked_reason, "parent_turn_stopped")
                self.assertEqual(second.scope_revoked_reason, "")
                self.assertEqual(second.payload["request_context"]["authorization_profile_user_id"], "guest")
                self.assertIn(second.job_id, [job.job_id for job in self.published])

        import asyncio
        asyncio.run(scenario())

    def test_terminal_race_is_armed_after_exec_run_observes_running(self) -> None:
        run_id = new_run_id()
        started = self._begin(run_id)

        self.runtime.observe_terminal(self._terminal(run_id))
        self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")

        job = self.store.get(started["job_id"], owner=self.job_owner)
        self.assertEqual(job.completion_status, "pending")
        self.assertEqual([item.job_id for item in self.published], [started["job_id"]])

    def test_restart_fails_orphaned_process_instead_of_faking_recovery(self) -> None:
        run_id = new_run_id()
        started = self._begin(run_id)
        self.runtime.observe_start(run_id, status="running", exit_code=None, reason="")
        self.assertEqual(self.store.recover_abandoned_claims(), 1)

        recovered = HostExecutionJobRuntime(
            store=self.store,
            conversation_ref_issuer=lambda _context: "signed-conversation-ref",
        ).recover()

        self.assertEqual(recovered, 0)
        job = self.store.get(started["job_id"], owner=self.job_owner)
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.completion_status, "pending")
        self.assertEqual(job.last_error, "host_restart_outcome_unknown")

    def test_missing_conversation_context_prevents_process_admission(self) -> None:
        runtime = HostExecutionJobRuntime(
            store=self.store,
            conversation_ref_issuer=lambda _context: "",
        )
        result = runtime.begin(
            run_id=new_run_id(),
            run_owner=self.owner,
            context=_context(),
            argument_fingerprint="sha256:command",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "job_conversation_context_unavailable")

    def test_real_executor_running_result_reaches_shared_completion_publisher(self) -> None:
        from dataclasses import replace
        from companion_v01.agent.contracts import AgentSessionScope
        from companion_v01.jobs.agent_sessions import restore_session
        workspace = Path(self.temp.name) / "workspace"
        workspace.mkdir()
        provider = TrustedLocalExecutor(
            workspace_root=workspace,
            run_log_dir=Path(self.temp.name) / "runlogs",
        )
        published = []
        completed = threading.Event()
        runtime = HostExecutionJobRuntime(
            store=self.store,
            conversation_ref_issuer=lambda _context: "signed-conversation-ref",
            completion_publisher=lambda job: (published.append(job), completed.set()),
        )
        runtime.bind_provider(provider)
        handler = ExecRunToolHandler(execution_provider=provider)
        handler.bind_job_runtime(runtime)

        scope = AgentSessionScope("subagent_" + "a" * 32, "工作", "profile-a", "session-a", "reimu",
                                  conversation_ref="signed-conversation-ref")
        context = replace(_context(), agent_session=scope)
        result = handler._execute_command(
            provider,
            {
                "type": "run_command",
                "command": _sleep_command(1.5),
                "initial_wait_seconds": 1,
            },
            context,
        )

        self.assertEqual(result.stream_events[0]["status"], "running")
        self.assertTrue(completed.wait(timeout=4.0))
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0].status, "succeeded")
        self.assertEqual(restore_session(published[0]), scope)
        self.assertTrue(handler._owner(context).session_id.endswith(scope.agent_id))
        self.assertEqual(
            published[0].payload["run_id"],
            result.state_updates["capability_execution"]["run_id"],
        )

    def test_detached_child_run_notifies_success_with_the_open_stream_reason(self) -> None:
        workspace = Path(self.temp.name) / "detached-workspace"
        workspace.mkdir()
        provider = TrustedLocalExecutor(
            workspace_root=workspace,
            run_log_dir=Path(self.temp.name) / "detached-runlogs",
        )
        self.addCleanup(provider.request_shutdown)
        published = []
        completed = threading.Event()
        runtime = HostExecutionJobRuntime(
            store=self.store,
            conversation_ref_issuer=lambda _context: "signed-conversation-ref",
            completion_publisher=lambda job: (published.append(job), completed.set()),
        )
        runtime.bind_provider(provider)
        handler = ExecRunToolHandler(execution_provider=provider)
        handler.bind_job_runtime(runtime)

        result = handler._execute_command(
            provider,
            {
                "type": "run_command",
                "command": _detached_child_command(10.0),
                "initial_wait_seconds": 1,
            },
            _context(),
        )

        self.assertEqual(result.stream_events[0]["status"], "running")
        self.assertTrue(completed.wait(timeout=15.0))
        self.assertEqual(len(published), 1)
        # A child holding the inherited pipe must not turn this into a failure
        # notification: the command itself exited 0.
        self.assertEqual(published[0].status, "succeeded")
        self.assertIn("status=completed", published[0].result_summary)
        self.assertIn("output_open_after_exit", published[0].result_summary)


if __name__ == "__main__":
    unittest.main()
