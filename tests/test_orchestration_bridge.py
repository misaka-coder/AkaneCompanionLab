"""Unit and async tests for the orchestration host bridge."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from typing import Any
import unittest

from capcore import CapabilityResult

from companion_v01.jobs.tools.receipts import _job_accepted_result, _job_failure_result
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope
from companion_v01.tools.orchestration.bridge import (
    BridgeCancelRequest,
    BridgeDispatchOutcome,
    BridgeError,
    BridgeInvokeRequest,
    BridgeWaitRequest,
    OrchestrationBridge,
)
from companion_v01.tools.orchestration.workspace import (
    OrchestrationWorkspaceScope,
    OrchestrationWorkspaceStore,
)


@dataclass
class _FakeToolCallRequest:
    operation: str = "call"
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    task_ref: str | None = None
    timeout_seconds: float | None = None
    call_id: str = ""


class OrchestrationBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_call_sync_success_and_error_outcomes(self):
        seen_requests: list[BridgeInvokeRequest] = []

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            seen_requests.append(req)
            if req.tool_name == "browse_memory":
                return BridgeDispatchOutcome(
                    status="succeeded",
                    data={"cards": [{"id": "mem1"}], "complete": True},
                    complete=True,
                )
            return BridgeDispatchOutcome(
                status="rejected",
                error_code="permission_denied",
                error_message="Approval denied.",
                reason="permission_denied",
            )

        bridge = OrchestrationBridge(invoke_tool=invoke)

        ok_res = await bridge.call("browse_memory", {"keywords": ["cake"]}, call_id="c1")
        self.assertEqual(ok_res.kind, "ok")
        self.assertEqual(ok_res.status, "succeeded")
        self.assertEqual(ok_res.call_ref, "c1")
        self.assertEqual(ok_res.data, {"cards": [{"id": "mem1"}], "complete": True})
        self.assertTrue(ok_res.complete)
        self.assertFalse(seen_requests[0].background)

        err_res = await bridge.call("run_command", {"command": "rm -rf"}, call_id="c2")
        self.assertEqual(err_res.kind, "error")
        self.assertEqual(err_res.status, "rejected")
        self.assertEqual(err_res.error["code"], "permission_denied")

        ledger = bridge.ledger_snapshot()
        self.assertEqual(len(ledger), 2)
        self.assertEqual(ledger[0].status, "succeeded")
        self.assertEqual(ledger[1].error_code, "permission_denied")

    async def test_call_awaits_background_task_until_terminal_with_wait_slicing(self):
        wait_calls: list[BridgeWaitRequest] = []
        poll_count = 0

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            self.assertFalse(req.background)
            return BridgeDispatchOutcome(
                status="accepted",
                task_ref="task1",
                job_id="job_abc",
                control_state="running",
            )

        async def wait(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            nonlocal poll_count
            wait_calls.append(req)
            poll_count += 1
            if poll_count < 3:
                return BridgeDispatchOutcome(status="running", task_ref=req.task_ref, control_state="running")
            return BridgeDispatchOutcome(
                status="succeeded",
                task_ref=req.task_ref,
                data={"exit_code": 0, "output": "all tests passed"},
                artifacts=({"handle": "gen_1", "source": "generated_resources", "sha256": "deadbeef"},),
            )

        bridge = OrchestrationBridge(
            invoke_tool=invoke,
            wait_task=wait,
            max_wait_slice_seconds=60.0,
            poll_interval_seconds=0.0,
        )

        result = await bridge.call("run_command", {"command": "pytest"}, timeout_seconds=150.0, call_id="c_bg")
        self.assertEqual(result.kind, "ok")
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.task_ref, "task1")
        self.assertEqual(result.data, {"exit_code": 0, "output": "all tests passed"})
        self.assertEqual(len(result.artifacts), 1)
        self.assertEqual(len(wait_calls), 3)
        for req in wait_calls:
            self.assertEqual(req.task_ref, "task1")
            self.assertIsNotNone(req.wait_seconds)
            self.assertLessEqual(req.wait_seconds, 60.0)
            self.assertGreater(req.wait_seconds, 0.0)

        # Owned handle is updated to terminal.
        owned = bridge.owned_tasks_snapshot()["task1"]
        self.assertTrue(owned.terminal)
        self.assertEqual(owned.status, "succeeded")

    async def test_call_background_failure_and_timeout_and_missing_callbacks_fail_closed(self):
        async def invoke_bg(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            return BridgeDispatchOutcome(status="accepted", task_ref="task_bg")

        # 1) Missing wait_task fails closed.
        bridge_no_wait = OrchestrationBridge(invoke_tool=invoke_bg)
        missing_wait = await bridge_no_wait.call("long_tool", {})
        self.assertEqual(missing_wait.kind, "error")
        self.assertEqual(missing_wait.error["code"], "wait_callback_unavailable")
        self.assertEqual(missing_wait.task_ref, "task_bg")

        # 2) Missing task_ref on accepted fails closed.
        async def invoke_no_ref(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            return BridgeDispatchOutcome(status="accepted", task_ref="", job_id="")

        bridge_no_ref = OrchestrationBridge(invoke_tool=invoke_no_ref, wait_task=lambda _: None)
        no_ref_res = await bridge_no_ref.call("long_tool", {})
        self.assertEqual(no_ref_res.kind, "error")
        self.assertEqual(no_ref_res.error["code"], "missing_task_reference")

        # 3) Background task ends in failure -> returns error, never fake ok.
        async def wait_fail(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            return BridgeDispatchOutcome(
                status="failed",
                task_ref=req.task_ref,
                error_code="command_exit_nonzero",
                error_message="exit 2",
            )

        bridge_fail = OrchestrationBridge(invoke_tool=invoke_bg, wait_task=wait_fail, poll_interval_seconds=0.0)
        fail_res = await bridge_fail.call("run_command", {"command": "false"})
        self.assertEqual(fail_res.kind, "error")
        self.assertEqual(fail_res.status, "failed")
        self.assertEqual(fail_res.error["code"], "command_exit_nonzero")

        # 4) Wait timeout preserves running status & task_ref without fabricating completion or cancel.
        async def wait_still_running(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            await asyncio.sleep(0.02)
            return BridgeDispatchOutcome(status="running", task_ref=req.task_ref)

        bridge_timeout = OrchestrationBridge(
            invoke_tool=invoke_bg,
            wait_task=wait_still_running,
            poll_interval_seconds=0.0,
        )
        timeout_res = await bridge_timeout.call("run_command", {"command": "sleep 999"}, timeout_seconds=0.03)
        self.assertEqual(timeout_res.kind, "error")
        self.assertEqual(timeout_res.status, "running")
        self.assertEqual(timeout_res.task_ref, "task_bg")
        self.assertEqual(timeout_res.error["code"], "tool_wait_timeout")

    async def test_start_wait_and_cancel_honest_states(self):
        invoke_reqs: list[BridgeInvokeRequest] = []
        cancel_reqs: list[BridgeCancelRequest] = []
        phase = {"status": "running", "cancel_mode": "cancelling"}

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            invoke_reqs.append(req)
            return BridgeDispatchOutcome(status="accepted", task_ref="cmd7", job_id="job_7")

        async def wait(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            await asyncio.sleep(0.01)
            if phase["status"] == "running":
                return BridgeDispatchOutcome(status="running", task_ref=req.task_ref, control_state="running")
            return BridgeDispatchOutcome(
                status=phase["status"],
                task_ref=req.task_ref,
                data={"done": True} if phase["status"] == "succeeded" else None,
            )

        async def cancel(req: BridgeCancelRequest) -> BridgeDispatchOutcome:
            cancel_reqs.append(req)
            mode = phase["cancel_mode"]
            if mode == "cancelling":
                return BridgeDispatchOutcome(status="cancelling", task_ref=req.task_ref, reason="host_job_cancel_requested")
            if mode == "cancelled":
                return BridgeDispatchOutcome(status="cancelled", task_ref=req.task_ref, reason="host_job_cancelled")
            return BridgeDispatchOutcome(
                status="cancel_failed",
                task_ref=req.task_ref,
                error_code="termination_not_confirmed",
                reason="termination_not_confirmed",
            )

        bridge = OrchestrationBridge(
            invoke_tool=invoke,
            wait_task=wait,
            cancel_task=cancel,
            poll_interval_seconds=0.0,
        )

        handle = await bridge.start("run_command", {"command": "long-job"}, call_id="start_1")
        self.assertTrue(invoke_reqs[0].background)
        self.assertEqual(handle.task_ref, "cmd7")
        self.assertFalse(handle.terminal)
        self.assertEqual(handle.status, "accepted")

        # Short wait while still running -> terminal=False, not cancelled.
        mid = await bridge.wait(handle.task_ref, timeout_seconds=0.015)
        self.assertFalse(mid.terminal)
        self.assertEqual(mid.status, "running")
        self.assertIsNotNone(mid.error)
        self.assertEqual(mid.error["code"], "tool_wait_timeout")

        # cancelling is ok=True but confirmed=False.
        c1 = await bridge.cancel(handle.task_ref)
        self.assertTrue(c1.ok)
        self.assertEqual(c1.status, "cancelling")
        self.assertFalse(c1.confirmed)

        # cancel_failed is ok=False, confirmed=False.
        phase["cancel_mode"] = "cancel_failed"
        c2 = await bridge.cancel(handle.task_ref)
        self.assertFalse(c2.ok)
        self.assertEqual(c2.status, "cancel_failed")
        self.assertFalse(c2.confirmed)

        # Confirmed cancellation marks terminal and caches.
        phase["cancel_mode"] = "cancelled"
        c3 = await bridge.cancel(handle.task_ref)
        self.assertTrue(c3.ok)
        self.assertEqual(c3.status, "cancelled")
        self.assertTrue(c3.confirmed)
        self.assertEqual(len(cancel_reqs), 3)

        # Subsequent cancel/wait uses cached terminal state without re-calling host.
        c4 = await bridge.cancel(handle.task_ref)
        self.assertEqual(c4.status, "already_terminal")
        self.assertTrue(c4.confirmed)
        self.assertEqual(len(cancel_reqs), 3)

    async def test_start_immediate_sync_completion_and_cancel_active_children(self):
        cancelled_refs: list[str] = []

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            if req.tool_name == "fast_tool":
                return BridgeDispatchOutcome(status="succeeded", data={"value": 42})
            return BridgeDispatchOutcome(status="running", task_ref=f"ref_{req.arguments['idx']}")

        async def cancel(req: BridgeCancelRequest) -> BridgeDispatchOutcome:
            cancelled_refs.append(req.task_ref)
            return BridgeDispatchOutcome(status="cancelled", task_ref=req.task_ref, reason="cancelled")

        bridge = OrchestrationBridge(invoke_tool=invoke, wait_task=lambda _: None, cancel_task=cancel)

        fast_handle = await bridge.start("fast_tool", {})
        self.assertTrue(fast_handle.terminal)
        self.assertEqual(fast_handle.status, "succeeded")
        self.assertEqual(fast_handle.result.data, {"value": 42})

        waited_fast = await bridge.wait(fast_handle.task_ref)
        self.assertTrue(waited_fast.terminal)
        self.assertEqual(waited_fast.result.data, {"value": 42})

        h1 = await bridge.start("slow_tool", {"idx": 1})
        h2 = await bridge.start("slow_tool", {"idx": 2})
        self.assertFalse(h1.terminal)
        self.assertFalse(h2.terminal)

        # Cancel only active children (fast_tool is already terminal and skipped).
        cancel_results = await bridge.cancel_active_children()
        self.assertEqual(len(cancel_results), 2)
        self.assertEqual(set(cancelled_refs), {"ref_1", "ref_2"})
        self.assertTrue(all(r.confirmed for r in cancel_results))

    async def test_outer_cancellation_aborts_wait_and_blocks_new_calls(self):
        flag = {"cancelled": False}

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            return BridgeDispatchOutcome(status="accepted", task_ref="task_slow")

        async def wait(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            flag["cancelled"] = True
            return BridgeDispatchOutcome(status="running", task_ref=req.task_ref)

        bridge = OrchestrationBridge(
            invoke_tool=invoke,
            wait_task=wait,
            cancel_requested=lambda: flag["cancelled"],
            poll_interval_seconds=0.0,
        )

        res = await bridge.call("slow_tool", {})
        self.assertEqual(res.kind, "error")
        self.assertEqual(res.error["code"], "bridge_cancelled")

        blocked_after = await bridge.call("fast_tool", {})
        self.assertEqual(blocked_after.kind, "error")
        self.assertEqual(blocked_after.error["code"], "bridge_cancelled")

        with self.assertRaises(BridgeError) as ctx:
            await bridge.start("fast_tool", {})
        self.assertEqual(ctx.exception.code, "bridge_cancelled")

    async def test_recursive_entry_blocked_and_handle_request_with_workspace(self):
        store = OrchestrationWorkspaceStore()
        scope = OrchestrationWorkspaceScope(
            bot_id="b1",
            character_pack_id="cecilia",
            profile_user_id="master",
            session_id="desktop_1",
        )

        async def invoke(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            return BridgeDispatchOutcome(status="succeeded", data={"echo": req.arguments})

        with store.transaction(scope) as tx:
            bridge = OrchestrationBridge(invoke_tool=invoke, workspace_tx=tx)

            # Recursive tools rejected cleanly.
            for forbidden in ("capability_exec", "capability_list", "capability_load"):
                res = await bridge.handle_request(
                    _FakeToolCallRequest(operation="call", tool_name=forbidden, arguments={}, call_id="r1")
                )
                self.assertEqual(res["kind"], "error")
                self.assertEqual(res["error"]["code"], "orchestration_recursive_entry")

            # Workspace operations via handle_request reuse real WorkspaceTransaction.
            set_res = await bridge.handle_request(
                _FakeToolCallRequest(
                    operation="call",
                    tool_name="workspace.set",
                    arguments={"key": "cursor", "value": {"page": 2}},
                )
            )
            self.assertEqual(set_res["kind"], "ok")
            self.assertEqual(set_res["data"]["name"], "cursor")

            get_res = await bridge.handle_request(
                {"operation": "call", "tool_name": "workspace.get", "arguments": {"key": "cursor"}}
            )
            self.assertEqual(get_res, {"kind": "ok", "data": {"page": 2}})

            list_res = await bridge.handle_request({"operation": "call", "tool_name": "workspace.list", "arguments": {}})
            self.assertEqual(list_res["kind"], "ok")
            self.assertEqual(list_res["data"]["entry_count"], 1)

            call_res = await bridge.handle_request(
                _FakeToolCallRequest(operation="call", tool_name="echo_tool", arguments={"x": 1}, call_id="ok1")
            )
            self.assertEqual(call_res["kind"], "ok")
            self.assertEqual(call_res["data"], {"echo": {"x": 1}})

        self.assertEqual(store.get(scope, "cursor"), {"page": 2})

        # Without workspace_tx, workspace.* fails closed.
        bridge_no_ws = OrchestrationBridge(invoke_tool=invoke)
        no_ws = await bridge_no_ws.handle_request({"operation": "call", "tool_name": "workspace.get", "arguments": {"key": "k"}})
        self.assertEqual(no_ws["kind"], "error")
        self.assertEqual(no_ws["error"]["code"], "workspace_transaction_unavailable")

    async def test_tool_execution_result_normalization(self):
        prog_ctx = ToolExecutionContext(
            profile_user_id="alice",
            session_id="session-1",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            current_user_source_id="src-cur",
            client_mode="desktop_pet",
            result_consumer="program",
        )

        async def invoke(req: BridgeInvokeRequest) -> ToolExecutionResult:
            if req.tool_name == "accepted_tool":
                return _job_accepted_result(
                    "accepted_tool",
                    job_id="job_99",
                    duplicate=False,
                    job_status="queued",
                    control_state="running",
                    task_ref="task99",
                    context=prog_ctx,
                )
            if req.tool_name == "cap_error_tool":
                return ToolExecutionResult(
                    tool_type="cap_error_tool",
                    followup_context="boom",
                    capability_result=CapabilityResult(
                        is_error=True,
                        status="failed",
                        reason="bad_input",
                        content={"detail": "missing_arg"},
                    ),
                )
            if req.tool_name == "cap_error_no_value_tool":
                return ToolExecutionResult(
                    tool_type="cap_error_no_value_tool",
                    followup_context="error without value or content",
                    capability_result=CapabilityResult(is_error=True, status="rejected", reason="denied"),
                )
            if req.tool_name == "missing_contract_tool":
                return ToolExecutionResult(
                    tool_type="missing_contract_tool",
                    followup_context="honest raw model text",
                    state_updates={"capability_execution": {"status": "succeeded", "data": {"fake": 1}}},
                )
            if req.tool_name == "memory_partial_tool":
                return ToolExecutionResult(
                    tool_type="read_memory_timeline",
                    followup_context="partial timeline",
                    followup_envelope=ToolFollowupEnvelope(content="partial timeline", complete=False, continuation={"cursor": "p2"}),
                    capability_result=CapabilityResult(
                        is_error=False,
                        status="partial",
                        content={"status": "partial", "rows": [{"id": 1}]},
                    ),
                )
            return ToolExecutionResult(
                tool_type="browse_memory",
                followup_context="found 1 card",
                followup_envelope=ToolFollowupEnvelope(content="found 1 card", complete=False, continuation={"cursor": "p2"}),
                capability_result=CapabilityResult(
                    is_error=False,
                    status="ok",
                    content={"status": "ok", "hits": 1},
                    value={"status": "ok", "hits": 1},
                ),
            )

        async def wait(req: BridgeWaitRequest) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_type="accepted_tool",
                followup_context="done",
                capability_result=CapabilityResult(
                    is_error=False,
                    status="ok",
                    content={"ready": True},
                    value={"ready": True},
                ),
                state_updates={
                    "capability_execution": {
                        "status": "succeeded",
                        "generated_resources": [{"handle": "gen_99", "sha256": "abc"}],
                    }
                },
            )

        bridge = OrchestrationBridge(invoke_tool=invoke, wait_task=wait, poll_interval_seconds=0.0)

        bg_ok = await bridge.call("accepted_tool", {})
        self.assertEqual(bg_ok.kind, "ok")
        self.assertEqual(bg_ok.task_ref, "task99")
        self.assertEqual(bg_ok.data, {"ready": True})
        self.assertEqual(bg_ok.artifacts[0]["handle"], "gen_99")

        err = await bridge.call("cap_error_tool", {})
        self.assertEqual(err.kind, "error")
        self.assertEqual(err.error["code"], "bad_input")
        json.dumps(err.to_dict(), allow_nan=False)

        err_absent = await bridge.call("cap_error_no_value_tool", {})
        self.assertEqual(err_absent.kind, "error")
        self.assertEqual(err_absent.status, "rejected")
        self.assertEqual(err_absent.error["code"], "denied")
        json.dumps(err_absent.to_dict(), allow_nan=False)

        missing_contract = await bridge.call("missing_contract_tool", {})
        self.assertEqual(missing_contract.kind, "error")
        self.assertEqual(missing_contract.status, "failed")
        self.assertEqual(missing_contract.error["code"], "output_contract_unavailable")
        self.assertEqual(missing_contract.error["raw_text"], "honest raw model text")
        self.assertEqual(missing_contract.model_feedback, "honest raw model text")

        partial_ok = await bridge.call("memory_partial_tool", {})
        self.assertEqual(partial_ok.kind, "ok")
        self.assertEqual(partial_ok.status, "succeeded")
        self.assertEqual(partial_ok.data, {"status": "partial", "rows": [{"id": 1}]})
        self.assertFalse(partial_ok.complete)

        sync_ok = await bridge.call("browse_memory", {})
        self.assertEqual(sync_ok.kind, "ok")
        self.assertEqual(sync_ok.data, {"status": "ok", "hits": 1})
        self.assertFalse(sync_ok.complete)
        self.assertEqual(sync_ok.continuation, {"cursor": "p2"})

    async def test_strict_outcome_rejection_already_ended_and_cancelled_invoke_ledger(self):
        prog_ctx = ToolExecutionContext(
            profile_user_id="alice",
            session_id="session-1",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            current_user_source_id="src-cur",
            client_mode="desktop_pet",
            result_consumer="program",
        )

        class _DuckResult:
            state_updates = {"capability_execution": {"status": "succeeded", "data": {"fake": True}}}
            followup_context = "fake"

        invoke_started = asyncio.Event()

        async def invoke(req: BridgeInvokeRequest) -> Any:
            if req.tool_name == "mapping_no_status":
                return {"ok": True, "data": {"x": 1}}
            if req.tool_name == "duck_result":
                return _DuckResult()
            if req.tool_name == "job_rejected":
                return _job_failure_result("job_rejected", "queue_full", context=prog_ctx)
            if req.tool_name == "slow_hang":
                invoke_started.set()
                await asyncio.sleep(30.0)
                return {"status": "succeeded"}
            return _job_accepted_result("bg", job_id="job_1", duplicate=False, job_status="running", task_ref="task1", context=prog_ctx)

        async def cancel(req: BridgeCancelRequest) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_type="cancel_task",
                followup_context="task_ref=task1; status=already_ended; reason=completed",
                capability_result=CapabilityResult(
                    is_error=False,
                    status="already_ended",
                    reason="completed",
                    content={"status": "already_ended", "reason": "completed", "task_ref": req.task_ref, "ok": True},
                    value={"status": "already_ended", "reason": "completed", "task_ref": req.task_ref, "ok": True},
                ),
            )

        bridge = OrchestrationBridge(invoke_tool=invoke, wait_task=lambda _: None, cancel_task=cancel)

        no_status = await bridge.call("mapping_no_status", {})
        self.assertEqual(no_status.kind, "error")
        self.assertEqual(no_status.error["code"], "invalid_host_outcome")

        duck_res = await bridge.call("duck_result", {})
        self.assertEqual(duck_res.kind, "error")
        self.assertEqual(duck_res.error["code"], "invalid_host_outcome")

        rejected = await bridge.call("job_rejected", {})
        self.assertEqual(rejected.kind, "error")
        self.assertEqual(rejected.error["code"], "queue_full")

        handle = await bridge.start("bg", {})
        self.assertEqual(handle.task_ref, "task1")
        cancel_res = await bridge.cancel("task1")
        self.assertTrue(cancel_res.ok)
        self.assertTrue(cancel_res.confirmed)
        self.assertEqual(cancel_res.status, "already_terminal")
        self.assertEqual(cancel_res.reason, "completed")

        task = asyncio.create_task(bridge.call("slow_hang", {}, call_id="hung_1"))
        await asyncio.wait_for(invoke_started.wait(), timeout=2.0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        hung_entries = [entry for entry in bridge.ledger_snapshot() if entry.call_ref == "hung_1"]
        self.assertEqual(len(hung_entries), 1)
        self.assertEqual(hung_entries[0].status, "unknown_outcome")
        self.assertFalse(hung_entries[0].terminal)
        self.assertEqual(hung_entries[0].error_code, "cancelled_during_invoke")


if __name__ == "__main__":
    unittest.main()
