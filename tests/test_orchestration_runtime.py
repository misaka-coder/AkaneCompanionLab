"""Real Windows subprocess & V8 runtime tests for JS tool orchestration."""

from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest

from companion_v01.tools.orchestration.bridge import (
    BridgeCancelRequest,
    BridgeInvokeRequest,
    BridgeWaitRequest,
    OrchestrationBridge,
)
from companion_v01.tools.orchestration.runtime import (
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_TIMEOUT_SECONDS,
    RuntimeConfig,
    ToolCallRequest,
    execute,
)
from companion_v01.tools.orchestration.workspace import (
    OrchestrationWorkspaceScope,
    OrchestrationWorkspaceStore,
)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class RuntimeExecutionTests(unittest.IsolatedAsyncioTestCase):
    def test_defaults_include_300s_timeout_and_32_concurrency(self) -> None:
        cfg = RuntimeConfig()
        self.assertEqual(cfg.default_timeout_seconds, DEFAULT_TIMEOUT_SECONDS)
        self.assertEqual(cfg.default_timeout_seconds, 300.0)
        self.assertEqual(cfg.max_concurrent, DEFAULT_MAX_CONCURRENT)
        self.assertEqual(cfg.max_concurrent, 32)
        self.assertFalse(cfg.disallow_code_generation_from_strings)

    async def test_standard_js_async_iife_promise_and_statement_returns(self) -> None:
        r1 = await execute("const x = 20; const y = await Promise.resolve(22); return { sum: x + y };")
        self.assertTrue(r1.ok, r1.error)
        self.assertEqual(r1.status, "completed")
        self.assertEqual(r1.value, {"sum": 42})

        r2 = await execute("(async () => { const a = await Promise.resolve('ok'); return [a, 123]; })()")
        self.assertTrue(r2.ok, r2.error)
        self.assertEqual(r2.value, ["ok", 123])

        r3 = await execute("Promise.resolve({ direct: true })")
        self.assertTrue(r3.ok, r3.error)
        self.assertEqual(r3.value, {"direct": True})

        r4 = await execute("const unused = 1;")
        self.assertTrue(r4.ok, r4.error)
        self.assertIsNone(r4.value)

        r5 = await execute("{ plain: 'object', nested: [1, 2] }")
        self.assertTrue(r5.ok, r5.error)
        self.assertEqual(r5.value, {"plain": "object", "nested": [1, 2]})

    async def test_host_tool_bridge_call_start_wait_cancel_and_recovery(self) -> None:
        seen_requests: list[ToolCallRequest] = []
        tasks: dict[str, str] = {}

        async def invoke(req: ToolCallRequest):
            seen_requests.append(req)
            if req.operation == "call":
                if req.tool_name == "fail_once":
                    raise RuntimeError("boom from host")
                return {"echo": req.arguments, "ok": True}
            if req.operation == "start":
                tasks["t_1"] = "running"
                return {"task_ref": "t_1", "status": "running"}
            if req.operation == "wait":
                assert req.task_ref == "t_1"
                await asyncio.sleep(0.03)
                return {"status": "running", "waited": req.timeout_seconds}
            if req.operation == "cancel":
                assert req.task_ref == "t_1"
                tasks["t_1"] = "cancelled"
                return {"status": "cancelled", "task_ref": "t_1"}
            raise AssertionError(f"Unexpected operation: {req.operation}")

        code = """
        let caught = null;
        try {
          await tools.call("fail_once", {});
        } catch (err) {
          caught = { name: err.name, code: err.code, message: err.message };
        }
        const echoRes = await tools.call("echo", { q: "akane" });
        const handle = await tools.start("long_cmd", { cmd: "ping" });
        const waited = await handle.wait(0.5);
        const directWait = await tools.wait(handle.task_ref, 0.25);
        const cancelled = await tools.cancel(handle);
        return { caught, echoRes, taskRef: handle.task_ref, waited, directWait, cancelled };
        """
        res = await execute(code, invoke)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.value["caught"]["code"], "tool_execution_error")
        self.assertIn("boom from host", res.value["caught"]["message"])
        self.assertNotIn("Traceback", res.value["caught"]["message"])
        self.assertEqual(res.value["echoRes"], {"echo": {"q": "akane"}, "ok": True})
        self.assertEqual(res.value["taskRef"], "t_1")
        self.assertEqual(res.value["waited"], {"status": "running", "waited": 0.5})
        self.assertEqual(res.value["directWait"], {"status": "running", "waited": 0.25})
        self.assertEqual(res.value["cancelled"], {"status": "cancelled", "task_ref": "t_1"})
        self.assertEqual([r.operation for r in seen_requests], ["call", "call", "start", "wait", "wait", "cancel"])
        self.assertIsNotNone(res.diagnostics)
        self.assertEqual(res.diagnostics.tool_call_count, 6)

    async def test_true_concurrency_and_max_concurrent_limit(self) -> None:
        in_flight = 0
        peak = 0

        async def slow_tool(req: ToolCallRequest):
            nonlocal in_flight, peak
            in_flight += 1
            if in_flight > peak:
                peak = in_flight
            await asyncio.sleep(0.12)
            in_flight -= 1
            return req.arguments["i"]

        code = """
        const items = [];
        for (let i = 0; i < 9; i += 1) {
          items.push(__akane_invoke({ operation: "call", tool_name: "slow", arguments: { i } }));
        }
        return await Promise.all(items);
        """
        t0 = time.monotonic()
        res = await execute(code, slow_tool, config=RuntimeConfig(max_concurrent=3))
        elapsed = time.monotonic() - t0
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.value, list(range(9)))
        self.assertLessEqual(peak, 3)
        self.assertGreaterEqual(peak, 2)
        self.assertLess(elapsed, 2.0)
        self.assertIsNotNone(res.diagnostics)
        self.assertLessEqual(res.diagnostics.max_concurrent_observed, 3)
        self.assertGreaterEqual(res.diagnostics.max_concurrent_observed, 2)

    async def test_cpu_infinite_loop_sync_and_post_await_killed_on_timeout(self) -> None:
        for label, code in (
            ("sync_loop", "while (true) {}"),
            (
                "post_await_loop",
                "await __akane_invoke({ operation: 'call', tool_name: 'ping', arguments: {} }); while (true) {}",
            ),
            ("dangling_promise", "return await new Promise(() => {});"),
        ):
            with self.subTest(label=label):
                async def ping(_req: ToolCallRequest):
                    await asyncio.sleep(0.02)
                    return "pong"

                t0 = time.monotonic()
                res = await execute(code, ping, timeout_seconds=0.35)
                elapsed = time.monotonic() - t0
                self.assertFalse(res.ok)
                self.assertEqual(res.status, "timeout")
                self.assertIsNotNone(res.error)
                self.assertEqual(res.error.code, "execution_timeout")
                self.assertLess(elapsed, 3.0)
                self.assertIsNotNone(res.diagnostics)
                self.assertTrue(res.diagnostics.killed)
                if os.name == "nt":
                    self.assertTrue(res.diagnostics.job_object_active, res.diagnostics.job_object_error)
                if res.diagnostics.worker_pid is not None:
                    self.assertFalse(_is_pid_alive(res.diagnostics.worker_pid))

    async def test_external_task_cancel_and_cancel_event_kill_worker(self) -> None:
        started = asyncio.Event()

        async def gate(_req: ToolCallRequest):
            started.set()
            return True

        task = asyncio.create_task(
            execute(
                "await __akane_invoke({ operation: 'call', tool_name: 'gate', arguments: {} }); while (true) {}",
                gate,
                timeout_seconds=30.0,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        cancel_ev = asyncio.Event()
        started2 = asyncio.Event()

        async def gate2(_req: ToolCallRequest):
            started2.set()
            return True

        task2 = asyncio.create_task(
            execute(
                "await __akane_invoke({ operation: 'call', tool_name: 'gate', arguments: {} }); while (true) {}",
                gate2,
                timeout_seconds=30.0,
                cancel_event=cancel_ev,
            )
        )
        await asyncio.wait_for(started2.wait(), timeout=5.0)
        await asyncio.sleep(0.05)
        cancel_ev.set()
        res2 = await asyncio.wait_for(task2, timeout=5.0)
        self.assertFalse(res2.ok)
        self.assertEqual(res2.status, "cancelled")
        self.assertIsNotNone(res2.error)
        self.assertEqual(res2.error.code, "execution_cancelled")
        self.assertTrue(res2.diagnostics is not None and res2.diagnostics.killed)
        if res2.diagnostics and res2.diagnostics.worker_pid is not None:
            self.assertFalse(_is_pid_alive(res2.diagnostics.worker_pid))

    async def test_exception_isolation_syntax_runtime_serialization_and_no_traceback_leak(self) -> None:
        syn = await execute("const x = ;")
        self.assertFalse(syn.ok)
        self.assertEqual(syn.status, "error")
        self.assertEqual(syn.error.code, "js_syntax_error")
        self.assertNotIn("Traceback", syn.error.message)
        self.assertNotIn("worker.py", syn.error.message)

        long_msg = "ERR_DETAIL_" + ("X" * 4000)
        rt = await execute(f'throw new RangeError("{long_msg}");')
        self.assertFalse(rt.ok)
        self.assertEqual(rt.status, "error")
        self.assertEqual(rt.error.code, "js_promise_rejected")
        self.assertEqual(rt.error.js_name, "RangeError")
        # Error messages must not be truncated.
        self.assertEqual(rt.error.message, long_msg)
        self.assertNotIn("Traceback", rt.error.message)
        self.assertNotIn("worker.py", rt.error.js_stack or "")

        circ = await execute("const a = {}; a.self = a; return a;")
        self.assertFalse(circ.ok)
        self.assertEqual(circ.error.code, "serialization_error")

    async def test_sandbox_has_no_fs_net_process_or_host_env_and_optional_eval(self) -> None:
        os.environ["AKANE_ORCH_TEST_SECRET"] = "secret_value_should_not_leak"
        try:
            probe = await execute(
                """
                return {
                  hasRequire: typeof require,
                  hasProcess: typeof process,
                  hasFetch: typeof fetch,
                  hasXMLHttpRequest: typeof XMLHttpRequest,
                  hasBun: typeof Bun,
                  hasDeno: typeof Deno,
                  evalDefault: eval("6 * 7"),
                };
                """
            )
            self.assertTrue(probe.ok, probe.error)
            self.assertEqual(
                probe.value,
                {
                    "hasRequire": "undefined",
                    "hasProcess": "undefined",
                    "hasFetch": "undefined",
                    "hasXMLHttpRequest": "undefined",
                    "hasBun": "undefined",
                    "hasDeno": "undefined",
                    "evalDefault": 42,
                },
            )
        finally:
            os.environ.pop("AKANE_ORCH_TEST_SECRET", None)

        eval_blocked = await execute(
            'return eval("1 + 2");',
            config=RuntimeConfig(disallow_code_generation_from_strings=True),
        )
        self.assertFalse(eval_blocked.ok)
        self.assertEqual(eval_blocked.error.js_name, "EvalError")

    async def test_heap_and_output_limits(self) -> None:
        oom = await execute(
            "const arr = []; while (true) { arr.push('x'.repeat(16384)); }",
            config=RuntimeConfig(max_heap_bytes=8 * 1024 * 1024),
            timeout_seconds=10.0,
        )
        self.assertFalse(oom.ok)
        self.assertIn(oom.status, ("error", "worker_crashed"))
        if oom.status == "error":
            self.assertEqual(oom.error.code, "js_memory_limit_exceeded")

        async def fast_ping(_req: ToolCallRequest):
            await asyncio.sleep(0.01)
            return "ok"

        async_oom = await execute(
            "await tools.call('ping'); const arr = []; while (true) { arr.push('y'.repeat(16384)); }",
            fast_ping,
            config=RuntimeConfig(max_heap_bytes=8 * 1024 * 1024),
            timeout_seconds=10.0,
        )
        self.assertFalse(async_oom.ok)
        self.assertIn(async_oom.status, ("error", "worker_crashed"))
        if async_oom.status == "error":
            self.assertEqual(async_oom.error.code, "js_memory_limit_exceeded")

        too_big = await execute(
            "return 'A'.repeat(2048);",
            config=RuntimeConfig(max_output_bytes=512),
        )
        self.assertFalse(too_big.ok)
        self.assertEqual(too_big.status, "error")
        self.assertEqual(too_big.error.code, "output_limit_exceeded")
        self.assertEqual(too_big.error.details.get("max_output_bytes"), 512)
        self.assertGreater(too_big.error.details.get("actual_bytes", 0), 512)

    async def test_console_diagnostics_isolated_and_marked_on_overflow_without_truncating(self) -> None:
        res = await execute(
            """
            console.log("first_full_message");
            console.warn("second_full_message");
            console.error("third_dropped_message");
            return { result: "clean" };
            """,
            config=RuntimeConfig(max_console_entries=2),
        )
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.value, {"result": "clean"})
        diag = res.diagnostics
        self.assertIsNotNone(diag)
        self.assertEqual(len(diag.console_entries), 2)
        self.assertEqual(diag.console_entries[0].message, "first_full_message")
        self.assertEqual(diag.console_entries[1].message, "second_full_message")
        self.assertEqual(diag.console_total_count, 3)
        self.assertEqual(diag.console_dropped_count, 1)
        self.assertTrue(diag.console_overflow)
        self.assertEqual(diag.console_overflow_reason, "max_console_entries")

        byte_limited = await execute(
            """
            console.log("1234567890");
            console.log("OVER_LIMIT_1234567890");
            return 1;
            """,
            config=RuntimeConfig(max_console_entries=100, max_console_bytes=15),
        )
        self.assertTrue(byte_limited.ok, byte_limited.error)
        self.assertEqual(len(byte_limited.diagnostics.console_entries), 1)
        self.assertEqual(byte_limited.diagnostics.console_entries[0].message, "1234567890")
        self.assertTrue(byte_limited.diagnostics.console_overflow)
        self.assertEqual(byte_limited.diagnostics.console_overflow_reason, "max_console_bytes")

    async def test_workspace_transaction_commit_discard_and_conflict(self) -> None:
        store = OrchestrationWorkspaceStore()
        scope = OrchestrationWorkspaceScope(
            bot_id="bot1",
            character_pack_id="cecilia",
            profile_user_id="master",
            session_id="sess_1",
        )

        # 1. Successful execution commits workspace changes.
        tx1 = store.begin_transaction(scope, execution_id="exec_1")
        res1 = await execute(
            """
            await workspace.set("cursor", { page: 2 });
            await workspace.set("temp", 99);
            const deleted = await workspace.delete("temp");
            const idx = await workspace.list();
            const got = await workspace.get("cursor");
            const missing = await workspace.get("nope", "fallback");
            return { deleted, idx, got, missing };
            """,
            workspace_transaction=tx1,
        )
        self.assertTrue(res1.ok, res1.error)
        self.assertIsNotNone(res1.workspace_commit)
        self.assertTrue(res1.workspace_commit.ok)
        self.assertEqual(res1.value["deleted"], True)
        self.assertEqual(res1.value["got"], {"page": 2})
        self.assertEqual(res1.value["missing"], "fallback")
        self.assertEqual(res1.value["idx"]["entry_count"], 1)
        self.assertEqual(store.get(scope, "cursor"), {"page": 2})

        # 2. Failed execution discards uncommitted writes.
        tx2 = store.begin_transaction(scope, execution_id="exec_2")
        res2 = await execute(
            """
            await workspace.set("cursor", { page: 999 });
            await workspace.clear();
            throw new Error("abort after mutation");
            """,
            workspace_transaction=tx2,
        )
        self.assertFalse(res2.ok)
        self.assertEqual(tx2.state, "discarded")
        self.assertEqual(store.get(scope, "cursor"), {"page": 2})

        # 3. Timeout execution also discards uncommitted writes.
        tx3 = store.begin_transaction(scope, execution_id="exec_3")
        res3 = await execute(
            """
            await workspace.set("cursor", { page: 777 });
            while (true) {}
            """,
            workspace_transaction=tx3,
            timeout_seconds=0.35,
        )
        self.assertFalse(res3.ok)
        self.assertEqual(res3.status, "timeout")
        self.assertEqual(tx3.state, "discarded")
        self.assertEqual(store.get(scope, "cursor"), {"page": 2})

        # 4. Concurrent modification conflict surfaces commit failure honestly.
        tx4 = store.begin_transaction(scope, execution_id="exec_4")
        store.set(scope, "cursor", {"page": 3})
        res4 = await execute(
            """
            await workspace.set("cursor", { page: 4 });
            return "script_finished";
            """,
            workspace_transaction=tx4,
        )
        self.assertFalse(res4.ok)
        self.assertEqual(res4.status, "error")
        self.assertEqual(res4.error.code, "workspace_conflict")
        self.assertIsNotNone(res4.workspace_commit)
        self.assertEqual(res4.workspace_commit.status, "conflict")
        self.assertEqual(store.get(scope, "cursor"), {"page": 3})

    async def test_unawaited_child_call_on_worker_completion_is_drained_and_cancelled_by_bridge(self) -> None:
        abort_event = asyncio.Event()
        invoked: list[str] = []
        cancelled_refs: list[str] = []
        jobs: dict[str, str] = {}

        async def invoke_tool(req: BridgeInvokeRequest):
            invoked.append(req.tool_name)
            await asyncio.sleep(0.12)
            jobs["job_unawaited_1"] = "running"
            return {"status": "running", "task_ref": "job_unawaited_1"}

        async def wait_task(req: BridgeWaitRequest):
            await asyncio.sleep(0.05)
            return {"status": jobs.get(req.task_ref, "unknown"), "task_ref": req.task_ref}

        async def cancel_task(req: BridgeCancelRequest):
            cancelled_refs.append(req.task_ref)
            if req.task_ref in jobs:
                jobs[req.task_ref] = "cancelled"
                return {"status": "cancelled", "task_ref": req.task_ref}
            return {"status": "unknown", "task_ref": req.task_ref}

        bridge = OrchestrationBridge(
            invoke_tool=invoke_tool,
            wait_task=wait_task,
            cancel_task=cancel_task,
            cancel_requested=abort_event.is_set,
            poll_interval_seconds=0.01,
        )

        res = await execute(
            """
            tools.call("slow_bg_cmd", { cmd: "sleep 30" });
            return "early_done";
            """,
            bridge.handle_request,
            config=RuntimeConfig(inflight_drain_seconds=1.5),
            on_abort=abort_event.set,
            cleanup_callback=bridge.cancel_active_children,
        )
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.value, "early_done")
        self.assertEqual(invoked, ["slow_bg_cmd"])
        self.assertEqual(cancelled_refs, ["job_unawaited_1"])
        self.assertEqual(jobs.get("job_unawaited_1"), "cancelled")
        self.assertIsNotNone(res.diagnostics)
        self.assertGreaterEqual(len(res.diagnostics.worker_in_flight_calls), 1)
        self.assertGreaterEqual(len(res.diagnostics.unsettled_inflight_calls), 1)
        self.assertEqual(res.diagnostics.unsettled_inflight_calls[0]["task_ref"], "job_unawaited_1")
        self.assertEqual(res.diagnostics.unsettled_inflight_calls[0]["disposition"], "completed_during_drain")
        self.assertEqual(len(res.diagnostics.cleanup_results), 1)
        self.assertTrue(res.diagnostics.cleanup_results[0]["confirmed"])
        self.assertEqual(res.diagnostics.cleanup_results[0]["task_ref"], "job_unawaited_1")

    async def test_outer_task_cancel_drains_registration_so_bridge_cancel_active_children_succeeds(self) -> None:
        # Verify both without cleanup_callback (caller calls bridge.cancel_active_children
        # in finally) and with on_abort + cleanup_callback.
        abort_event = asyncio.Event()
        invoke_started = asyncio.Event()
        cancelled_refs: list[str] = []
        jobs: dict[str, str] = {}

        async def invoke_tool(_req: BridgeInvokeRequest):
            invoke_started.set()
            await asyncio.sleep(0.14)
            jobs["job_taskcancel_1"] = "running"
            return {"status": "running", "task_ref": "job_taskcancel_1"}

        async def wait_task(req: BridgeWaitRequest):
            await asyncio.sleep(0.05)
            return {"status": jobs.get(req.task_ref, "unknown"), "task_ref": req.task_ref}

        async def cancel_task(req: BridgeCancelRequest):
            cancelled_refs.append(req.task_ref)
            if req.task_ref in jobs:
                jobs[req.task_ref] = "cancelled"
                return {"status": "cancelled", "task_ref": req.task_ref}
            return {"status": "unknown", "task_ref": req.task_ref}

        bridge = OrchestrationBridge(
            invoke_tool=invoke_tool,
            wait_task=wait_task,
            cancel_task=cancel_task,
            cancel_requested=abort_event.is_set,
            poll_interval_seconds=0.01,
        )

        exec_task = asyncio.create_task(
            execute(
                'return await tools.call("slow_bg_cmd", { cmd: "sleep 30" });',
                bridge.handle_request,
                config=RuntimeConfig(inflight_drain_seconds=1.5),
                on_abort=abort_event.set,
            )
        )
        await asyncio.wait_for(invoke_started.wait(), timeout=5.0)
        await asyncio.sleep(0.03)
        # Cancel while invoke_tool has not returned task_ref yet!
        exec_task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await exec_task

        # Even without cleanup_callback, runtime drained registration instead of killing
        # invoke_tool coroutine mid-flight, so bridge owns job_taskcancel_1 and cancels it!
        self.assertIn("job_taskcancel_1", bridge.owned_tasks_snapshot())
        cancel_results = await bridge.cancel_active_children()
        self.assertEqual(len(cancel_results), 1)
        self.assertTrue(cancel_results[0].confirmed)
        self.assertEqual(cancel_results[0].task_ref, "job_taskcancel_1")
        self.assertEqual(cancelled_refs, ["job_taskcancel_1"])
        self.assertEqual(jobs["job_taskcancel_1"], "cancelled")

    async def test_timeout_with_inflight_registration_and_waiting_child_is_taken_over_by_bridge(self) -> None:
        abort_event = asyncio.Event()
        second_started = asyncio.Event()
        cancelled_refs: list[str] = []
        jobs: dict[str, str] = {}
        store = OrchestrationWorkspaceStore()
        scope = OrchestrationWorkspaceScope(
            bot_id="bot1",
            character_pack_id="cecilia",
            profile_user_id="master",
            session_id="sess_timeout_bridge",
        )
        tx = store.begin_transaction(scope, execution_id="exec_timeout_bridge")

        async def invoke_tool(req: BridgeInvokeRequest):
            if req.tool_name == "waiter_cmd":
                jobs["job_waiting_1"] = "running"
                return {"status": "running", "task_ref": "job_waiting_1"}
            second_started.set()
            await asyncio.sleep(0.55)
            jobs["job_registering_2"] = "running"
            return {"status": "running", "task_ref": "job_registering_2"}

        async def wait_task(req: BridgeWaitRequest):
            await asyncio.sleep(0.05)
            return {"status": jobs.get(req.task_ref, "unknown"), "task_ref": req.task_ref}

        async def cancel_task(req: BridgeCancelRequest):
            cancelled_refs.append(req.task_ref)
            if req.task_ref in jobs:
                jobs[req.task_ref] = "cancelled"
                return {"status": "cancelled", "task_ref": req.task_ref}
            return {"status": "unknown", "task_ref": req.task_ref}

        bridge = OrchestrationBridge(
            invoke_tool=invoke_tool,
            wait_task=wait_task,
            cancel_task=cancel_task,
            cancel_requested=abort_event.is_set,
            poll_interval_seconds=0.01,
        )

        # wait for second call to start registering, then let timeout fire before 0.15s finishes
        async def run_test_exec():
            return await execute(
                """
                await workspace.set("should_discard", true);
                const p1 = tools.call("waiter_cmd", {});
                const p2 = tools.call("slow_register_cmd", {});
                return await Promise.all([p1, p2]);
                """,
                bridge.handle_request,
                workspace_transaction=tx,
                config=RuntimeConfig(inflight_drain_seconds=1.5),
                timeout_seconds=0.75,
                on_abort=abort_event.set,
                cleanup_callback=bridge.cancel_active_children,
            )

        res = await run_test_exec()
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "timeout")
        self.assertEqual(tx.state, "discarded")
        self.assertTrue(second_started.is_set())
        self.assertEqual(set(cancelled_refs), {"job_waiting_1", "job_registering_2"})
        self.assertEqual(jobs["job_waiting_1"], "cancelled")
        self.assertEqual(jobs["job_registering_2"], "cancelled")
        self.assertIsNotNone(res.diagnostics)
        unsettled_by_tool = {
            item["tool_name"]: item for item in res.diagnostics.unsettled_inflight_calls
        }
        self.assertIn("slow_register_cmd", unsettled_by_tool)
        self.assertEqual(unsettled_by_tool["slow_register_cmd"]["disposition"], "completed_during_drain")
        self.assertEqual(unsettled_by_tool["slow_register_cmd"]["task_ref"], "job_registering_2")
        cleanup_refs = {item["task_ref"]: item["confirmed"] for item in res.diagnostics.cleanup_results}
        self.assertEqual(cleanup_refs, {"job_waiting_1": True, "job_registering_2": True})

    async def test_stuck_callback_past_drain_budget_is_cancelled_and_reported(self) -> None:
        callback_cancelled = False

        async def stuck_invoke(_req: ToolCallRequest):
            nonlocal callback_cancelled
            try:
                await asyncio.sleep(30.0)
                return "never"
            except asyncio.CancelledError:
                callback_cancelled = True
                raise

        t0 = time.monotonic()
        res = await execute(
            "tools.call('stuck', {}); return 'done';",
            stuck_invoke,
            config=RuntimeConfig(inflight_drain_seconds=0.15),
        )
        elapsed = time.monotonic() - t0
        self.assertTrue(res.ok, res.error)
        self.assertLess(elapsed, 3.0)
        self.assertTrue(callback_cancelled)
        self.assertIsNotNone(res.diagnostics)
        self.assertEqual(len(res.diagnostics.unsettled_inflight_calls), 1)
        self.assertEqual(res.diagnostics.unsettled_inflight_calls[0]["tool_name"], "stuck")
        self.assertEqual(res.diagnostics.unsettled_inflight_calls[0]["disposition"], "cancelled_after_drain")


if __name__ == "__main__":
    unittest.main()
