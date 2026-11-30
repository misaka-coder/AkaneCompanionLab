"""Action contracts: natural goal mutations and actionable admission errors."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from companion_v01.goals.service import GoalService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.handlers.questions import ManageQuestionToolHandler
from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler
from companion_v01.tools.handlers.subagent import ManageSubagentsToolHandler, SPAWN_SUBAGENT_SPEC
from companion_v01.tools.execution.preparation import validate_tool_invocation
from companion_v01.tools.protocol.invocation import ToolInvocation, NATIVE_OPENAI, NATIVE_ANTHROPIC
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs, build_openai_native_tool_from_spec


class ActionToolContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = GoalService(store=MemoryStore(Path(temp.name)))
        self.goal = ManageGoalToolHandler(service=self.service)
        self.question = ManageQuestionToolHandler(service=None)
        self.message = AgentMessageToolHandler(service=None)
        self.agents = ManageSubagentsToolHandler(runtime=None, engine=None)
        self.handlers = {handler.tool_type: handler for handler in (self.goal, self.question, self.message, self.agents)}
        self.engine = SimpleNamespace(tool_handlers=self.handlers)
        self.context = ToolExecutionContext("owner", "private", 100, {}, client_mode="desktop_pet")

    def call_goal(self, **args):
        # Preparation normalizes once; execute must accept that same result again.
        call = self.goal.normalize_call({"type": "manage_goal", **args})
        self.assertIsNotNone(call, args)
        result = self.goal.execute(call=call, context=self.context)
        # Explicit failures use the common tool_use_error wrapper around JSON.
        text = result.followup_context
        return json.JSONDecoder().raw_decode(text[text.index("{"):])[0]

    def test_create_initial_fields_and_finish_result_are_single_revisions(self):
        checklist = [{"text": "验收", "done": False}]
        created = self.call_goal(action="create", objective="一次创建", changes={
            "completion_criteria": "相关检查通过", "progress": "已定位", "next_step": "实现", "checklist": checklist})
        goal = created["goal"]
        self.assertEqual(goal["revision"], 1)
        current = self.service.get_current(**self.context.memory_coordinates)
        self.assertEqual(current["completion_criteria"], "相关检查通过")
        self.assertEqual(current["checklist"], checklist)
        done = self.call_goal(action="complete", goal_id=goal["goal_id"], expected_revision=1,
                              changes={"progress": "检查通过", "checklist": [{"text": "验收", "done": True}]})
        self.assertTrue(done["ok"])
        self.assertEqual(done["goal"]["revision"], 2)
        current = self.service.get_current(**self.context.memory_coordinates)
        self.assertEqual((current["status"], current["progress"], current["next_step"], current["blocker"]),
                         ("complete", "检查通过", "", ""))
        self.assertEqual(self.service.get_revision(current["goal_id"], 1, **self.context.memory_coordinates)["next_step"], "实现")

    def test_conflict_does_not_save_partial_final_result(self):
        goal = self.call_goal(action="create", objective="CAS")["goal"]
        self.call_goal(action="update", goal_id=goal["goal_id"], expected_revision=1,
                       changes={"progress": "新的进展", "next_step": "继续"})
        rejected = self.call_goal(action="complete", goal_id=goal["goal_id"], expected_revision=1,
                                  changes={"progress": "旧结果"})
        self.assertFalse(rejected["ok"])
        current = self.service.get_current(**self.context.memory_coordinates)
        self.assertEqual((current["revision"], current["status"], current["progress"]), (2, "active", "新的进展"))

    def test_status_actions_share_atomic_changes_and_terminal_defaults(self):
        for action, status in (("pause", "paused"), ("resume", "active"), ("cancel", "cancelled")):
            with self.subTest(action=action):
                goal = self.call_goal(action="create", objective=action)["goal"]
                result = self.call_goal(action=action, goal_id=goal["goal_id"], expected_revision=1,
                                        changes={"progress": "保存结果", "status": status})
                self.assertTrue(result["ok"])
                current = self.service.get_current(**self.context.memory_coordinates)
                self.assertEqual((current["revision"], current["status"], current["progress"]), (2, status, "保存结果"))
                if status not in {"complete", "cancelled"}:
                    self.call_goal(action="cancel", goal_id=goal["goal_id"], expected_revision=2)
        goal = self.call_goal(action="create", objective="update terminal", changes={"next_step": "旧待办"})["goal"]
        self.call_goal(action="update", goal_id=goal["goal_id"], expected_revision=1,
                       changes={"status": "complete", "blocker": "说明"})
        current = self.service.get_current(**self.context.memory_coordinates)
        self.assertEqual((current["next_step"], current["blocker"]), ("", "说明"))

    def test_omission_preserves_and_explicit_empty_clears(self):
        goal = self.call_goal(action="create", objective="fields", changes={"progress": "保留", "next_step": "清除"})["goal"]
        self.call_goal(action="update", goal_id=goal["goal_id"], expected_revision=1, changes={"next_step": ""})
        current = self.service.get_current(**self.context.memory_coordinates)
        self.assertEqual((current["progress"], current["next_step"]), ("保留", ""))

    def test_precise_rejections_for_both_native_sources(self):
        cases = [
            ("manage_goal", {"action": "create", "objective": "x", "changes": {"status": "complete"}}, "changes.status"),
            ("manage_goal", {"action": "complete", "goal_id": "g", "expected_revision": 1, "changes": {"status": "active"}}, "changes.status"),
            ("manage_goal", {"action": "update", "goal_id": "g", "expected_revision": 1}, "changes"),
            ("manage_goal", {"action": "get", "changes": {"progress": "secret-body"}}, "changes"),
            ("manage_goal", {"action": "update", "goal_id": "g", "expected_revision": True, "changes": {"progress": "x"}}, "expected_revision"),
            ("manage_question", {"action": "publish"}, "prompt"),
            ("manage_question", {"action": "close", "question_id": "q", "expected_revision": 1, "changes": {}}, "changes"),
            ("agent_message", {"action": "read", "message_id": "m", "body": "secret-body"}, "body"),
            ("agent_message", {"action": "send", "recipient": "subagent", "body": "x"}, "agent_id"),
            ("agent_message", {"action": "send", "body": "x"}, "recipient"),
            ("agent_message", {"action": "send", "body": "x", "reply_to": "  "}, "recipient"),
            ("agent_message", {"action": "send", "recipient": "parent_model", "body": "x\x00secret-body"}, "body"),
            ("agent_message", {"action": "send", "recipient": "parent_model", "body": "x", "artifact_handles": [" "]}, "artifact_handles"),
            ("manage_subagents", {"action": "delete"}, "agent_ids"),
            ("manage_subagents", {"action": "list", "agent_id": "other"}, "agent_id"),
            ("manage_subagents", {"action": "view", "agent_id": "a\x00"}, "agent_id"),
        ]
        for source in (NATIVE_OPENAI, NATIVE_ANTHROPIC):
            for name, args, field in cases:
                with self.subTest(source=source, name=name, args=args):
                    invocation = ToolInvocation(name=name, arguments=args, source=source, id="call-test")
                    result = validate_tool_invocation(self.engine, invocation)
                    self.assertFalse(result.ok)
                    self.assertIn(field, result.message)
                    self.assertIn('"executed":false', result.message)
                    self.assertNotIn("input_schema", result.message)
                    self.assertNotIn("secret-body", result.message)
                    self.assertNotIn('"errors":[]', result.message)
                    self.assertLess(len(result.message), 700)
                    self.assertEqual(invocation.id, "call-test")

    def test_normalization_is_idempotent_and_keeps_only_action_fields(self):
        cases = [
            (self.goal, {"action": "create", "objective": "x", "changes": {}}),
            (self.question, {"action": "publish", "prompt": "x", "kind": "text"}),
            (self.message, {"action": "send", "reply_to": "message_1", "body": "reply"}),
            (self.message, {"action": "send", "recipient": "parent_model", "body": "report"}),
            (self.message, {"action": "read", "message_id": "m"}),
            (self.agents, {"action": "list"}), (self.agents, {"action": "view", "agent_id": "a"}),
            (self.agents, {"action": "history", "agent_id": "a"}),
            (self.agents, {"action": "delete", "agent_ids": ["a", "a"]}),
        ]
        for handler, args in cases:
            with self.subTest(tool=handler.tool_type, args=args):
                first = handler.normalize_call({"type": handler.tool_type, **args})
                self.assertIsNotNone(first)
                self.assertEqual(handler.normalize_call(first), first)
                invocation = ToolInvocation(name=handler.tool_type, arguments=args, source=NATIVE_OPENAI, id="call-ok")
                self.assertTrue(validate_tool_invocation(self.engine, invocation).ok)

    def test_native_action_usage_is_the_actual_action_contract(self):
        specs = build_openai_native_tool_specs(self.handlers)
        self.assertEqual(len(specs), 4)
        for spec in specs:
            action = spec["function"]["parameters"]["properties"]["action"]
            for name in action["enum"]:
                self.assertIn(name + ":", action["description"])
        spawn = build_openai_native_tool_from_spec(SPAWN_SUBAGENT_SPEC)["function"]["parameters"]["properties"]
        self.assertEqual(spawn["agent_id"]["maxLength"], 200)
        self.assertIn("唯一名称", spawn["agent_id"]["description"])

    def test_owner_and_cancel_checks_still_precede_goal_mutation(self):
        for context in (replace(self.context, client_mode="qq_text", request_context={}),
                        replace(self.context, cancel_requested=lambda: True)):
            result = self.goal.execute(call={"type": "manage_goal", "action": "create", "objective": "no",
                                       "changes": {"progress": "no"}}, context=context)
            self.assertIn('"ok": false', result.followup_context)
        self.assertIsNone(self.service.get_current(**self.context.memory_coordinates))


if __name__ == "__main__":
    unittest.main()
