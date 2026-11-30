"""Checkpoint reminder delivery is independent of model and turn origin."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from companion_v01.agent.contracts import TurnIdentity
from companion_v01.agent.execution_rhythm.evaluator import apply_execution_rhythm
from companion_v01.agent.execution_rhythm.service import ExecutionRhythmService
from companion_v01.agent.loop.state import ToolRoundBudget, ToolRoundState


class CheckpointModesTests(unittest.TestCase):
    def test_checkpoint_is_delivered_for_all_origins_and_both_injection_modes(self):
        for origin in ("parent_chat", "human_working_session", "delegated_by_agent"):
            for injection in ("append_event", "ephemeral_once"):
                with self.subTest(origin=origin, injection=injection), TemporaryDirectory() as tmp:
                    service = ExecutionRhythmService(Path(tmp) / "rhythm.json")
                    config, rev = service.load_config()
                    payload = config.to_dict()
                    for rule in payload["rules"]:
                        rule["enabled"] = rule["id"] == "context_pressure"
                        if rule["enabled"]:
                            rule["injectionMode"] = injection
                    service.save_config(payload, expected_revision=rev)
                    working = origin != "parent_chat"
                    coords = {"profile_user_id": "child" if working else "owner",
                        "session_id": "child" if working else "chat", "character_pack_id": ""}
                    pressure = Mock(return_value={"available": True, "tool_card_input_token_trigger": 200000,
                        "reported_input_tokens": 161000, "compaction_generation": 0, "projection_generation": 0})
                    append = Mock(return_value={"ok": True})
                    project = Mock(return_value={"ok": True})
                    engine = SimpleNamespace(execution_rhythm_service=service,
                        memcore_manager=SimpleNamespace(enabled=True, chat_input_pressure_snapshot=pressure,
                            append_standalone_event=append), _append_tool_history_batch=project)
                    event = {"source": "subagent.input", "data": {"agent_sender": "subagent"}} if origin == "delegated_by_agent" else None
                    turn = SimpleNamespace(identity=TurnIdentity(**coords, domain_profile_id="",
                        actor_stable_id="desktop:master", actor_display_name="master", trace_id="test"),
                        agent_session=SimpleNamespace(agent_id="child", parent_coordinates={}) if working else None,
                        request=SimpleNamespace(plugin_external_event=event, now_ts=1),
                        memory=SimpleNamespace(turn_id="turn", source_id="input"),
                        prompt=SimpleNamespace(execution_target=SimpleNamespace(protocol="openai_chat", model="gemini-4-hydrogen-xhigh"),
                            exclude_source_ids=[], chat_model_override=""))
                    state = ToolRoundState(final_output={}, recent_raw_for_turn=[],
                        budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2, round_index=8))
                    appended, ephemeral = apply_execution_rhythm(engine, turn, state)
                    pressure.assert_called_once_with(provider_profile="openai_chat", **coords)
                    if injection == "append_event":
                        self.assertTrue(appended)
                        self.assertEqual(ephemeral, [])
                        self.assertEqual(append.call_args.kwargs["session_id"], coords["session_id"])
                        message = append.call_args.args[0]["fields"]["message"]
                        self.assertTrue(project.call_args.kwargs["append_only"])
                    else:
                        self.assertFalse(appended)
                        append.assert_not_called()
                        message = ephemeral[0]
                    self.assertIn("Agent 委派的子代理同样适用", message)
                    self.assertIn("下一步先用已授权的文件工具", message)
                    self.assertIn("向协调者发送阶段汇报不能代替", message)
                    self.assertIn("只读任务不因此获得写文件权限", message)
                    events = service.recent_events()
                    self.assertEqual(events[0]["triggerOrigin"], origin)
                    self.assertEqual(events[0]["deliveryChannel"], injection)
                    # No duplicate reminders at the same high-water edge.
                    self.assertEqual(apply_execution_rhythm(engine, turn, state), (False, []))
