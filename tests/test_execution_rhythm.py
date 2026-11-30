from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from companion_v01.agent.execution_rhythm import (
    ExecutionRhythmRevisionConflict,
    ExecutionRhythmService,
    ExecutionRhythmStore,
    REMINDER_PREFIX,
    RhythmEvaluationContext,
    apply_execution_rhythm,
    classify_tool_call,
    default_config_payload,
    evaluate_rules,
    inspect_tool_result_failure,
    normalize_rhythm_config,
    record_batch_into_round_state,
    resolve_trigger_origin,
    summarize_tool_batch,
)
from companion_v01.agent.contracts import TurnIdentity
from companion_v01.agent.loop.state import ToolRoundBudget, ToolRoundState
from companion_v01.agent.loop.tool_round import execute_tool_round
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.memcore_integration.compaction.scheduling import MemcoreCompactionMixin
from companion_v01.routes.execution_rhythm import build_execution_rhythm_router
from akane_plugin import CapabilityResult
from companion_v01.tools.contracts import ToolExecutionResult, ToolMetadata


class ExecutionRhythmUnitTests(unittest.TestCase):
    def test_store_roundtrip_cas_and_restore_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExecutionRhythmStore(Path(tmp) / "execution_rhythm.json")
            cfg, rev1 = store.load()
            self.assertTrue(cfg.enabled)
            self.assertEqual([r.id for r in cfg.rules], [
                "context_pressure",
                "unanchored_read_streak",
                "subagent_guidance",
                "repeated_tool_friction",
            ])

            payload = cfg.to_dict()
            payload["rules"][0]["thresholdPct"] = 90
            payload["rules"][1]["promptTemplate"] = "自定义只读提醒：{read_streak}"
            updated, rev2 = store.save(payload, expected_revision=rev1)
            self.assertNotEqual(rev1, rev2)
            self.assertEqual(updated.rule_map()["context_pressure"].threshold_pct, 90)

            with self.assertRaises(ExecutionRhythmRevisionConflict):
                store.save(payload, expected_revision=rev1)

            restored_one, rev3 = store.restore_defaults(rule_id="context_pressure", expected_revision=rev2)
            self.assertEqual(restored_one.rule_map()["context_pressure"].threshold_pct, 80)
            self.assertEqual(restored_one.rule_map()["unanchored_read_streak"].prompt_template, "自定义只读提醒：{read_streak}")

            restored_all, _rev4 = store.restore_defaults(expected_revision=rev3)
            self.assertEqual(restored_all.to_dict(), normalize_rhythm_config(default_config_payload()).to_dict())

    def test_default_prompts_have_no_redundant_tool_permission_disclaimer(self):
        cfg = normalize_rhythm_config(default_config_payload())
        for rule in cfg.rules:
            self.assertNotIn("不限制继续调用工具", rule.prompt_template)
            self.assertNotIn("工具仍然可用", rule.prompt_template)

    def test_checkpoint_and_targeted_read_defaults_preserve_policy(self):
        rules = normalize_rhythm_config(default_config_payload()).rule_map()
        pressure = rules["context_pressure"]
        self.assertEqual((pressure.threshold_pct, pressure.hysteresis_pct, pressure.max_triggers_per_turn), (80, 70, 0))
        self.assertFalse(pressure.suppress_if_active_goal)
        for instruction in (
            "更新同一份", "用户最新约束", "证据位置", "已排除的方向", "尚未证实的假设",
            "验证结果", "下一步最小验证", "不写入凭据", "压缩后先读这份文档",
            "只读任务不因此获得写文件权限", "不声称已落盘",
        ):
            self.assertIn(instruction, pressure.prompt_template)
        read = rules["unanchored_read_streak"]
        self.assertEqual((read.streak_threshold, read.cooldown_rounds), (6, 4))
        self.assertTrue(read.suppress_if_active_goal)
        for instruction in ("先说明本次要验证的具体问题", "符号、调用点", "独立的待验证问题", "避免并发整篇读取"):
            self.assertIn(instruction, read.prompt_template)
        for instruction in ("阶段进展", "同 revision", "新疑点"):
            self.assertIn(instruction, read.prompt_template)

    def test_saved_custom_templates_survive_new_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ExecutionRhythmStore(Path(tmp) / "execution_rhythm.json")
            payload = default_config_payload()
            payload["rules"][0]["promptTemplate"] = "自定义压力提醒 {current_tokens}"
            payload["rules"][0]["thresholdPct"] = 91
            saved, revision = store.save(payload)
            loaded, reloaded_revision = store.load()
            self.assertEqual(loaded.to_dict(), saved.to_dict())
            self.assertEqual(revision, reloaded_revision)
            restored, _ = store.restore_defaults(rule_id="unanchored_read_streak", expected_revision=revision)
            self.assertEqual(restored.rule_map()["context_pressure"].prompt_template, "自定义压力提醒 {current_tokens}")
            self.assertEqual(restored.rule_map()["context_pressure"].threshold_pct, 91)

    def test_tool_classification_and_failure_detection(self):
        self.assertEqual(classify_tool_call({"type": "project_inspect", "action": "read"}), "read_only")
        self.assertEqual(classify_tool_call({"type": "manage_goal", "action": "get"}), "read_only")
        self.assertEqual(classify_tool_call({"type": "manage_goal", "action": "create"}), "anchoring")
        self.assertEqual(classify_tool_call({"type": "manage_subagents", "action": "list"}), "read_only")
        self.assertEqual(classify_tool_call({"type": "apply_patch", "patch": "..."}), "anchoring")
        self.assertEqual(classify_tool_call({"type": "run_command", "command": "pytest"}), "execution")

        custom_read = SimpleNamespace(tool_metadata=lambda: ToolMetadata(operation="read"))
        custom_write = SimpleNamespace(tool_metadata=lambda: ToolMetadata(operation="write"))
        self.assertEqual(classify_tool_call({"type": "custom_reader"}, handler=custom_read), "read_only")
        self.assertEqual(classify_tool_call({"type": "custom_writer"}, handler=custom_write), "execution")

        ok_res = ToolExecutionResult(tool_type="project_inspect", followup_context='{"ok": true}')
        self.assertEqual(inspect_tool_result_failure(ok_res), (False, ""))

        err_res = ToolExecutionResult(
            tool_type="apply_patch",
            followup_context=json.dumps({"ok": False, "reason": "hunk_not_applicable"}),
        )
        failed, summary = inspect_tool_result_failure(err_res)
        self.assertTrue(failed)
        self.assertIn("hunk_not_applicable", summary)

        stream_err = ToolExecutionResult(
            tool_type="run_command",
            stream_events=[{"type": "tool_execution_failed", "status": "failed", "reason": "exit_1"}],
        )
        failed2, summary2 = inspect_tool_result_failure(stream_err)
        self.assertTrue(failed2)
        self.assertIn("exit_1", summary2)

    def test_trigger_origin_distinguishes_parent_human_working_and_delegated_subagent(self):
        parent_turn = SimpleNamespace(agent_session=None, request=SimpleNamespace(plugin_external_event=None))
        self.assertEqual(resolve_trigger_origin(parent_turn), ("parent_chat", False))

        human_ws_turn = SimpleNamespace(
            agent_session=SimpleNamespace(agent_id="sub1"),
            request=SimpleNamespace(plugin_external_event=None),
        )
        self.assertEqual(resolve_trigger_origin(human_ws_turn), ("human_working_session", True))

        human_ws_followup = SimpleNamespace(
            agent_session=SimpleNamespace(agent_id="sub1"),
            request=SimpleNamespace(
                plugin_external_event={"source": "subagent.input", "data": {"agent_sender": "human"}}
            ),
        )
        self.assertEqual(resolve_trigger_origin(human_ws_followup), ("human_working_session", True))

        delegated_turn = SimpleNamespace(
            agent_session=SimpleNamespace(agent_id="sub1"),
            request=SimpleNamespace(
                plugin_external_event={"source": "subagent.input", "data": {"agent_sender": "parent_model"}}
            ),
        )
        self.assertEqual(resolve_trigger_origin(delegated_turn), ("delegated_by_agent", True))

    def test_rule_evaluation_hysteresis_suppression_and_streaks(self):
        cfg = normalize_rhythm_config(default_config_payload())
        round_state: dict = {}

        # 1. Read-only streak triggers at 6 when no active goal, suppressed when active goal present
        ctx_read = RhythmEvaluationContext(
            trigger_origin="parent_chat",
            session_id="master",
            is_subagent=False,
            tool_rounds=6,
            read_streak=6,
            rounds_since_anchor=6,
            error_streak=0,
            last_error_summary="",
            has_active_goal=True,
            has_running_subagent=False,
            current_tokens=40000,
            trigger_tokens=200000,
            pressure_pct=20.0,
            pressure_source="reported",
            working_generation_token="g1",
        )
        fired, events = evaluate_rules(cfg, ctx_read, round_state, now_ts=100)
        self.assertEqual(fired, [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].outcome, "suppressed")
        self.assertEqual(events[0].reason, "active_goal_present")

        ctx_read_no_goal = replace(ctx_read, has_active_goal=False)
        fired, events = evaluate_rules(cfg, ctx_read_no_goal, round_state, now_ts=101)
        self.assertEqual([r.id for r, _ in fired], ["unanchored_read_streak"])
        self.assertIn(REMINDER_PREFIX, fired[0][1])
        self.assertIn("连续 6 轮", fired[0][1])
        self.assertIn("先说明本次要验证的具体问题", fired[0][1])

        # 2. Subagent guidance enabled for human_working_session, suppressed if delegated_by_agent or running subagent
        ctx_sub_human = replace(
            ctx_read,
            trigger_origin="human_working_session",
            is_subagent=True,
            tool_rounds=8,
            read_streak=2,
            rounds_since_anchor=8,
            has_running_subagent=False,
        )
        fired_sub, _ = evaluate_rules(cfg, ctx_sub_human, round_state, now_ts=102)
        self.assertEqual([r.id for r, _ in fired_sub], ["subagent_guidance"])

        ctx_sub_delegated = replace(ctx_sub_human, trigger_origin="delegated_by_agent")
        fired_del, events_del = evaluate_rules(cfg, ctx_sub_delegated, {}, now_ts=103)
        self.assertEqual(fired_del, [])
        self.assertEqual(events_del[0].reason, "scope_excluded:delegated_by_agent")

        # 3. Context pressure edge trigger + hysteresis unlock on compaction generation change
        p_state: dict = {}
        ctx_86 = replace(
            ctx_read,
            tool_rounds=1,
            read_streak=1,
            rounds_since_anchor=1,
            current_tokens=172000,
            pressure_pct=86.0,
            working_generation_token="seg:0",
        )
        fired_p1, _ = evaluate_rules(cfg, ctx_86, p_state, now_ts=104)
        self.assertEqual([r.id for r, _ in fired_p1], ["context_pressure"])
        self.assertIn("172,000 / 200,000 tokens（86%）", fired_p1[0][1])
        self.assertIn("更新同一份", fired_p1[0][1])

        # Still at 88% before compaction -> latched (suppressed)
        ctx_88 = replace(ctx_86, tool_rounds=2, pressure_pct=88.0)
        fired_p2, events_p2 = evaluate_rules(cfg, ctx_88, p_state, now_ts=105)
        self.assertEqual(fired_p2, [])
        self.assertEqual(events_p2[0].reason, "hysteresis_latched")

        # Compaction commits and pressure drops below threshold -> unlocks, then fires again at 87%
        ctx_after_compact = replace(
            ctx_86,
            tool_rounds=3,
            pressure_pct=55.0,
            working_generation_token="seg:1",
        )
        evaluate_rules(cfg, ctx_after_compact, p_state, now_ts=106)
        ctx_87_again = replace(
            ctx_86,
            tool_rounds=4,
            pressure_pct=87.0,
            working_generation_token="seg:1",
        )
        fired_p3, _ = evaluate_rules(cfg, ctx_87_again, p_state, now_ts=107)
        self.assertEqual([r.id for r, _ in fired_p3], ["context_pressure"])

        # Third compaction cycle still fires when default maxTriggersPerTurn == 0 (unlimited)
        evaluate_rules(
            cfg,
            replace(ctx_86, tool_rounds=5, pressure_pct=55.0, working_generation_token="seg:2"),
            p_state,
            now_ts=108,
        )
        fired_p4, _ = evaluate_rules(
            cfg,
            replace(ctx_86, tool_rounds=6, pressure_pct=87.0, working_generation_token="seg:2"),
            p_state,
            now_ts=109,
        )
        self.assertEqual([r.id for r, _ in fired_p4], ["context_pressure"])

    def test_batch_telemetry_updates_round_state(self):
        rstate: dict = {}
        b1 = summarize_tool_batch(
            round_index=1,
            calls=[{"type": "project_inspect", "action": "read"}],
            results=[ToolExecutionResult(tool_type="project_inspect", followup_context="ok")],
        )
        record_batch_into_round_state(rstate, b1)
        self.assertEqual(rstate["read_streak"], 1)
        self.assertEqual(rstate["rounds_since_anchor"], 1)

        b2 = summarize_tool_batch(
            round_index=2,
            calls=[{"type": "apply_patch", "patch": "..."}],
            results=[ToolExecutionResult(tool_type="apply_patch", followup_context="ok")],
        )
        record_batch_into_round_state(rstate, b2)
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 0)

        b3 = summarize_tool_batch(
            round_index=3,
            calls=[{"type": "apply_patch", "patch": "..."}],
            results=[ToolExecutionResult(tool_type="apply_patch", followup_context='{"ok": false, "reason": "mismatch"}')],
        )
        record_batch_into_round_state(rstate, b3)
        self.assertFalse(b3.has_anchoring)
        self.assertTrue(b3.has_failure)
        self.assertEqual(rstate["error_streak"], 1)
        self.assertIn("mismatch", rstate["last_error_summary"])
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 1)

    def test_paired_telemetry_rejects_failed_missing_cancelled_queued_and_allows_mixed(self):
        self.assertEqual(classify_tool_call({"type": "manage_skill", "action": "validate"}), "read_only")
        self.assertEqual(classify_tool_call({"type": "manage_skill", "action": "publish"}), "anchoring")
        self.assertEqual(classify_tool_call({"type": "manage_extension", "action": "list"}), "read_only")
        self.assertEqual(classify_tool_call({"type": "manage_extension", "action": "test_source"}), "execution")
        self.assertEqual(classify_tool_call({"type": "mcp_manage", "action": "list"}), "read_only")

        rstate = {"read_streak": 6, "rounds_since_anchor": 6, "error_streak": 0}

        # 1. Failed anchoring preserves read_streak and advances rounds_since_anchor
        failed_patch = summarize_tool_batch(
            round_index=7,
            calls=[{"type": "apply_patch", "patch": "..."}],
            results=[
                ToolExecutionResult(
                    tool_type="apply_patch",
                    stream_events=[{"type": "project_workspace_result", "status": "rejected"}],
                    state_updates={"project_workspace": {"status": "rejected", "reason": "hunk_not_applicable"}},
                    followup_context="patch rejected",
                )
            ],
        )
        self.assertFalse(failed_patch.has_anchoring)
        self.assertTrue(failed_patch.has_failure)
        record_batch_into_round_state(rstate, failed_patch)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 7)
        self.assertEqual(rstate["error_streak"], 1)

        # 2. Missing result cannot anchor and preserves read_streak
        missing = summarize_tool_batch(
            round_index=8,
            calls=[{"type": "write_file", "path": "a.py"}],
            results=[],
        )
        self.assertFalse(missing.has_anchoring)
        self.assertTrue(missing.has_missing_result)
        record_batch_into_round_state(rstate, missing)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 8)

        # 3. Cancelled anchoring cannot anchor and preserves read_streak
        cancelled = summarize_tool_batch(
            round_index=9,
            calls=[{"type": "write_file", "path": "a.py"}],
            results=[
                ToolExecutionResult(
                    tool_type="write_file",
                    stream_events=[{"type": "tool_execution_cancelled", "status": "cancelled", "reason": "turn_cancelled"}],
                    followup_context="<tool_use_error>Cancelled before execution.</tool_use_error>",
                )
            ],
        )
        self.assertFalse(cancelled.has_anchoring)
        self.assertTrue(cancelled.has_failure)
        record_batch_into_round_state(rstate, cancelled)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 9)
        self.assertEqual(rstate["error_streak"], 1)

        # 4. Queued background_job_accepted and CapabilityResult pending receipts cannot anchor and preserve read_streak
        queued_bg = summarize_tool_batch(
            round_index=10,
            calls=[{"type": "write_file", "path": "a.py"}, {"type": "run_command", "command": "sleep 5"}],
            results=[
                ToolExecutionResult(
                    tool_type="write_file",
                    stream_events=[{"type": "background_job_accepted", "status": "accepted", "job_status": "queued"}],
                    state_updates={"capability_execution": {"status": "accepted", "job_status": "queued"}},
                    followup_context="task_ref=task1; status=queued",
                ),
                ToolExecutionResult(
                    tool_type="run_command",
                    capability_result=CapabilityResult(status="running", is_error=False),
                    followup_context="running",
                ),
            ],
        )
        self.assertFalse(queued_bg.has_anchoring)
        self.assertTrue(queued_bg.has_queued_only)
        self.assertFalse(queued_bg.has_failure)
        record_batch_into_round_state(rstate, queued_bg)
        self.assertEqual(rstate["read_streak"], 6)
        self.assertEqual(rstate["rounds_since_anchor"], 10)
        self.assertEqual(rstate["error_streak"], 0)

        # 5. Source text / unrelated source_preview with status=running or <tool_use_error> is NOT misjudged
        source_read = summarize_tool_batch(
            round_index=11,
            calls=[
                {"type": "project_inspect", "action": "read", "path": "tool_trace.py"},
                {"type": "run_command", "command": "python -c print"},
            ],
            results=[
                ToolExecutionResult(
                    tool_type="project_inspect",
                    stream_events=[{"type": "source_preview", "status": "running"}],
                    followup_context='{"ok": false}\nstatus=running\ntask_ref=task1; status=queued',
                ),
                ToolExecutionResult(
                    tool_type="run_command",
                    stream_events=[{"type": "capability_execution_result", "status": "completed"}],
                    followup_context='if "<tool_use_error>" in text: status=running',
                ),
            ],
        )
        self.assertFalse(source_read.has_failure)
        self.assertFalse(source_read.has_queued_only)
        self.assertTrue(source_read.has_confirmed_execution)
        self.assertFalse(source_read.read_only_only)

        # 6. Failed partial event on manage_generated_file cannot anchor even with matching event type
        bad_partial = summarize_tool_batch(
            round_index=12,
            calls=[{"type": "manage_generated_file", "action": "delete", "targets": ["gen_1"]}],
            results=[
                ToolExecutionResult(
                    tool_type="manage_generated_file",
                    stream_events=[
                        {"type": "generated_files_managed", "status": "failed", "managed": []},
                        {"type": "generated_files_manage_failed", "failures": [{"target": "gen_1"}]},
                    ],
                )
            ],
        )
        self.assertFalse(bad_partial.has_anchoring)
        self.assertTrue(bad_partial.has_failure)

        # 7. CapabilityResult error fails anchoring even without stream_events
        cap_err = summarize_tool_batch(
            round_index=13,
            calls=[{"type": "write_file", "path": "c.py"}],
            results=[
                ToolExecutionResult(
                    tool_type="write_file",
                    capability_result=CapabilityResult(is_error=True, status="failed", reason="disk_full"),
                )
            ],
        )
        self.assertFalse(cap_err.has_anchoring)
        self.assertTrue(cap_err.has_failure)

        # 8. Foreground render_card and agent_message(send) accepted count as anchoring
        card_ok = summarize_tool_batch(
            round_index=14,
            calls=[{"type": "render_card", "title": "summary"}, {"type": "agent_message", "action": "send"}],
            results=[
                ToolExecutionResult(
                    tool_type="render_card",
                    stream_events=[{"type": "generated_file_ready", "generated_file": {"handle": "gen_1"}}],
                    state_updates={"generated_handles": ["gen_1"]},
                    followup_context='{"ok": true, "status": "queued", "handles": ["gen_1"]}',
                )
                ,
                ToolExecutionResult(
                    tool_type="agent_message",
                    stream_events=[{"type": "agent_message_accepted", "status": "accepted", "message_id": "m1"}],
                    followup_context='{"ok": true, "status": "accepted", "message_id": "m1"}',
                ),
            ],
        )
        self.assertTrue(card_ok.has_anchoring)
        self.assertFalse(card_ok.has_queued_only)

        # 6. Mixed batch: one failed anchoring + one succeeded anchoring resets streaks while counting error
        mixed = summarize_tool_batch(
            round_index=12,
            calls=[{"type": "apply_patch", "patch": "..."}, {"type": "write_file", "path": "b.py"}],
            results=[
                ToolExecutionResult(
                    tool_type="apply_patch",
                    stream_events=[{"type": "project_workspace_result", "status": "rejected"}],
                    followup_context='{"ok": false, "status": "rejected", "reason": "hunk_mismatch"}',
                ),
                ToolExecutionResult(
                    tool_type="write_file",
                    stream_events=[{"type": "project_workspace_result", "status": "succeeded"}],
                    state_updates={"project_workspace": {"status": "succeeded"}},
                    followup_context="ok",
                ),
            ],
        )
        self.assertTrue(mixed.has_anchoring)
        self.assertTrue(mixed.has_failure)
        record_batch_into_round_state(rstate, mixed)
        self.assertEqual(rstate["read_streak"], 0)
        self.assertEqual(rstate["rounds_since_anchor"], 0)
        self.assertEqual(rstate["error_streak"], 1)

    def test_active_goal_grace_allows_long_read_streak_reminder_without_overwriting_custom_config(self):
        cfg = normalize_rhythm_config(default_config_payload())
        ctx_base = RhythmEvaluationContext(
            trigger_origin="parent_chat",
            session_id="master",
            is_subagent=False,
            tool_rounds=11,
            read_streak=11,
            rounds_since_anchor=11,
            error_streak=0,
            last_error_summary="",
            has_active_goal=True,
            has_running_subagent=False,
            current_tokens=40000,
            trigger_tokens=200000,
            pressure_pct=20.0,
            pressure_source="reported",
            working_generation_token="g1",
        )
        round_state: dict = {}
        fired_11, events_11 = evaluate_rules(cfg, ctx_base, round_state, now_ts=200)
        self.assertEqual([r.id for r, _ in fired_11 if r.id == "unanchored_read_streak"], [])
        self.assertTrue(any(ev.rule_id == "unanchored_read_streak" and ev.reason == "active_goal_present" for ev in events_11))

        ctx_12 = replace(ctx_base, tool_rounds=12, read_streak=12, rounds_since_anchor=12)
        fired_12, events_12 = evaluate_rules(cfg, ctx_12, round_state, now_ts=201)
        read_fired = [msg for rule, msg in fired_12 if rule.id == "unanchored_read_streak"]
        self.assertEqual(len(read_fired), 1)
        self.assertIn("阶段进展", read_fired[0])
        self.assertIn("同 revision", read_fired[0])
        read_event = next(ev for ev in events_12 if ev.rule_id == "unanchored_read_streak")
        self.assertEqual(read_event.outcome, "triggered")
        self.assertTrue(read_event.detail.get("activeGoalGraceExceeded"))

    def test_service_recent_events_order_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = ExecutionRhythmService(Path(tmp) / "execution_rhythm.json")
            snap = svc.snapshot(runtime_info={"toolRoundHardLimit": 0, "workingTokenTrigger": 200000})
            self.assertTrue(snap["ok"])
            self.assertEqual(snap["recentEvents"], [])
            self.assertEqual(snap["runtimeInfo"]["toolRoundHardLimit"], 0)


