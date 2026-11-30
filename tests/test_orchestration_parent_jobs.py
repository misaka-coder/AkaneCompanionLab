from __future__ import annotations

import os
import shlex
import shutil
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from capcore import PermissionDecision

from companion_v01.agent.controls.work import TaskWork
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.protocol import ClientMode
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.processes import HostExecutionJobRuntime
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.tools.contracts import (
    ParentTaskScope,
    TaskExecutionScope,
    ToolExecutionContext,
    ToolExecutionResult,
)
from companion_v01.tools.handlers.execution import (
    ExecRunToolHandler,
    ExecStatusToolHandler,
)
from companion_v01.tools.protocol.references import reference_scope, resolve_task_call
from companion_v01.tools.scheduling.wait import batch_wait_budget, detach_wait_budget, foreground_wait_seconds


def _sleep_command(seconds: float) -> str:
    code = f'import time; time.sleep({seconds}); print("child_done", flush=True)'
    if os.name == "nt":
        executable = str(sys.executable).replace("'", "''")
        return f"& '{executable}' -c '{code}'"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


class _Broker:
    def execute_server_local(self, **kwargs: Any) -> SimpleNamespace:
        try:
            return SimpleNamespace(status="succeeded", reason="", result=kwargs["dispatch"]())
        except Exception as exc:
            return SimpleNamespace(status="failed", reason=type(exc).__name__, result=None)


class _Engine:
    def __init__(self, handlers: dict[str, Any]) -> None:
        self.handlers = handlers
        self.executor_broker = _Broker()
        self._live_task_work: dict[str, Any] = {}

    @staticmethod
    def _resolve_client_protocol_context(payload: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(effective_mode=payload.get("client_mode"))

    def _resolve_tool_handlers(self, **_kwargs: Any) -> dict[str, Any]:
        return dict(self.handlers)

    @staticmethod
    def _tool_hook_result_status(result: ToolExecutionResult) -> tuple[str, str]:
        cap = result.capability_result
        if cap is not None and cap.is_error:
            status = str(cap.status or "").strip().lower()
            hook_status = "cancelled" if status == "cancelled" else "failed"
            return hook_status, str(cap.reason or status or "error")
        for event in list(result.stream_events or []):
            if isinstance(event, dict) and str(event.get("status") or "").strip().lower() == "cancelled":
                return "cancelled", str(event.get("reason") or "cancelled")
        if "<tool_use_error>" in str(result.followup_context or ""):
            return "failed", "tool_use_error"
        return "succeeded", ""


def _context(
    *,
    execution_scope: TaskExecutionScope | None = None,
    parent_task_scope: ParentTaskScope | None = None,
    result_consumer: str = "model",
) -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id="profile-a",
        session_id="session-a",
        now_ts=1000,
        visual_payload={},
        character_pack_id="cecilia",
        current_user_source_id="message-a",
        client_mode=ClientMode.QQ_TEXT.value,
        request_context={"actor_stable_id": "qq:master1", "group_id": 88},
        execution_scope=execution_scope,
        parent_task_scope=parent_task_scope,
        result_consumer=result_consumer,
    )


def _shutdown_executor(executor: TrustedLocalExecutor) -> None:
    executor.request_shutdown()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with executor._lock:
            active = bool(executor._procs or executor._logs)
        if not active:
            break
        time.sleep(0.02)
    # Give Windows a brief moment to release child process CWD handles before rmtree.
    if os.name == "nt":
        time.sleep(0.05)


def _make_temp_dir(test_case: unittest.TestCase) -> str:
    path = tempfile.mkdtemp()

    def _cleanup() -> None:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                shutil.rmtree(path)
                return
            except PermissionError:
                time.sleep(0.05)
        shutil.rmtree(path, ignore_errors=True)

    test_case.addCleanup(_cleanup)
    return path


