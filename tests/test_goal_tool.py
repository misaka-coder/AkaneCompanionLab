"""Actual goal handler, native schema and trusted Agent-coordinate integration."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.goals.service import GoalService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.definitions.goals import GOAL_TOOL_SPEC
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs


class GoalToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.service = GoalService(store=MemoryStore(Path(temporary.name)))
        self.handler = ManageGoalToolHandler(service=self.service, owner_qq_provider=lambda: "12345")
        self.context = ToolExecutionContext(profile_user_id="owner", session_id="private",
            character_pack_id="cecilia", now_ts=100, visual_payload={}, client_mode="desktop_pet")

    def call(self, *, context=None, **arguments):
        result = self.handler.execute(call={"type": "manage_goal", **arguments}, context=context or self.context)
        return result, json.loads(result.followup_context) if not result.stream_events else None

    def create(self, context=None):
        _, payload = self.call(context=context, action="create", objective="完成完整链路验收")
        self.assertTrue(payload["ok"], payload)
        return payload["goal"]

    def test_native_contract_has_one_authority_and_no_scope_arguments(self):
        self.assertIs(TOOL_SPEC_BY_TYPE["manage_goal"], GOAL_TOOL_SPEC)
        native = build_openai_native_tool_specs({"manage_goal": self.handler})
        self.assertEqual(len(native), 1)
        parameters = native[0]["function"]["parameters"]
        self.assertIn("changes", parameters["properties"])
        self.assertFalse({"profile_user_id", "session_id", "actor_stable_id", "character_pack_id"}
                         & parameters["properties"].keys())

    def test_full_lifecycle_preserves_history_and_closed_target(self):
        goal = self.create()
        self.assertEqual(goal["revision"], 1)
        self.assertNotIn("profile_user_id", goal)
        for action, status in (("pause", "paused"), ("resume", "active"), ("complete", "complete")):
            _, payload = self.call(action=action, goal_id=goal["goal_id"], expected_revision=goal["revision"])
            goal = payload["goal"]
            self.assertEqual(goal["status"], status)
        _, current = self.call()
        self.assertEqual({key: current["goal"][key] for key in goal}, goal)
        self.assertEqual(current["goal"]["objective"], "完成完整链路验收")
        failure, _ = self.call(action="resume", goal_id=goal["goal_id"], expected_revision=goal["revision"])
        self.assertIn("goal_is_terminal", failure.followup_context)
        second = self.create()
        self.assertNotEqual(second["goal_id"], goal["goal_id"])
        _, history = self.call(action="get", goal_id=goal["goal_id"])
        self.assertEqual(history["goal"]["status"], "complete")

    def test_checklist_does_not_complete_and_old_revision_fails(self):
        goal = self.create()
        _, payload = self.call(action="update", goal_id=goal["goal_id"], expected_revision=1,
            changes={"progress": "已验证", "checklist": [{"text": "测试", "done": True}]})
        self.assertEqual(payload["goal"]["status"], "active")
        result, _ = self.call(action="cancel", goal_id=goal["goal_id"], expected_revision=1)
        self.assertIn("goal_revision_conflict", result.followup_context)
        self.assertEqual(self.service.get_current(**self.context.memory_coordinates)["revision"], 2)

    def test_child_goal_belongs_to_agent_not_parent(self):
        parent = self.create()
        child_scope = AgentSessionScope("subagent_" + "a" * 32, "审计", "owner", "private", "cecilia")
        child = replace(self.context, agent_session=child_scope)
        child_goal = self.create(child)
        self.assertNotEqual(parent["goal_id"], child_goal["goal_id"])
        self.assertEqual(self.service.get_current(**child_scope.memory_coordinates)["goal_id"], child_goal["goal_id"])
        _, missing = self.call(context=child, action="get", goal_id=parent["goal_id"])
        self.assertIsNone(missing["goal"])

    def test_group_current_actor_not_old_reply_target_controls_mutation(self):
        group = replace(self.context, profile_user_id="qq_group_shared_1", session_id="qq_group_shared_1",
            client_mode="qq_text", request_context={"actor_stable_id": "qq:12345",
                "qq_delivery_context": {"user_id": 99999}})
        goal = self.create(group)
        other = replace(group, request_context={"actor_stable_id": "qq:99999",
            "qq_delivery_context": {"user_id": 12345}, "authorization_profile_user_id": "master"})
        result, _ = self.call(context=other, action="cancel", goal_id=goal["goal_id"], expected_revision=1)
        self.assertIn("goal_owner_required", result.followup_context)
        _, read = self.call(context=other)
        self.assertEqual(read["goal"]["status"], "active")
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))

    def test_qq_missing_actor_and_desktop_conflicting_marker_do_not_inherit_owner(self):
        for context in (
            replace(self.context, client_mode="qq_text", request_context={"qq_delivery_context": {"user_id": 12345}}),
            replace(self.context, request_context={"actor_stable_id": "qq:12345", "qq_delivery_context": {}}),
        ):
            result, _ = self.call(context=context, action="create", objective="不要创建")
            self.assertIn("goal_owner_required", result.followup_context)
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))

    def test_missing_scope_never_defaults_to_master(self):
        result, _ = self.call(context=replace(self.context, session_id=""), action="create", objective="无身份")
        self.assertIn("goal_scope_required", result.followup_context)
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))

    def test_cancelled_operation_does_not_mutate(self):
        result, _ = self.call(context=replace(self.context, cancel_requested=lambda: True),
                              action="create", objective="已取消")
        self.assertIn("goal_operation_cancelled", result.followup_context)
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))

    def test_rejects_scope_injection_and_bad_direct_calls(self):
        bad = [
            {"action": "create", "objective": "x", "profile_user_id": "master"},
            {"action": "pause", "goal_id": "goal_x", "expected_revision": True},
            {"action": "update", "goal_id": "goal_x", "expected_revision": 1, "changes": {}},
            {"action": "create", "objective": "x", "changes": {"status": "complete"}},
            {"action": "get", "objective": "ignored"},
        ]
        for call in bad:
            with self.subTest(call=call):
                self.assertIsNone(self.handler.normalize_call({"type": "manage_goal", **call}))
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))

    def test_absent_service_not_reported_as_no_goal(self):
        missing = ManageGoalToolHandler(service=None)
        result = missing.execute(call={"type": "manage_goal"}, context=self.context)
        self.assertIn("goal_service_unavailable", result.followup_context)
        self.assertTrue(result.stream_events)

    def test_list_pagination_and_no_false_autorun_claim(self):
        first = self.create()
        self.call(action="cancel", goal_id=first["goal_id"], expected_revision=1)
        self.create()
        _, one = self.call(action="list", limit=1)
        _, two = self.call(action="list", limit=1, offset=one["next_offset"])
        self.assertNotEqual(one["goals"][0]["goal_id"], two["goals"][0]["goal_id"])
        self.assertNotIn("auto_continue_available", one)
        self.assertFalse(one["execution"]["available"])


if __name__ == "__main__":
    unittest.main()