class ExecutionRhythmIntegrationTests(unittest.TestCase):
    def test_goal_suppression_reads_real_service_dto(self):
        from companion_v01.goals import GoalService
        from companion_v01.store import MemoryStore
        from companion_v01.agent.execution_rhythm.evaluator import _query_has_active_goal
        with tempfile.TemporaryDirectory() as tmp:
            service = GoalService(store=MemoryStore(Path(tmp)))
            coords = {"profile_user_id": "desktop", "session_id": "master", "character_pack_id": "cecilia"}
            turn = SimpleNamespace(identity=TurnIdentity(**coords, domain_profile_id="",
                actor_stable_id="desktop:master", actor_display_name="master", trace_id="test"))
            engine = SimpleNamespace(goal_service=service)
            self.assertFalse(_query_has_active_goal(engine, turn))
            goal = service.create(objective="test", **coords)["goal"]
            self.assertTrue(_query_has_active_goal(engine, turn))
            goal = service.update(goal["goal_id"], goal["revision"], {"status": "blocked"}, **coords)["goal"]
            self.assertTrue(_query_has_active_goal(engine, turn))
            service.update(goal["goal_id"], goal["revision"], {"status": "complete"}, **coords)
            self.assertFalse(_query_has_active_goal(engine, turn))

    def test_real_identity_coordinates_for_parent_and_working_session(self):
        from unittest.mock import Mock
        from companion_v01.agent.execution_rhythm.evaluator import build_evaluation_context

        for working in (False, True):
            with self.subTest(working=working):
                coords = {"profile_user_id": "sub1" if working else "desktop",
                          "session_id": "sub1" if working else "master",
                          "character_pack_id": "" if working else "cecilia"}
                identity = TurnIdentity(**coords, domain_profile_id="", actor_stable_id="desktop:master",
                                        actor_display_name="master", trace_id="test")
                parent = {"profile_user_id": "desktop", "session_id": "master", "character_pack_id": "cecilia"}
                goal = Mock(return_value={"status": "blocked"})
                agents = Mock(return_value=True)
                pressure = Mock(return_value={"available": True, "tool_card_input_token_trigger": 200000,
                                              "reported_input_tokens": 180000})
                engine = SimpleNamespace(goal_service=SimpleNamespace(get_current=goal),
                    host_subagent_jobs=SimpleNamespace(store=SimpleNamespace(has_running_subagent=agents)),
                    memcore_manager=SimpleNamespace(chat_input_pressure_snapshot=pressure))
                turn = SimpleNamespace(identity=identity,
                    agent_session=SimpleNamespace(agent_id="sub1", parent_coordinates=parent) if working else None,
                    prompt=SimpleNamespace(execution_target=SimpleNamespace(protocol="openai")),
                    request=SimpleNamespace(plugin_external_event=None, client_context=None))
                state = ToolRoundState(final_output={}, recent_raw_for_turn=[],
                    budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2))
                ctx = build_evaluation_context(engine, turn, state)
                goal.assert_called_once_with(**coords)
                pressure.assert_called_once_with(provider_profile="openai", **coords)
                self.assertEqual(agents.call_args.kwargs["owner"].profile_user_id, "desktop")
                self.assertEqual(agents.call_args.kwargs["owner"].session_id, "master")
                self.assertEqual(agents.call_args.kwargs["character_pack_id"], "cecilia")
                self.assertEqual(agents.call_args.kwargs["channel"], "desktop")
                self.assertEqual(agents.call_args.kwargs["exclude_agent_id"], "sub1" if working else "")
                self.assertTrue(ctx.has_active_goal)
                self.assertTrue(ctx.has_running_subagent)
                self.assertEqual(ctx.pressure_pct, 90.0)

                goal.side_effect = OSError("private detail")
                agents.side_effect = OSError("private detail")
                pressure.side_effect = OSError("private detail")
                with self.assertLogs("akane.execution_rhythm", level="WARNING") as logs:
                    unavailable = build_evaluation_context(engine, turn, state)
                self.assertFalse(unavailable.has_active_goal)
                self.assertFalse(unavailable.has_running_subagent)
                self.assertEqual(unavailable.pressure_source, "unavailable")
                self.assertEqual(len(logs.output), 3)
                self.assertNotIn("private detail", " ".join(logs.output))

    def test_chat_input_pressure_snapshot_reads_actual_tokens_and_projection_generations(self):
        class StubMemcore(MemcoreCompactionMixin):
            def __init__(self):
                self._reason = ""
                self._sys = SimpleNamespace(
                    read_chat_input_pressure=Mock(return_value={
                        "tool_card_input_token_trigger": 200000,
                        "reported_input_tokens": 175000,
                        "compaction_generation": 1,
                        "projection_generation": 42,
                    }),
                )

            def _get_system_or_none(self, **_kwargs):
                return self._sys

            def _status(self, operation, ok, status, **extra):
                return {"operation": operation, "ok": ok, "status": status, **extra}

        stub = StubMemcore()
        snap = stub.chat_input_pressure_snapshot(
            profile_user_id="desktop",
            session_id="master",
            character_pack_id="cecilia",
            provider_profile="openai",
        )
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["available"])
        stub._sys.read_chat_input_pressure.assert_called_once_with(provider_profile="openai_chat")
        self.assertEqual(snap["tool_card_input_token_trigger"], 200000)
        self.assertEqual(snap["reported_input_tokens"], 175000)
        self.assertEqual((snap["compaction_generation"], snap["projection_generation"]), (1, 42))

    def test_apply_execution_rhythm_append_event_and_ephemeral_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = ExecutionRhythmService(Path(tmp) / "execution_rhythm.json")
            cfg, rev = svc.load_config()
            payload = cfg.to_dict()
            payload["rules"][1]["streakThreshold"] = 2
            payload["rules"][1]["injectionMode"] = "append_event"
            payload["rules"][3]["streakThreshold"] = 2
            payload["rules"][3]["injectionMode"] = "ephemeral_once"
            svc.save_config(payload, expected_revision=rev)

            recorded_calls = []
            batch_calls = []

            def append_standalone_event(event, **kwargs):
                recorded_calls.append((event, kwargs))
                return {"ok": True, "source_id": kwargs["source_id"]}

            def append_tool_history_batch(**kwargs):
                batch_calls.append(kwargs)
                kwargs["tool_history_turns"].append({"role": "user", "content": "event_proj"})
                return {"ok": True, "status": "projected"}

            engine = SimpleNamespace(
                execution_rhythm_service=svc,
                goal_service=SimpleNamespace(get_current=lambda **_kw: None),
                host_subagent_jobs=None,
                memcore_manager=SimpleNamespace(
                    enabled=True,
                    append_standalone_event=append_standalone_event,
                    working_pressure_snapshot=lambda **_kw: {"available": False},
                ),
                _append_tool_history_batch=append_tool_history_batch,
            )
            turn = SimpleNamespace(
                agent_session=None,
                identity=TurnIdentity(
                    profile_user_id="desktop",
                    session_id="master",
                    character_pack_id="cecilia",
                    domain_profile_id="",
                    actor_stable_id="desktop:master", actor_display_name="master", trace_id="test",
                ),
                memory=SimpleNamespace(turn_id="turn_1", source_id="user_1"),
                prompt=SimpleNamespace(
                    execution_target=SimpleNamespace(protocol="openai"),
                    chat_model_override="",
                    exclude_source_ids=[],
                ),
                request=SimpleNamespace(now_ts=1700000000, plugin_external_event=None),
            )
            state = ToolRoundState(
                final_output={"speech": ""},
                recent_raw_for_turn=[],
                budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2, round_index=2),
                execution_rhythm_state={
                    "read_streak": 2,
                    "rounds_since_anchor": 2,
                    "error_streak": 2,
                    "last_error_summary": "apply_patch: hunk_not_applicable",
                    "pending_result_chars": 800,
                },
            )

            history_appended, ephemeral = apply_execution_rhythm(engine, turn, state)
            self.assertTrue(history_appended)
            self.assertEqual(len(recorded_calls), 1)
            self.assertEqual(recorded_calls[0][0]["event_type"], "execution_rhythm_reminder")
            self.assertEqual(recorded_calls[0][0]["fields"]["rule_id"], "unanchored_read_streak")
            self.assertEqual(len(batch_calls), 1)
            self.assertTrue(batch_calls[0]["append_only"])
            self.assertEqual(len(state.tool_history_turns), 1)
            self.assertEqual(len(turn.prompt.exclude_source_ids), 1)
            self.assertEqual(state.execution_rhythm_state["pending_result_chars"], 0)

            self.assertEqual(len(ephemeral), 1)
            self.assertIn("apply_patch: hunk_not_applicable", ephemeral[0])

            recent = svc.recent_events()
            self.assertEqual(len(recent), 2)
            channels = {item["ruleId"]: item["deliveryChannel"] for item in recent}
            self.assertEqual(channels["unanchored_read_streak"], "append_event")
            self.assertEqual(channels["repeated_tool_friction"], "ephemeral_once")

            turn.identity = replace(turn.identity, profile_user_id="sub1", session_id="sub1", character_pack_id="")
            turn.agent_session = SimpleNamespace(agent_id="sub1", parent_coordinates={
                "profile_user_id": "desktop", "session_id": "master", "character_pack_id": "cecilia"})
            state.execution_rhythm_state = {"read_streak": 2, "rounds_since_anchor": 2}
            appended, _ = apply_execution_rhythm(engine, turn, state)
            self.assertTrue(appended)
            self.assertEqual(recorded_calls[-1][1]["profile_user_id"], "sub1")
            self.assertEqual(recorded_calls[-1][1]["session_id"], "sub1")
            self.assertEqual(recorded_calls[-1][1]["character_pack_id"], "")
            self.assertEqual(batch_calls[-1]["session_id"], "sub1")

            # Failed auxiliary persistence must not abort the business turn.
            state.execution_rhythm_state = {"read_streak": 2, "rounds_since_anchor": 2}
            def fail_append(*args, **kwargs):
                raise OSError("private storage detail")
            engine.memcore_manager.append_standalone_event = fail_append
            with self.assertLogs("akane.execution_rhythm", level="WARNING") as logs:
                appended, fallback = apply_execution_rhythm(engine, turn, state)
            self.assertFalse(appended)
            self.assertEqual(len(fallback), 1)
            self.assertEqual(svc.recent_events()[0]["reason"], "append_event_fallback")
            self.assertIn("error_type=OSError", " ".join(logs.output))
            self.assertNotIn("private storage detail", " ".join(logs.output))

    def test_execute_tool_round_flows_telemetry_into_rhythm_and_continuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = ExecutionRhythmService(Path(tmp) / "execution_rhythm.json")
            cfg, rev = svc.load_config()
            payload = cfg.to_dict()
            payload["rules"][1]["streakThreshold"] = 2
            payload["rules"][1]["injectionMode"] = "ephemeral_once"
            svc.save_config(payload, expected_revision=rev)

            continuation_captured = []

            def fake_batch(**kwargs):
                ctx = kwargs["request_context"]
                from companion_v01.agent.execution_rhythm.telemetry import summarize_tool_batch

                res = ToolExecutionResult(tool_type="project_inspect", followup_context="file body")
                ctx["_execution_rhythm_telemetry"] = summarize_tool_batch(
                    round_index=ctx["_tool_round_index"],
                    calls=kwargs["tool_calls"],
                    results=[res],
                )
                return [res], []

            def fake_continuation(engine, turn, state, **kwargs):
                continuation_captured.append(kwargs)
                if False:
                    yield {}
                return {"emotion": "calm", "speech": "done", "speech_segments": ["done"], "tool_call": None}

            engine = SimpleNamespace(
                execution_rhythm_service=svc,
                goal_service=SimpleNamespace(get_current=lambda **_kw: None),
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
                    actor_stable_id="desktop:master", actor_display_name="master", trace_id="test",
                ),
                memory=SimpleNamespace(turn_id="turn_2", source_id="user_2"),
                prompt=SimpleNamespace(
                    execution_target=SimpleNamespace(protocol="openai"),
                    chat_model_override="",
                    exclude_source_ids=[],
                    request_projection_state={},
                ),
                request=SimpleNamespace(
                    now_ts=1700000000,
                    date_label="2026-11-13",
                    time_of_day="morning",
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
                budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2, round_index=1),
                execution_rhythm_state={"read_streak": 1, "rounds_since_anchor": 1},
            )
            with patch("companion_v01.agent.loop.tool_round.generate_continuation_round", side_effect=fake_continuation):
                list(
                    execute_tool_round(
                        engine,
                        turn,
                        state,
                        tool_calls=[{"type": "project_inspect", "action": "read", "id": "c1"}],
                        provider_continuation=None,
                        native_reasoning_content="",
                    )
                )
            self.assertEqual(state.budget.round_index, 2)
            self.assertEqual(state.execution_rhythm_state["read_streak"], 2)
            self.assertEqual(len(continuation_captured), 1)
            self.assertIn("已连续 2 轮只读排查", continuation_captured[0]["round_control_feedback"])

    def test_execution_rhythm_routes_auth_save_conflict_restore_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = ExecutionRhythmService(Path(tmp) / "execution_rhythm.json")
            svc.record_events(
                evaluate_rules(
                    svc.load_config()[0],
                    RhythmEvaluationContext(
                        trigger_origin="parent_chat",
                        session_id="master",
                        is_subagent=False,
                        tool_rounds=6,
                        read_streak=6,
                        rounds_since_anchor=6,
                        error_streak=0,
                        last_error_summary="",
                        has_active_goal=False,
                        has_running_subagent=False,
                        current_tokens=1000,
                        trigger_tokens=200000,
                        pressure_pct=0.5,
                        pressure_source="reported",
                        working_generation_token="",
                    ),
                    {},
                    now_ts=1700000001,
                )[1]
            )
            runtime = SimpleNamespace(
                bot_id="local-qq-test",
                config_module=SimpleNamespace(TOOL_ROUND_HARD_LIMIT=0, MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER=200000,
                                              MEMCORE_HISTORY_COMPACTION_RATIO=0.8),
                admin_write_auth=AdminWriteAuth(token="fixture-owner", require_token=True, allow_loopback_without_token=False),
                engine=SimpleNamespace(execution_rhythm_service=svc),
            )
            app = FastAPI()
            app.include_router(build_execution_rhythm_router(runtime=runtime), prefix="/api/bots/local-qq-test")
            client = TestClient(app)
            self.addCleanup(client.close)
            url = "/api/bots/local-qq-test/control-center/execution-rhythm"
            headers = {"Authorization": "Bearer fixture-owner"}

            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.post(url, json={"action": "save", "config": {"enabled": False}}).status_code, 401)

            res_get = client.get(url, headers=headers)
            self.assertEqual(res_get.status_code, 200)
            snap1 = res_get.json()
            self.assertTrue(snap1["ok"])
            self.assertEqual(len(snap1["recentEvents"]), 1)
            self.assertEqual(snap1["runtimeInfo"]["toolRoundHardLimit"], 0)
            self.assertEqual(snap1["runtimeInfo"]["toolCardInputTokenTrigger"], 200000)
            self.assertEqual(snap1["runtimeInfo"]["historyInputTokenTrigger"], 160000)

            cfg_payload = snap1["config"]
            cfg_payload["rules"][0]["thresholdPct"] = 92
            res_save = client.post(
                url,
                headers=headers,
                json={"action": "save", "revision": snap1["revision"], "config": cfg_payload},
            )
            self.assertEqual(res_save.status_code, 200)
            snap2 = res_save.json()
            self.assertEqual(snap2["status"], "applied")
            self.assertEqual(snap2["config"]["rules"][0]["thresholdPct"], 92)

            # Stale revision -> 409 conflict
            res_conflict = client.post(
                url,
                headers=headers,
                json={"action": "save", "revision": snap1["revision"], "config": cfg_payload},
            )
            self.assertEqual(res_conflict.status_code, 409)
            self.assertEqual(res_conflict.json()["reason"], "execution_rhythm_revision_conflict")

            # Restore one rule
            res_restore = client.post(
                url,
                headers=headers,
                json={"action": "restore_defaults", "ruleId": "context_pressure", "revision": snap2["revision"]},
            )
            self.assertEqual(res_restore.status_code, 200)
            self.assertEqual(res_restore.json()["config"]["rules"][0]["thresholdPct"], 80)

            # Clear events
            res_clear = client.post(url, headers=headers, json={"action": "clear_events"})
            self.assertEqual(res_clear.status_code, 200)
            self.assertEqual(res_clear.json()["recentEvents"], [])


if __name__ == "__main__":
    unittest.main()