class OrchestrationParentJobsTests(unittest.TestCase):
    def test_parent_job_detaches_after_8s_while_detached_child_completes_without_duplicate_notification(self) -> None:
        temp_dir = _make_temp_dir(self)
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 4})
        published: list[str] = []
        exec_published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=5.0))

        workspace = Path(temp_dir) / "workspace"
        workspace.mkdir()
        executor = TrustedLocalExecutor(
            workspace_root=workspace,
            run_log_dir=Path(temp_dir) / "runlogs",
        )
        self.addCleanup(lambda: _shutdown_executor(executor))
        exec_runtime = HostExecutionJobRuntime(
            store=store,
            conversation_ref_issuer=lambda _ctx: "conv-ref-parent-test",
            completion_publisher=lambda job: exec_published.append(job.job_id),
        )
        exec_runtime.bind_provider(executor)
        self.addCleanup(exec_runtime.close)

        run_handler = ExecRunToolHandler(execution_provider=executor)
        run_handler._permission_decision = lambda *_a, **_kw: PermissionDecision(
            allowed=True,
            requires_user_decision=False,
            mode="trusted_auto_allow",
            reason="test_fixture",
        )
        status_handler = ExecStatusToolHandler(execution_provider=executor)
        run_handler.bind_job_runtime(exec_runtime)
        status_handler.bind_job_runtime(exec_runtime)

        child_seen: dict[str, Any] = {}

        class _ChildToolHandler:
            tool_type = "child_long_tool"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                child_seen["remaining_in_child"] = foreground_wait_seconds(30.0)
                time.sleep(0.35)
                return ToolExecutionResult(
                    tool_type=self.tool_type,
                    followup_context="child_long_tool_done",
                )

        child_handler = _ChildToolHandler()

        class _ParentOrchHandler:
            tool_type = "capability_exec"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                parent_work = TaskWork()
                parent_scope = ParentTaskScope(
                    task_id=context.invocation_id or "orch_parent",
                    pending_work=parent_work,
                )
                child_ctx = replace(
                    context,
                    parent_task_scope=parent_scope,
                    result_consumer="program",
                )
                try:
                    # Sleep past the outer 8.05s batch wait budget first.
                    time.sleep(8.15)
                    # Inherited batch deadline is now expired (0.0s).
                    child_seen["inherited_remaining_after_8s"] = foreground_wait_seconds(30.0)
                    with detach_wait_budget():
                        child_seen["detached_remaining"] = foreground_wait_seconds(30.0)
                        child_job_res = runtime.invoke(
                            handler=child_handler,
                            capability_id="child_long_tool",
                            invocation_id="child_inv_1",
                            call={"type": "child_long_tool"},
                            context=child_ctx,
                            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
                        )
                        cmd_res = run_handler.execute(
                            call={
                                "type": "run_command",
                                "command": _sleep_command(0.3),
                                "cwd": str(workspace),
                                "background": True,
                            },
                            context=child_ctx,
                        )
                        cmd_ref = cmd_res.state_updates["capability_execution"]["task_ref"]
                        child_seen["cmd_ref"] = cmd_ref
                        child_seen["cmd_run_id"] = cmd_res.state_updates["capability_execution"]["run_id"]
                        # Wait for child command via read_task_output with the same ref.
                        final_cmd = status_handler.execute(
                            call={"type": "read_task_output", "task_ref": cmd_ref, "wait_seconds": 5},
                            context=child_ctx,
                        )
                        child_seen["cmd_status"] = final_cmd.state_updates["capability_execution"]["status"]
                        child_seen["child_job_context"] = child_job_res.followup_context
                    return ToolExecutionResult(
                        tool_type=self.tool_type,
                        followup_context=f"parent_done:{child_job_res.followup_context}:{child_seen['cmd_status']}",
                    )
                finally:
                    parent_work.close()
                    parent_work.finish()

        parent_handler = _ParentOrchHandler()
        handlers = {
            "capability_exec": parent_handler,
            "child_long_tool": child_handler,
        }
        engine = _Engine(handlers)
        runtime = HostToolJobRuntime(
            engine=engine,
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-parent-test",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )

        outer_ctx = _context()
        started_at = time.monotonic()
        with batch_wait_budget(8.05):
            outer_res = runtime.invoke(
                handler=parent_handler,
                capability_id="capability_exec",
                invocation_id="parent_inv_8s",
                call={"type": "capability_exec"},
                context=outer_ctx,
                dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            )
        elapsed = time.monotonic() - started_at

        # Parent detached at ~8.05s and returned an accepted running task_ref to the outer caller.
        self.assertGreaterEqual(elapsed, 7.9)
        self.assertLess(elapsed, 8.6)
        parent_exec_state = outer_res.state_updates["capability_execution"]
        self.assertEqual(parent_exec_state["status"], "accepted")
        self.assertEqual(parent_exec_state["job_status"], "running")
        parent_job_id = parent_exec_state["job_id"]
        parent_ref = parent_exec_state["task_ref"]

        # Wait for parent background job and any completion publication to settle.
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=5.0))
        self.assertTrue(runner.wait_idle(lane="host-job-completions", timeout=5.0))

        # Child saw expired deadline (0.0) before detach, then full 30.0 after detach_wait_budget().
        self.assertEqual(child_seen["inherited_remaining_after_8s"], 0.0)
        self.assertEqual(child_seen["detached_remaining"], 30.0)
        self.assertEqual(child_seen["remaining_in_child"], 30.0)
        self.assertEqual(child_seen["child_job_context"], "child_long_tool_done")
        self.assertEqual(child_seen["cmd_status"], "completed")

        # Only the parent job published one terminal completion; child jobs/processes stayed silent.
        self.assertEqual(published, [parent_job_id])
        self.assertEqual(exec_published, [])

        # Parent job outcome is readable via task_control with its task_ref.
        read_parent = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": parent_ref},
            context=outer_ctx,
        )
        self.assertEqual(read_parent.state_updates["capability_execution"]["status"], "succeeded")
        self.assertIn("parent_done:child_long_tool_done:completed", read_parent.followup_context)

        # Child cmd_ref minted inside child_ctx resolves cleanly in outer_ctx (reference_scope unchanged).
        resolved_from_outer = resolve_task_call(store, outer_ctx, {"task_ref": child_seen["cmd_ref"]})
        self.assertTrue(child_seen["cmd_run_id"])
        self.assertEqual(resolved_from_outer["run_id"], child_seen["cmd_run_id"])

    def test_child_host_job_is_silent_current_turn_and_preserves_reference_scope(self) -> None:
        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 2})
        published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=3.0))

        class _ChildHandler:
            tool_type = "generate_image"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="child_ok")

        child_handler = _ChildHandler()
        engine = _Engine({"generate_image": child_handler})
        runtime = HostToolJobRuntime(
            engine=engine,
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-scope",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )
        owner = HostJobOwner("profile-a", "session-a")

        # Case 1: Model-turn outer context (execution_scope=None) -> no task_scope written.
        model_outer_ctx = _context(execution_scope=None)
        model_parent_work = TaskWork()
        model_child_ctx = replace(
            model_outer_ctx,
            parent_task_scope=ParentTaskScope(task_id="orch_model_parent", pending_work=model_parent_work),
            result_consumer="program",
        )
        self.assertEqual(reference_scope(model_child_ctx), reference_scope(model_outer_ctx))
        res_model = runtime.invoke(
            handler=child_handler,
            capability_id="generate_image",
            invocation_id="child_model_scope_inv",
            call={"type": "generate_image", "background": True},
            context=model_child_ctx,
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        model_child_job_id = res_model.state_updates["capability_execution"]["job_id"]
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))
        model_child_job = store.get(model_child_job_id, owner=owner)
        self.assertIsNotNone(model_child_job)
        self.assertEqual(model_child_job.completion_mode, "silent")
        self.assertEqual(model_child_job.memory_mode, "current_turn")
        self.assertNotIn("task_scope", model_child_job.payload)
        self.assertEqual(model_child_job.payload.get("parent_task_id"), "orch_model_parent")

        # Case 2: Outer TaskExecutionScope -> execution_scope preserved intact & reference_scope matches.
        outer_work = TaskWork()
        engine._live_task_work["outer_task_1"] = outer_work
        outer_task_scope = TaskExecutionScope(working_directory=temp_dir, task_id="outer_task_1")
        outer_ctx = _context(execution_scope=outer_task_scope)
        parent_work = TaskWork()
        child_ctx = replace(
            outer_ctx,
            parent_task_scope=ParentTaskScope(task_id="orch_parent_1", pending_work=parent_work),
            result_consumer="program",
        )
        self.assertEqual(reference_scope(child_ctx), reference_scope(outer_ctx))

        res = runtime.invoke(
            handler=child_handler,
            capability_id="generate_image",
            invocation_id="child_scope_inv",
            call={"type": "generate_image", "background": True},
            context=child_ctx,
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        child_job_id = res.state_updates["capability_execution"]["job_id"]
        child_ref = res.state_updates["capability_execution"]["task_ref"]
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))
        self.assertTrue(runner.wait_idle(lane="host-job-completions", timeout=3.0))

        job = store.get(child_job_id, owner=owner)
        self.assertIsNotNone(job)
        self.assertEqual(job.completion_mode, "silent")
        self.assertEqual(job.memory_mode, "current_turn")
        self.assertEqual(job.payload.get("task_scope", {}).get("task_id"), "outer_task_1")
        self.assertEqual(job.payload.get("parent_task_id"), "orch_parent_1")
        self.assertEqual(published, [])
        # Explicit publish_completion must still ignore silent+current_turn jobs.
        self.assertEqual(runtime.publish_completion(job)["status"], "ignored")

        # Child task_ref is resolvable from outer_ctx and acknowledged on parent_work when read.
        self.assertIn(child_job_id, parent_work.pending_ids)
        resolved = resolve_task_call(store, outer_ctx, {"task_ref": child_ref})
        self.assertEqual(resolved["run_id"], child_job_id)
        read_res = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": child_ref},
            context=child_ctx,
        )
        self.assertIn("child_ok", read_res.followup_context)
        self.assertNotIn(child_job_id, parent_work.pending_ids)

    def test_parent_task_work_stop_and_close_cascade_cancel_child_host_job_and_process(self) -> None:
        temp_dir = _make_temp_dir(self)
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 2})
        published: list[str] = []
        exec_published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=5.0))

        started = threading.Event()
        observed_cancel = threading.Event()

        class _CancellableChildHandler:
            tool_type = "slow_tool"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                started.set()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if context.cancel_requested and context.cancel_requested():
                        observed_cancel.set()
                        return ToolExecutionResult(
                            tool_type=self.tool_type,
                            followup_context="cancelled_early",
                            stream_events=[{"type": "tool_execution_failed", "status": "cancelled", "reason": "cancelled_early"}],
                        )
                    time.sleep(0.02)
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="completed_slow")

        workspace = Path(temp_dir) / "workspace"
        workspace.mkdir()
        executor = TrustedLocalExecutor(
            workspace_root=workspace,
            run_log_dir=Path(temp_dir) / "runlogs",
        )
        self.addCleanup(lambda: _shutdown_executor(executor))
        exec_runtime = HostExecutionJobRuntime(
            store=store,
            conversation_ref_issuer=lambda _ctx: "conv-ref-cancel",
            completion_publisher=lambda job: exec_published.append(job.job_id),
        )
        exec_runtime.bind_provider(executor)
        self.addCleanup(exec_runtime.close)
        run_handler = ExecRunToolHandler(execution_provider=executor)
        run_handler._permission_decision = lambda *_a, **_kw: PermissionDecision(
            allowed=True,
            requires_user_decision=False,
            mode="trusted_auto_allow",
            reason="test_fixture",
        )
        status_handler = ExecStatusToolHandler(execution_provider=executor)
        run_handler.bind_job_runtime(exec_runtime)
        status_handler.bind_job_runtime(exec_runtime)

        cancel_handler = _CancellableChildHandler()
        runtime = HostToolJobRuntime(
            engine=_Engine({"slow_tool": cancel_handler}),
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-cancel",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )

        parent_work = TaskWork()
        child_ctx = _context(
            parent_task_scope=ParentTaskScope(task_id="orch_cancel_parent", pending_work=parent_work),
            result_consumer="program",
        )

        child_job = runtime.invoke(
            handler=cancel_handler,
            capability_id="slow_tool",
            invocation_id="slow_child_1",
            call={"type": "slow_tool", "background": True},
            context=child_ctx,
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        child_job_id = child_job.state_updates["capability_execution"]["job_id"]
        self.assertTrue(started.wait(timeout=2.0))

        cmd_res = run_handler.execute(
            call={
                "type": "run_command",
                "command": _sleep_command(20.0),
                "cwd": str(workspace),
                "background": True,
            },
            context=child_ctx,
        )
        run_id = cmd_res.state_updates["capability_execution"]["run_id"]
        cmd_ref = cmd_res.state_updates["capability_execution"]["task_ref"]

        self.assertIn(child_job_id, parent_work.pending_ids)
        self.assertIn(run_id, parent_work.pending_ids)
        # Child run_command must NOT register a wakeup job in HostExecutionJobRuntime.
        self.assertNotIn(run_id, exec_runtime._runs)

        stop_result = parent_work.control("stop")
        self.assertTrue(stop_result["ok"])
        self.assertTrue(observed_cancel.wait(timeout=3.0))
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))
        self.assertTrue(runner.wait_idle(lane="host-job-completions", timeout=3.0))

        unconfirmed = parent_work.close()
        self.assertEqual(unconfirmed, [])

        owner = HostJobOwner("profile-a", "session-a")
        stored_job = store.get(child_job_id, owner=owner)
        self.assertIsNotNone(stored_job)
        self.assertEqual(stored_job.status, "cancelled")

        status_res = status_handler.execute(
            call={"type": "read_task_output", "task_ref": cmd_ref},
            context=child_ctx,
        )
        self.assertEqual(status_res.state_updates["capability_execution"]["status"], "cancelled")
        self.assertEqual(published, [])
        self.assertEqual(exec_published, [])

    def test_silent_timeline_still_publishes_and_model_owner_admission_preserved(self) -> None:
        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 2})
        published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=3.0))

        class _NormalHandler:
            tool_type = "generate_image"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="normal_done")

        normal_handler = _NormalHandler()
        runtime = HostToolJobRuntime(
            engine=_Engine({"generate_image": normal_handler}),
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-normal",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )

        # 1. Normal model-owned background job still admits as agent and publishes once.
        model_res = runtime.invoke(
            handler=normal_handler,
            capability_id="generate_image",
            invocation_id="normal_model_inv",
            call={"type": "generate_image", "background": True},
            context=_context(),
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        self.assertIsNone(model_res.capability_result)
        normal_job_id = model_res.state_updates["capability_execution"]["job_id"]
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))
        self.assertTrue(runner.wait_idle(lane="host-job-completions", timeout=3.0))
        owner = HostJobOwner("profile-a", "session-a")
        normal_job = store.get(normal_job_id, owner=owner)
        self.assertEqual(normal_job.completion_mode, "agent")
        self.assertEqual(published, [normal_job_id])

        # 2. A durable silent+timeline job is NOT blocked by silent+current_turn gating.
        timeline_created = store.create(
            owner=owner,
            capability_source="tool",
            capability_id="generate_image",
            idempotency_key="timeline_only_key",
            argument_fingerprint="sha256:timeline",
            channel=ClientMode.QQ_TEXT.value,
            character_pack_id="cecilia",
            completion_mode="silent",
            memory_mode="timeline",
            payload={"call": {"type": "generate_image"}},
        )
        timeline_id = timeline_created["job_id"]
        claim = store.claim_next(worker_id="timeline-worker")
        self.assertEqual(claim["status"], "running")
        self.assertEqual(claim["job"].job_id, timeline_id)
        store.succeed(
            timeline_id,
            claim_token=claim["claim_token"],
            result_summary="timeline_ok",
        )
        timeline_job = store.get(timeline_id, owner=owner)
        self.assertEqual(timeline_job.completion_status, "pending")
        publish_receipt = runtime.publish_completion(timeline_job)
        self.assertTrue(publish_receipt["ok"])
        self.assertTrue(runner.wait_idle(lane="host-job-completions", timeout=3.0))
        self.assertEqual(published, [normal_job_id, timeline_id])

    def test_program_consumer_receives_capability_result_on_accepted_failures_and_controls(self) -> None:
        from companion_v01.jobs.tools.receipts import (
            _job_accepted_result,
            _job_failure_result,
            _registered_failure_result,
        )

        program_ctx = _context(
            parent_task_scope=ParentTaskScope(task_id="orch_prog_1"),
            result_consumer="program",
        )
        model_ctx = _context(result_consumer="model")

        accepted_prog = _job_accepted_result(
            "generate_image",
            job_id="job_1",
            duplicate=False,
            job_status="queued",
            task_ref="task1",
            context=program_ctx,
        )
        self.assertIsNotNone(accepted_prog.capability_result)
        self.assertFalse(accepted_prog.capability_result.is_error)
        self.assertEqual(accepted_prog.capability_result.status, "accepted")
        self.assertEqual(accepted_prog.capability_result.content["task_ref"], "task1")
        self.assertEqual(accepted_prog.capability_result.content["job_status"], "queued")
        self.assertIsNone(
            _job_accepted_result(
                "generate_image",
                job_id="job_1",
                duplicate=False,
                job_status="queued",
                task_ref="task1",
                context=model_ctx,
            ).capability_result
        )

        failed_prog = _job_failure_result("generate_image", "bad_input", context=program_ctx)
        self.assertIsNotNone(failed_prog.capability_result)
        self.assertTrue(failed_prog.capability_result.is_error)
        self.assertEqual(failed_prog.capability_result.status, "failed")
        self.assertEqual(failed_prog.capability_result.reason, "bad_input")
        self.assertEqual(failed_prog.capability_result.content["status"], "failed")
        self.assertIsNone(_job_failure_result("generate_image", "bad_input", context=model_ctx).capability_result)

        reg_failed_prog = _registered_failure_result(
            "generate_image",
            job_id="job_1",
            job=None,
            reason="schedule_failed",
            context=program_ctx,
        )
        self.assertIsNotNone(reg_failed_prog.capability_result)
        self.assertTrue(reg_failed_prog.capability_result.is_error)
        self.assertEqual(reg_failed_prog.capability_result.status, "failed")
        self.assertEqual(reg_failed_prog.capability_result.content["job_id"], "job_1")
        self.assertIsNone(
            _registered_failure_result(
                "generate_image",
                job_id="job_1",
                job=None,
                reason="schedule_failed",
                context=model_ctx,
            ).capability_result
        )

        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(lambda: runner.close(timeout=3.0))
        release = threading.Event()
        self.addCleanup(release.set)

        class _SlowHandler:
            tool_type = "generate_image"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                release.wait(timeout=3.0)
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="done")

        handler = _SlowHandler()
        runtime = HostToolJobRuntime(
            engine=_Engine({"generate_image": handler}),
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-prog",
            terminal_callback=lambda _job: True,
        )

        accepted = runtime.invoke(
            handler=handler,
            capability_id="generate_image",
            invocation_id="prog_bg_1",
            call={"type": "generate_image", "background": True},
            context=program_ctx,
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        self.assertIsNotNone(accepted.capability_result)
        self.assertEqual(accepted.capability_result.status, "accepted")
        task_ref = accepted.capability_result.content["task_ref"]

        still_running = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": task_ref},
            context=program_ctx,
        )
        self.assertIsNotNone(still_running.capability_result)
        self.assertEqual(still_running.capability_result.status, still_running.state_updates["capability_execution"]["status"])

        unknown = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": "task999"},
            context=program_ctx,
        )
        self.assertIsNotNone(unknown.capability_result)
        self.assertTrue(unknown.capability_result.is_error)
        self.assertEqual(unknown.capability_result.status, "unknown")

        release.set()
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))

    def test_record_completed_child_is_terminal_isolated_and_readable_via_read_task_output(self) -> None:
        from capcore import CapabilityResult
        from companion_v01.agent.contracts import AgentSessionScope

        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 1})
        published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=3.0))

        engine = _Engine({})
        outer_work = TaskWork()
        engine._live_task_work["outer_task_sync"] = outer_work
        runtime = HostToolJobRuntime(
            engine=engine,
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-sync-child",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )

        outer_ctx = replace(
            _context(execution_scope=TaskExecutionScope(working_directory=temp_dir, task_id="outer_task_sync")),
            agent_session=AgentSessionScope(
                agent_id="agent_sync_1",
                label="sync",
                parent_profile_user_id="profile-a",
                parent_session_id="session-a",
                parent_character_pack_id="cecilia",
                conversation_ref="agent:agent_sync_1",
            ),
        )
        parent_scope = ParentTaskScope(task_id="orch_sync_parent")

        raw_result = ToolExecutionResult(
            tool_type="read_file",
            followup_context="line_1\nline_2\nraw_sync_evidence",
            state_updates={"capability_execution": {"tool_type": "read_file", "status": "succeeded", "extra": 42}},
            capability_result=CapabilityResult(
                is_error=False,
                status="ok",
                content={"text": "raw_sync_evidence", "lines": 3},
                value={"text": "raw_sync_evidence", "lines": 3},
            ),
        )
        receipt = runtime.record_completed_child(
            context=outer_ctx,
            capability_id="read_file",
            call={"type": "read_file", "path": "notes.txt"},
            result=raw_result,
            status="completed",
            invocation_id="sync_call_1",
            parent_task_scope=parent_scope,
        )
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["status"], "succeeded")
        self.assertFalse(receipt["duplicate"])
        job_id = receipt["job_id"]
        task_ref = receipt["task_ref"]

        # Duplicate idempotent recording reuses the exact same terminal record.
        dup_receipt = runtime.record_completed_child(
            context=outer_ctx,
            capability_id="read_file",
            call={"type": "read_file", "path": "notes.txt"},
            result=raw_result,
            status="completed",
            invocation_id="sync_call_1",
            parent_task_scope=parent_scope,
        )
        self.assertTrue(dup_receipt["ok"])
        self.assertTrue(dup_receipt["duplicate"])
        self.assertEqual(dup_receipt["job_id"], job_id)

        # Must NEVER enter queued / be claimed by workers / trigger wakeup notifications.
        self.assertEqual(store.pending_job_ids(), [])
        self.assertEqual(store.claim_next(worker_id="probe-worker")["status"], "idle")
        self.assertEqual(store.pending_completions(), [])
        self.assertEqual(published, [])

        stored = store.get(job_id, owner=HostJobOwner("profile-a", "session-a"))
        self.assertIsNotNone(stored)
        self.assertEqual(stored.status, "succeeded")
        self.assertEqual(stored.completion_mode, "silent")
        self.assertEqual(stored.memory_mode, "current_turn")
        self.assertEqual(stored.payload.get("parent_task_id"), "orch_sync_parent")
        self.assertEqual((stored.payload.get("task_scope") or {}).get("task_id"), "outer_task_sync")

        # Readable via existing read_task_output from outer_ctx (and program consumer).
        read_res = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": task_ref},
            context=replace(outer_ctx, result_consumer="program", parent_task_scope=parent_scope),
        )
        self.assertIn("raw_sync_evidence", read_res.followup_context)
        self.assertIsNotNone(read_res.capability_result)
        self.assertIn("raw_sync_evidence", read_res.capability_result.value["output"])

        # Failed child recording also works atomically.
        failed_receipt = runtime.record_completed_child(
            context=outer_ctx,
            capability_id="web_search",
            call={"type": "web_search", "query": "x"},
            result=ToolExecutionResult(tool_type="web_search", followup_context="<tool_use_error>net_down</tool_use_error>"),
            status="failed",
            last_error="net_down",
            invocation_id="sync_call_fail",
            parent_task_scope=parent_scope,
        )
        self.assertTrue(failed_receipt["ok"])
        self.assertEqual(failed_receipt["status"], "failed")
        self.assertEqual(store.claim_next(worker_id="probe-worker")["status"], "idle")

        # Isolation checks: mismatched owner, actor, task_scope, and agent_session cannot read it.
        wrong_owner = replace(outer_ctx, profile_user_id="profile-b")
        wrong_actor = replace(outer_ctx, request_context={"actor_stable_id": "qq:other", "group_id": 88})
        wrong_task = replace(outer_ctx, execution_scope=TaskExecutionScope(working_directory=temp_dir, task_id="other_task"))
        wrong_agent = replace(
            outer_ctx,
            agent_session=AgentSessionScope(
                agent_id="agent_other",
                label="other",
                parent_profile_user_id="profile-a",
                parent_session_id="session-a",
                parent_character_pack_id="cecilia",
                conversation_ref="agent:agent_other",
            ),
        )
        for foreign_ctx in (wrong_owner, wrong_actor, wrong_task, wrong_agent):
            foreign_read = runtime.task_control(
                tool_type="read_task_output",
                call={"task_ref": task_ref},
                context=replace(foreign_ctx, result_consumer="program"),
            )
            self.assertIsNotNone(foreign_read.capability_result)
            self.assertTrue(foreign_read.capability_result.is_error)
            self.assertEqual(foreign_read.capability_result.status, "unknown")

    def test_program_read_task_output_populates_capability_result_on_terminal_fallback_and_repaging(self) -> None:
        from capcore import CapabilityResult

        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(lambda: runner.close(timeout=3.0))

        class _ExplodingHandler:
            tool_type = "boom_tool"

            @staticmethod
            def tool_spec() -> SimpleNamespace:
                return SimpleNamespace(execution_class="long_task")

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                raise RuntimeError("boom_worker_crash")

        handler = _ExplodingHandler()
        runtime = HostToolJobRuntime(
            engine=_Engine({"boom_tool": handler}),
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-repaging",
            terminal_callback=lambda _job: True,
        )
        prog_ctx = _context(parent_task_scope=ParentTaskScope(task_id="orch_p"), result_consumer="program")

        # 1. Worker crash leaves job.result without capability_result -> read_task_output synthesizes error CapabilityResult.
        accepted = runtime.invoke(
            handler=handler,
            capability_id="boom_tool",
            invocation_id="boom_1",
            call={"type": "boom_tool", "background": True},
            context=prog_ctx,
            dispatch=lambda ctx, c, h: h.execute(call=c, context=ctx),
            background=True,
        )
        boom_ref = accepted.capability_result.content["task_ref"]
        self.assertTrue(runner.wait_idle(lane="host-jobs", timeout=3.0))
        boom_read = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": boom_ref},
            context=prog_ctx,
        )
        self.assertIsNotNone(boom_read.capability_result)
        # Query success and target execution failure are separate facts.
        self.assertFalse(boom_read.capability_result.is_error)
        self.assertEqual(boom_read.capability_result.status, "ok")
        self.assertEqual(boom_read.capability_result.value["status"], "failed")
        self.assertEqual(boom_read.capability_result.content["task_ref"], boom_ref)

        # 2. Large completed child output sliced with output_view updates CapabilityResult with output + next_cursor.
        long_body = "\n".join(f"row_{i}" for i in range(1, 25))
        recorded = runtime.record_completed_child(
            context=prog_ctx,
            capability_id="long_reader",
            call={"type": "long_reader"},
            result=ToolExecutionResult(
                tool_type="long_reader",
                followup_context=long_body,
                capability_result=CapabilityResult(
                    is_error=False,
                    status="ok",
                    content={"status": "ok", "rows": 24},
                    value={"status": "ok", "rows": 24},
                ),
            ),
            status="completed",
            invocation_id="long_read_1",
        )
        long_ref = recorded["task_ref"]
        paged_read = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": long_ref, "output_view": "range", "start_line": 1, "line_count": 5},
            context=prog_ctx,
        )
        self.assertIsNotNone(paged_read.capability_result)
        self.assertFalse(paged_read.capability_result.is_error)
        self.assertIn("row_1", paged_read.capability_result.content["output"])
        self.assertIsNotNone(paged_read.capability_result.content.get("next_cursor"))
        self.assertEqual(
            paged_read.capability_result.value["next_cursor"],
            paged_read.state_updates["capability_execution"]["next_cursor"],
        )

        # 3. Unknown task_ref passes context into reference_error_result for program consumer.
        bad_ref = runtime.task_control(
            tool_type="read_task_output",
            call={"task_ref": "task999"},
            context=prog_ctx,
        )
        self.assertIsNotNone(bad_ref.capability_result)
        self.assertTrue(bad_ref.capability_result.is_error)
        self.assertEqual(bad_ref.capability_result.status, "unknown")

    def test_program_direct_foreground_dispatch_propagates_job_identity_and_avoids_duplicate_recording(self) -> None:
        from capcore import CapabilityResult, CapabilityToolSpec, validate_tool_spec_result
        from companion_v01.engine_services.tool_hooks import ToolHooksMixin
        from companion_v01.execution.broker.service import ExecutorBroker
        from companion_v01.tools.contracts import BaseToolHandler
        from companion_v01.tools.execution.dispatch import execute_tool_invocation
        from companion_v01.tools.handlers.execution import ExecStatusToolHandler
        from companion_v01.tools.protocol.invocation import ToolInvocation

        temp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(temp_ctx.cleanup)
        temp_dir = temp_ctx.name
        store = HostJobStore(Path(temp_dir) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 2})
        published: list[str] = []
        self.addCleanup(lambda: runner.close(timeout=3.0))

        class _StrictSchemaSyncTool(BaseToolHandler):
            tool_type = "demo.strict_sync"

            def tool_spec(self) -> CapabilityToolSpec:
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Strict sync tool",
                    description="Returns strict schema value without job metadata.",
                    input_schema={
                        "type": "object",
                        "properties": {"n": {"type": "integer"}},
                        "required": ["n"],
                        "additionalProperties": False,
                    },
                    output_schema={
                        "type": "object",
                        "properties": {"count": {"type": "integer"}},
                        "required": ["count"],
                        "additionalProperties": False,
                    },
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop", "qq"),
                    execution_class="sync",
                    idempotency="read_only",
                )

            def normalize_call(self, value: dict[str, Any]) -> dict[str, Any] | None:
                if isinstance(value, dict) and value.get("type") == self.tool_type:
                    return {"type": self.tool_type, "n": int(value.get("n", 0))}
                return None

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                payload = {"count": int(call["n"])}
                return ToolExecutionResult(
                    tool_type=self.tool_type,
                    followup_context=f"STRICT_RAW_COUNT={payload['count']}",
                    state_updates={"custom": 1},
                    capability_result=CapabilityResult(
                        is_error=False,
                        status="ok",
                        content=payload,
                        value=payload,
                    ),
                )

        class _NoContractTool(BaseToolHandler):
            tool_type = "demo.no_contract"

            def tool_spec(self) -> CapabilityToolSpec:
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="No contract tool",
                    description="Omits CapabilityResult.",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop", "qq"),
                    execution_class="sync",
                    idempotency="read_only",
                )

            def normalize_call(self, value: dict[str, Any]) -> dict[str, Any] | None:
                return {"type": self.tool_type} if isinstance(value, dict) else None

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="plain_text_only")

        class _CrashingTool(BaseToolHandler):
            tool_type = "demo.crash_sync"

            def tool_spec(self) -> CapabilityToolSpec:
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Crash sync tool",
                    description="Raises before returning ToolExecutionResult.",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop", "qq"),
                    execution_class="sync",
                    idempotency="read_only",
                )

            def normalize_call(self, value: dict[str, Any]) -> dict[str, Any] | None:
                return {"type": self.tool_type} if isinstance(value, dict) else None

            def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
                raise RuntimeError("boom_in_foreground")

        class _DispatchEngine(ToolHooksMixin):
            def __init__(self) -> None:
                self.tool_handlers: dict[str, Any] = {
                    "read_task_output": ExecStatusToolHandler(execution_provider=None),
                }
                self.executor_broker = ExecutorBroker(None)
                self.job_store = store
                self.host_tool_jobs: HostToolJobRuntime | None = None

            @staticmethod
            def _resolve_client_protocol_context(payload: dict[str, Any]) -> SimpleNamespace:
                return SimpleNamespace(effective_mode=payload.get("client_mode"))

            def _resolve_tool_handlers(self, **_kwargs: Any) -> dict[str, Any]:
                return dict(self.tool_handlers)

        engine = _DispatchEngine()
        strict_tool = _StrictSchemaSyncTool()
        no_contract_tool = _NoContractTool()
        crash_tool = _CrashingTool()
        engine.tool_handlers[strict_tool.tool_type] = strict_tool
        engine.tool_handlers[no_contract_tool.tool_type] = no_contract_tool
        engine.tool_handlers[crash_tool.tool_type] = crash_tool
        engine.tool_handlers["read_task_output"].reference_store = store

        runtime = HostToolJobRuntime(
            engine=engine,
            store=store,
            background_tasks=runner,
            conversation_ref_issuer=lambda _ctx: "conv-ref-direct-dispatch",
            terminal_callback=lambda job: published.append(job.job_id) or True,
        )
        engine.host_tool_jobs = runtime
        client_ctx = SimpleNamespace(effective_mode=ClientMode.DESKTOP_PET)

        # 1. Program subcall through real execute_tool_invocation -> ManagedToolMixin.invoke(direct=True):
        #    propagates job_id/task_ref into state_updates['capability_execution'] without polluting strict CapabilityResult.
        parent_work = TaskWork()
        parent_scope = ParentTaskScope(task_id="capexec_direct_1", pending_work=parent_work)
        try:
            res, _env = execute_tool_invocation(
                engine,
                invocation=ToolInvocation(name=strict_tool.tool_type, id="sub_call_direct_1", arguments={"n": 7}),
                profile_user_id="profile-a",
                session_id="session-a",
                character_pack_id="cecilia",
                visual_payload={},
                now_ts=1000,
                current_user_source_id="user-msg-direct-1",
                client_context=client_ctx,
                request_context={"actor_stable_id": "desktop:master"},
                result_consumer="program",
                model_result_required=False,
                parent_task_scope=parent_scope,
            )
            exec_state = res.state_updates.get("capability_execution") or {}
            job_id = str(exec_state.get("job_id") or "")
            task_ref = str(exec_state.get("task_ref") or "")
            self.assertTrue(job_id.startswith("job_"), exec_state)
            self.assertTrue(task_ref.startswith("task"), exec_state)
            self.assertEqual(exec_state.get("status"), "succeeded")
            self.assertEqual(res.state_updates.get("custom"), 1)
            # Strict output_schema value remains untouched and valid.
            self.assertEqual(res.capability_result.value, {"count": 7})
            self.assertTrue(validate_tool_spec_result(strict_tool.tool_spec(), res.capability_result.value).ok)
            self.assertNotIn(job_id, parent_work.pending_ids)
            self.assertEqual(published, [])
            self.assertEqual(store.pending_completions(), [])

            # Re-recording the same invocation_id via record_completed_child would collide on turn_id,
            # confirming why host._record_sync_evidence relies on the propagated task_ref/job_id.
            collision = runtime.record_completed_child(
                context=ToolExecutionContext(
                    profile_user_id="profile-a",
                    session_id="session-a",
                    now_ts=1000,
                    visual_payload={},
                    character_pack_id="cecilia",
                    current_user_source_id="user-msg-direct-1",
                    client_mode=ClientMode.DESKTOP_PET.value,
                    request_context={"actor_stable_id": "desktop:master"},
                    result_consumer="program",
                    parent_task_scope=parent_scope,
                ),
                capability_id=strict_tool.tool_type,
                call={"type": strict_tool.tool_type, "n": 7},
                result=res,
                invocation_id="sub_call_direct_1",
                parent_task_scope=parent_scope,
            )
            self.assertFalse(collision["ok"])
            self.assertEqual(collision["reason"], "host_job_idempotency_collision")

            # Outer model turn can still read back the raw output by task_ref via real dispatch.
            read_back, _ = execute_tool_invocation(
                engine,
                invocation=ToolInvocation(name="read_task_output", id="outer_read_1", arguments={"task_ref": task_ref}),
                profile_user_id="profile-a",
                session_id="session-a",
                character_pack_id="cecilia",
                visual_payload={},
                now_ts=1001,
                current_user_source_id="user-msg-direct-2",
                client_context=client_ctx,
                request_context={"actor_stable_id": "desktop:master"},
            )
            self.assertIn("STRICT_RAW_COUNT=7", read_back.followup_context)

            # 2. Contractless tool (execution.result present, capability_result is None) keeps capability_result=None
            #    so bridge reports output_contract_unavailable, while still carrying real job_id/task_ref.
            no_cap_res, _ = execute_tool_invocation(
                engine,
                invocation=ToolInvocation(name=no_contract_tool.tool_type, id="sub_call_nocap", arguments={}),
                profile_user_id="profile-a",
                session_id="session-a",
                character_pack_id="cecilia",
                visual_payload={},
                now_ts=1002,
                current_user_source_id="user-msg-direct-1",
                client_context=client_ctx,
                request_context={"actor_stable_id": "desktop:master"},
                result_consumer="program",
                model_result_required=False,
                parent_task_scope=parent_scope,
            )
            self.assertIsNone(no_cap_res.capability_result)
            self.assertTrue(str(no_cap_res.state_updates["capability_execution"]["task_ref"]).startswith("task"))
            self.assertTrue(str(no_cap_res.state_updates["capability_execution"]["job_id"]).startswith("job_"))

            # 3a. Exception inside ExecutorBroker returns server_local_broker_result (execution_unknown),
            #     and direct=True preserves its status/reason while attaching real job_id/task_ref.
            crash_res, _ = execute_tool_invocation(
                engine,
                invocation=ToolInvocation(name=crash_tool.tool_type, id="sub_call_crash", arguments={}),
                profile_user_id="profile-a",
                session_id="session-a",
                character_pack_id="cecilia",
                visual_payload={},
                now_ts=1003,
                current_user_source_id="user-msg-direct-1",
                client_context=client_ctx,
                request_context={"actor_stable_id": "desktop:master"},
                result_consumer="program",
                model_result_required=False,
                parent_task_scope=parent_scope,
            )
            crash_exec = crash_res.state_updates.get("capability_execution") or {}
            self.assertEqual(crash_exec.get("status"), "execution_unknown")
            self.assertEqual(crash_exec.get("reason"), "server_local_dispatch_failed")
            self.assertTrue(str(crash_exec.get("job_id") or "").startswith("job_"))
            self.assertTrue(str(crash_exec.get("task_ref") or "").startswith("task"))

            # 3b. Direct worker crash bypassing broker (execution.result is None) synthesizes error CapabilityResult + identity.
            def _direct_crash(_ctx: ToolExecutionContext, _call: dict[str, Any], _handler: Any) -> ToolExecutionResult:
                raise RuntimeError("boom_direct_worker")

            direct_crash_res = runtime.invoke(
                handler=crash_tool,
                capability_id=crash_tool.tool_type,
                invocation_id="sub_call_direct_worker_crash",
                call={"type": crash_tool.tool_type},
                context=ToolExecutionContext(
                    profile_user_id="profile-a",
                    session_id="session-a",
                    now_ts=1003,
                    visual_payload={},
                    character_pack_id="cecilia",
                    current_user_source_id="user-msg-direct-1",
                    client_mode=ClientMode.DESKTOP_PET.value,
                    request_context={"actor_stable_id": "desktop:master"},
                    result_consumer="program",
                    model_result_required=False,
                    parent_task_scope=parent_scope,
                ),
                dispatch=_direct_crash,
            )
            self.assertIsNotNone(direct_crash_res.capability_result)
            self.assertTrue(direct_crash_res.capability_result.is_error)
            self.assertEqual(direct_crash_res.capability_result.status, "failed")
            self.assertEqual(
                direct_crash_res.capability_result.content["task_ref"],
                direct_crash_res.state_updates["capability_execution"]["task_ref"],
            )
        finally:
            parent_work.close()
            parent_work.finish()

        # 4. Counter-example: normal model consumer direct return keeps state_updates unmodified.
        model_res, _ = execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name=strict_tool.tool_type, id="model_direct_1", arguments={"n": 2}),
            profile_user_id="profile-a",
            session_id="session-a",
            character_pack_id="cecilia",
            visual_payload={},
            now_ts=1004,
            current_user_source_id="user-msg-direct-2",
            client_context=client_ctx,
            request_context={"actor_stable_id": "desktop:master"},
            result_consumer="model",
        )
        self.assertEqual(model_res.state_updates, {"custom": 1})


if __name__ == "__main__":
    unittest.main()
