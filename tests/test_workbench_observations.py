"""Actual tool boundaries and durable desktop notifications, without a model."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from types import SimpleNamespace
import unittest

from companion_v01.engine_services.tool_hooks import ToolHooksMixin
from companion_v01.jobs.observations import observation_scope
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.routes.think import build_think_router
from tests.test_workbench_sessions import WorkbenchSessionTests


class ToolObservationTests(unittest.TestCase):
    def execute(self, action, call=None):
        host = ToolHooksMixin()
        host._execute_tool_call = action
        return host._execute_tool_call_with_hooks(call=call or {"type": "run_command"}, final_output={},
            profile_user_id="owner", session_id="desk", character_pack_id="akane", now_ts=0,
            current_user_source_id="", client_context=SimpleNamespace(), memory_exclude_source_ids=[], request_context={})

    def test_start_precedes_action_and_result_retains_real_status_without_reasoning(self):
        events = []
        def action(**kwargs):
            self.assertEqual(events[0][0], "tool_start")
            return ToolExecutionResult(tool_type="run_command", followup_context="真实输出",
                stream_events=[{"type": "tool_execution_failed", "status": "failed", "reason": "exit_nonzero"}],
                state_updates={"capability_execution": {"run_id": "exec1", "exit_code": 3}})
        with observation_scope(lambda *event: events.append(event)):
            result = self.execute(action, {"type": "run_command", "command": "example", "api_key": "secret",
                                          "_native_reasoning_content": "private reasoning"})
        self.assertEqual(result.followup_context, "真实输出")
        self.assertEqual(json.loads(events[0][2]), {"command": "example", "api_key": "<configured>"})
        self.assertIn("example",events[0][1]["summary"])
        self.assertNotIn("secret",events[0][1]["summary"])
        self.assertEqual(events[1][1]["status"], "failed")
        self.assertEqual(events[1][1]["execution"]["exit_code"], 3)
        self.assertNotIn("private reasoning", repr(events))

    def test_stage_timings_remain_facts_and_do_not_replace_the_total(self):
        events = []
        timing = {"admission_ms": 1400, "business_execution_ms": 950, "foreground_wait_ms": 1000,
                  "internal_private_field": 123}
        with observation_scope(lambda *event: events.append(event)):
            self.execute(lambda **_: ToolExecutionResult(tool_type="project_inspect", execution_timing=timing))
        result = events[-1][1]
        self.assertEqual(result["timing"], {k: timing[k] for k in (
            "admission_ms", "business_execution_ms", "foreground_wait_ms")})
        self.assertGreaterEqual(result["duration_ms"], 0)
        self.assertNotIn("internal_private_field", repr(events))

    def test_workspace_rejection_and_bad_args_have_distinct_observation_facts(self):
        from companion_v01.tools.handlers.project_workspace import WorkspacePatchToolHandler
        from companion_v01.tools.protocol.invocation import ToolInvocation, ValidationResult
        from companion_v01.tools.results.envelopes import validation_failure_result

        handler = WorkspacePatchToolHandler(service=None)
        events = []
        with observation_scope(lambda *event: events.append(event)):
            self.execute(lambda **_: handler._result({"status": "rejected", "reason": "hunk_not_applicable"}),
                         {"type": "apply_patch", "patch": "fixture"})
            meta, content = events[-1][1:]
            self.assertEqual((meta["status"], meta["reason"], meta["output_source"]),
                             ("failed", "hunk_not_applicable", "capability_result"))
            self.assertEqual(json.loads(content)["reason"], "hunk_not_applicable")
            for args, problem in (({}, "required_field"), ({"patch": 3}, "invalid_type")):
                call = {"type": "apply_patch", **args}
                validation = ValidationResult.fail("bad_args", handler.argument_error(call))
                rejected, _ = validation_failure_result(invocation=ToolInvocation(name="apply_patch", arguments=args),
                                                        validation=validation)
                self.execute(lambda **_: rejected, call)
                meta, content = events[-1][1:]
                self.assertEqual((meta["status"], meta["reason"], meta["output_source"]),
                                 ("rejected", "bad_args", "model_feedback"))
                self.assertIn(problem, content)

    def test_sink_failure_never_repeats_or_changes_executed_action(self):
        calls = []
        expected = ToolExecutionResult(tool_type="run_command", followup_context="ok")
        def action(**kwargs):
            calls.append(True)
            return expected
        def broken(*args):
            raise OSError("display database unavailable")
        with self.assertLogs("akane.observations", level="ERROR"), observation_scope(broken):
            self.assertIs(self.execute(action), expected)
        self.assertEqual(calls, [True])

    def test_parallel_contexts_do_not_leak_across_agents(self):
        first, second = [], []
        with ThreadPoolExecutor(2) as pool:
            with observation_scope(lambda *e: first.append(e)):
                one = pool.submit(copy_context().run, self.execute, lambda **k: ToolExecutionResult(tool_type="one"))
            with observation_scope(lambda *e: second.append(e)):
                two = pool.submit(copy_context().run, self.execute, lambda **k: ToolExecutionResult(tool_type="two"))
            one.result()
            two.result()
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertNotEqual(first[0][1]["call_ref"], second[0][1]["call_ref"])


class WorkbenchQueuedNotificationTests(WorkbenchSessionTests):
    async def test_later_role_notification_uses_original_queue_without_open_satellite(self):
        await self.get("/sessions")
        build_think_router(engine=self.engine, public_guard=SimpleNamespace(), runtime_metrics=SimpleNamespace(),
            log_event=lambda *a, **k: None, session_work_queue=self.queue,
            turn_coordinator=self.engine.turn_coordinator, desktop_workbench=self.workbench,
            desktop_agent_event_available=lambda: False)
        self.engine.release.set()
        receipt = await self.queue.enqueue(session_key="owner\0desktop", profile_user_id="owner", session_id="desktop",
            kind="turn", source="desktop_pet", source_event_id="later-message",
            payload={"turn_payload": {**self.identity, "client_mode": "desktop_pet", "message": "内部来信"}})
        await self.wait_for(lambda: self.inbox.get(receipt["item_id"]).status in {"committed", "failed"})
        self.assertEqual(self.inbox.get(receipt["item_id"]).status, "committed")
        events = self.workbench.events(self.scope, "")["events"]
        self.assertTrue(any(e["type"] == "final" and e["data"]["text"] for e in events))

    async def test_durable_observations_survive_more_than_public_progress_limit(self):
        sink = self.workbench.observer(self.scope, "", "long-run", epoch=1)
        for number in range(65):
            sink("tool_start", {"call_ref": str(number), "tool_type": "read_file"}, "source input")
            sink("tool_result", {"call_ref": str(number), "status": "succeeded"}, "body" * 4000)
        page = self.workbench.events(self.scope, "", limit=200)
        self.assertEqual(len(page["events"]), 130)
        self.assertNotIn("bodybody", repr(page))
        # The conversation/MemCore store is not the observation store.
        self.engine.store = None
        from companion_v01.jobs.store.service import HostJobStore
        reopened = HostJobStore(self.root / "jobs.db")
        self.assertEqual(len(reopened.agent_view_events(**self.scope.view_coordinates(), limit=200)["events"]), 130)
