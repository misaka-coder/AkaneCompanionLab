from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import TurnIdentity
from companion_v01.agent.execution_rhythm import (
    ExecutionRhythmService,
    apply_execution_rhythm,
    record_batch_into_round_state,
    summarize_tool_batch,
)
from companion_v01.agent.loop.state import ToolRoundBudget, ToolRoundState
from companion_v01.agent.loop.tool_round import execute_tool_round
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.goals import GoalService
from companion_v01.jobs.tools.receipts import _job_accepted_result
from companion_v01.materials.generated.service import GeneratedFileService
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.handlers.generated_media import ManageGeneratedFileToolHandler
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.handlers.management_permissions import gate_extension_mutation
from companion_v01.tools.handlers.project_workspace import (
    ProjectInspectToolHandler,
    WorkspacePatchToolHandler,
    WorkspaceWriteToolHandler,
)
from companion_v01.tools.protocol.invocation import ToolInvocation, ValidationResult
from companion_v01.tools.results.envelopes import validation_failure_result
from companion_v01.tools.scheduling.batch import execute_tool_batch


class RealHandlerExecutionRhythmTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.workdir = self.root / "repo"
        self.workdir.mkdir()
        (self.workdir / "sample.py").write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")

        self.store = MemoryStore(self.root / "memstore")
        self.executor = TrustedLocalExecutor(
            workspace_root=self.root / "exec_ws",
            run_log_dir=self.root / "run_logs",
        )
        self.ws_service = ProjectWorkspaceService(
            store=self.store,
            execution_workspace_root=self.root / "exec_ws",
        )
        self.goal_service = GoalService(store=self.store)
        self.inbox_service = AttachmentInboxService(
            base_dir=self.root / "inbox",
            store=self.store,
        )
        self.generated_service = GeneratedFileService(
            base_dir=self.root / "generated",
            store=self.store,
            attachment_service=self.inbox_service,
        )
        self.ctx = ToolExecutionContext(
            profile_user_id="desktop",
            session_id="master",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            client_mode="desktop_pet",
            working_directory=str(self.workdir),
        )
        self.inspect_handler = ProjectInspectToolHandler(
            service=self.ws_service,
            execution_provider=self.executor,
        )
        self.patch_handler = WorkspacePatchToolHandler(
            service=self.ws_service,
            execution_provider=self.executor,
        )
        self.write_handler = WorkspaceWriteToolHandler(
            service=self.ws_service,
            execution_provider=self.executor,
        )
        self.goal_handler = ManageGoalToolHandler(service=self.goal_service)
        self.gen_handler = ManageGeneratedFileToolHandler(
            generated_file_service=self.generated_service,
            project_workspace_service=self.ws_service,
        )

    def _run_real_batch(
        self,
        calls: list[dict],
        *,
        round_index: int,
        rstate: dict,
        cancelled=None,
    ):
        handlers = {
            "project_inspect": self.inspect_handler,
            "apply_patch": self.patch_handler,
            "write_file": self.write_handler,
            "manage_goal": self.goal_handler,
            "manage_generated_file": self.gen_handler,
        }

        def handler_for(call):
            return handlers.get(str(call.get("type") or ""))

        def execute(call):
            handler = handler_for(call)
            return handler.execute(call=call, context=self.ctx)

        results = execute_tool_batch(
            calls,
            execute=execute,
            handler_for=handler_for,
            cancelled=cancelled,
            scope_id="master",
        )
        telemetry = summarize_tool_batch(
            round_index=round_index,
            calls=calls,
            results=results,
            handlers=[handler_for(call) for call in calls],
        )
        record_batch_into_round_state(rstate, telemetry)
        return results, telemetry

    def test_real_failed_patch_preserves_read_streak_and_mixed_batch_resets(self):
        rstate: dict = {}
        for idx in range(1, 7):
            _results, tel = self._run_real_batch(
                [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],
                round_index=idx,
                rstate=rstate,
            )
            self.assertTrue(tel.read_only_only)
            self.assertFalse(tel.has_anchoring)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 6)

        bad_patch = (
            "*** Begin Patch\n"
            "*** Update File: sample.py\n"
            "@@\n"
            "-nonexistent = 999\n"
            "+alpha = 2\n"
            "*** End Patch"
        )
        _results_fail, tel_fail = self._run_real_batch(
            [{"type": "apply_patch", "patch": bad_patch, "cwd": str(self.workdir)}],
            round_index=7,
            rstate=rstate,
        )
        self.assertFalse(tel_fail.has_anchoring)
        self.assertTrue(tel_fail.has_failure)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 7)
        self.assertEqual(rstate["error_streak"], 1)

        # Mixed real batch: bad patch + valid write_file -> write_file anchors while error_streak increments
        _results_mix, tel_mix = self._run_real_batch(
            [
                {"type": "apply_patch", "patch": bad_patch, "cwd": str(self.workdir)},
                {"type": "write_file", "path": "created.py", "content": "ok = True\n", "cwd": str(self.workdir)},
            ],
            round_index=8,
            rstate=rstate,
        )
        self.assertTrue(tel_mix.has_anchoring)
        self.assertTrue(tel_mix.has_failure)
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 0)
        self.assertEqual(rstate["error_streak"], 2)
        self.assertTrue((self.workdir / "created.py").exists())

    def test_real_goal_conflict_and_empty_generated_file_management_do_not_anchor(self):
        rstate: dict = {"read_streak": 4, "rounds_since_anchor": 4}
        _res_create, tel_create = self._run_real_batch(
            [{"type": "manage_goal", "action": "create", "objective": "track work"}],
            round_index=5,
            rstate=rstate,
        )
        self.assertTrue(tel_create.has_anchoring)
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 0)

        goal_id = self.goal_service.get_current(
            profile_user_id="desktop", session_id="master", character_pack_id="cecilia"
        )["goal_id"]
        self.goal_service.update(
            goal_id, 1, {"progress": "step 1"},
            profile_user_id="desktop", session_id="master", character_pack_id="cecilia",
        )

        # Bump read_streak back up, then issue stale-revision manage_goal update
        rstate["read_streak"] = 5
        rstate["rounds_since_anchor"] = 5
        _res_conflict, tel_conflict = self._run_real_batch(
            [{
                "type": "manage_goal",
                "action": "update",
                "goal_id": goal_id,
                "expected_revision": 1,
                "changes": {"progress": "stale"},
            }],
            round_index=6,
            rstate=rstate,
        )
        self.assertFalse(tel_conflict.has_anchoring)
        self.assertTrue(tel_conflict.has_failure)
        self.assertEqual(rstate["read_streak"], 5)
        self.assertEqual(rstate["rounds_since_anchor"], 6)
        self.assertEqual(rstate["error_streak"], 1)

        # Real manage_generated_file delete on missing target produces no managed event -> does not anchor
        _res_gen_fail, tel_gen_fail = self._run_real_batch(
            [{"type": "manage_generated_file", "action": "delete", "targets": ["gen_missing"]}],
            round_index=7,
            rstate=rstate,
        )
        self.assertFalse(tel_gen_fail.has_anchoring)
        self.assertFalse(tel_gen_fail.has_failure)
        self.assertEqual(rstate["read_streak"], 5)
        self.assertEqual(rstate["rounds_since_anchor"], 7)

        # Reading source text containing status=running / <tool_use_error> via real project_inspect stays read_only & non-failing
        (self.workdir / "status_sample.py").write_text(
            'status="running"\ntask_ref="task1"; status=queued\n# <tool_use_error>\n{"ok": false}\n',
            encoding="utf-8",
        )
        _res_src, tel_src = self._run_real_batch(
            [{"type": "project_inspect", "action": "read", "path": "status_sample.py", "cwd": str(self.workdir)}],
            round_index=8,
            rstate=rstate,
        )
        self.assertTrue(tel_src.read_only_only)
        self.assertFalse(tel_src.has_failure)
        self.assertFalse(tel_src.has_queued_only)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 8)

        # Real manage_generated_file register on real file anchors and resets streaks
        exec_ws_dir = self.root / "exec_ws"
        exec_ws_dir.mkdir(exist_ok=True)
        target_file = exec_ws_dir / "deliverable.txt"
        target_file.write_text("ready\n", encoding="utf-8")
        _res_gen_ok, tel_gen_ok = self._run_real_batch(
            [{"type": "manage_generated_file", "action": "register", "path": str(target_file)}],
            round_index=8,
            rstate=rstate,
        )
        self.assertTrue(tel_gen_ok.has_anchoring)
        self.assertFalse(tel_gen_ok.has_failure)
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 0)

    def test_real_scheduler_cancellation_queued_jobs_validation_and_permission_gates(self):
        rstate: dict = {"read_streak": 6, "rounds_since_anchor": 6}

        # 1. Cancelled write_file in real execute_tool_batch preserves read_streak
        calls = [
            {"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)},
            {"type": "write_file", "path": "should_not_write.py", "content": "x=1\n", "cwd": str(self.workdir)},
        ]
        cancelled_flags = iter([False, True])
        results, tel_cancel = self._run_real_batch(
            calls,
            round_index=7,
            rstate=rstate,
            cancelled=lambda: next(cancelled_flags, True),
        )
        self.assertEqual(len(results), 2)
        self.assertFalse((self.workdir / "should_not_write.py").exists())
        self.assertFalse(tel_cancel.has_anchoring)
        self.assertTrue(tel_cancel.has_failure)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 7)

        # 2. Real background_job_accepted for slow write_file & slow run_command does not anchor or clear read_streak
        bg_write = _job_accepted_result("write_file", job_id="job1", duplicate=False, job_status="queued", task_ref="task1")
        bg_cmd = _job_accepted_result("run_command", job_id="job2", duplicate=False, job_status="running", task_ref="task2")
        tel_bg = summarize_tool_batch(
            round_index=8,
            calls=[{"type": "write_file", "path": "x.py"}, {"type": "run_command", "command": "sleep 5"}],
            results=[bg_write, bg_cmd],
        )
        self.assertFalse(tel_bg.has_anchoring)
        self.assertFalse(tel_bg.has_confirmed_execution)
        self.assertTrue(tel_bg.has_queued_only)
        self.assertFalse(tel_bg.has_failure)
        record_batch_into_round_state(rstate, tel_bg)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 8)

        # 3. Real validation_failure_result and gate_extension_mutation blocked/approval_required
        val_fail, _env = validation_failure_result(
            invocation=ToolInvocation(id="inv1", name="apply_patch", arguments={}),
            validation=ValidationResult.fail("invalid_arguments", "missing patch"),
        )
        gate_blocked = gate_extension_mutation(
            tool_type="manage_skill",
            action="publish",
            display_name="技能发布",
            effects=("publish_skill",),
            call={"type": "manage_skill", "action": "publish", "name": "demo"},
            context=self.ctx,
            config_base_dir=self.root / "cfg",
        )
        self.assertIsNotNone(gate_blocked)
        tel_gate = summarize_tool_batch(
            round_index=9,
            calls=[{"type": "apply_patch"}, {"type": "manage_skill", "action": "publish"}],
            results=[val_fail, gate_blocked],
        )
        self.assertFalse(tel_gate.has_anchoring)
        self.assertTrue(tel_gate.has_failure)
        record_batch_into_round_state(rstate, tel_gate)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 9)
        self.assertEqual(rstate["error_streak"], 1)

    def test_execute_tool_round_long_read_with_active_goal_triggers_after_failed_patch(self):
        self.goal_service.create(
            objective="verify active goal long read reminder",
            profile_user_id="desktop",
            session_id="master",
            character_pack_id="cecilia",
        )
        svc = ExecutionRhythmService(self.root / "execution_rhythm.json")
        cfg, rev = svc.load_config()
        payload = cfg.to_dict()
        # Use streakThreshold=3 so extended active-goal threshold is 6
        payload["rules"][1]["streakThreshold"] = 3
        payload["rules"][1]["injectionMode"] = "ephemeral_once"
        svc.save_config(payload, expected_revision=rev)

        captured_feedbacks: list[str] = []

        def fake_batch(**kwargs):
            ctx = kwargs["request_context"]
            calls = kwargs["tool_calls"]
            call = calls[0]
            if call["type"] == "apply_patch":
                res = self.patch_handler.execute(call=call, context=self.ctx)
            elif call["type"] == "run_command":
                res = _job_accepted_result("run_command", job_id="cmd1", duplicate=False, job_status="running", task_ref="cmd1")
            else:
                res = self.inspect_handler.execute(call=call, context=self.ctx)
            ctx["_execution_rhythm_telemetry"] = summarize_tool_batch(
                round_index=ctx["_tool_round_index"],
                calls=calls,
                results=[res],
            )
            return [res], []

        def fake_continuation(engine, turn, state, **kwargs):
            captured_feedbacks.append(str(kwargs.get("round_control_feedback") or ""))
            if False:
                yield {}
            return {"emotion": "calm", "speech": "next", "speech_segments": ["next"], "tool_call": None}

        engine = SimpleNamespace(
            execution_rhythm_service=svc,
            goal_service=self.goal_service,
            host_subagent_jobs=None,
            memcore_manager=SimpleNamespace(enabled=False),
            turn_coordinator=None,
            _record_assistant_preface_for_tool_call=lambda **_kw: "",
            _tool_call_uses_native_history=lambda _call: True,
            _build_tool_working_stream_event=lambda _call: {},
            _execute_and_record_tool_batch=fake_batch,
            _tool_batch_memcore_failure=lambda _res: None,
            _recompute_turn_execution_target=lambda **kw: kw["current_target"],
        )
        turn = SimpleNamespace(
            agent_session=None,
            identity=TurnIdentity(
                profile_user_id="desktop",
                session_id="master",
                character_pack_id="cecilia",
                domain_profile_id="",
                actor_stable_id="desktop:master",
                actor_display_name="master",
                trace_id="test",
            ),
            memory=SimpleNamespace(turn_id="turn_long", source_id="user_long"),
            prompt=SimpleNamespace(
                execution_target=SimpleNamespace(protocol="openai"),
                chat_model_override="",
                exclude_source_ids=[],
                request_projection_state={},
            ),
            request=SimpleNamespace(
                now_ts=1700000000,
                date_label="2026-11-14",
                time_of_day="afternoon",
                streaming=False,
                turn_control_id="",
                payload={},
                client_context=None,
                plugin_external_event=None,
            ),
        )
        state = ToolRoundState(
            final_output={"emotion": "normal", "speech": ""},
            recent_raw_for_turn=[],
            budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2, round_index=0),
        )
        bad_patch = (
            "*** Begin Patch\n"
            "*** Update File: sample.py\n"
            "@@\n"
            "-missing = 1\n"
            "+alpha = 2\n"
            "*** End Patch"
        )
        sequence = [
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],  # read_streak=3 -> suppressed (active goal)
            [{"type": "apply_patch", "patch": bad_patch, "cwd": str(self.workdir)}],  # failed patch preserves read_streak=3
            [{"type": "run_command", "command": "sleep 10"}],  # queued/running command preserves read_streak=3
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],  # read_streak=4
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],  # read_streak=5
            [{"type": "project_inspect", "action": "read", "path": "sample.py", "cwd": str(self.workdir)}],  # read_streak=6 -> triggers!
        ]
        with patch("companion_v01.agent.loop.tool_round.generate_continuation_round", side_effect=fake_continuation):
            for idx, batch in enumerate(sequence, start=1):
                batch[0]["id"] = f"c{idx}"
                list(
                    execute_tool_round(
                        engine,
                        turn,
                        state,
                        tool_calls=batch,
                        provider_continuation=None,
                        native_reasoning_content="",
                    )
                )

        self.assertEqual(state.execution_rhythm_state["read_streak"], 6)
        self.assertEqual(state.execution_rhythm_state["rounds_since_anchor"], 8)
        self.assertEqual(captured_feedbacks[2], "")  # suppressed at read_streak=3
        self.assertIn("已连续 6 轮只读排查", captured_feedbacks[-1])
        self.assertIn("阶段进展", captured_feedbacks[-1])
        self.assertIn("同 revision", captured_feedbacks[-1])


if __name__ == "__main__":
    unittest.main()
