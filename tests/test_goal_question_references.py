"""Normal goal/question workflows use durable aliases without changing domain IDs."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from companion_v01.goals import GoalService
from companion_v01.goals.desktop import _DesktopGoalHandler
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.questions import QuestionService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.handlers.questions import ManageQuestionToolHandler


class GoalQuestionReferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.memory = MemoryStore(self.root / "memory")
        self.references = HostJobStore(self.root / "jobs.db")
        self.goals = GoalService(store=self.memory)
        self.questions = QuestionService(store=self.memory)
        self.context = ToolExecutionContext("owner", "private", 123, {},
            character_pack_id="cecilia", client_mode="desktop_pet")
        self.goal_handler = ManageGoalToolHandler(service=self.goals, reference_store=self.references)
        self.question_handler = ManageQuestionToolHandler(service=self.questions, reference_store=self.references,
            question_receiver_available=lambda context: True, agent_delegation_active=lambda context: False)

    def call(self, handler, *, context=None, **arguments):
        result = handler.execute(call={"type": handler.tool_type, **arguments}, context=context or self.context)
        if result.stream_events:
            return result, None
        return result, json.loads(result.followup_context)

    def goal(self, **arguments):
        result, payload = self.call(self.goal_handler, **arguments)
        self.assertFalse(result.stream_events, result.followup_context)
        return payload

    def question(self, **arguments):
        result, payload = self.call(self.question_handler, **arguments)
        self.assertFalse(result.stream_events, result.followup_context)
        return payload

    def test_goal_lifecycle_reopen_conflict_correction_and_old_id(self):
        created = self.goal(action="create", objective="检查短引用流程")
        self.assertEqual(created["goal"], {"goal_id": "goal1", "revision": 1, "status": "active"})
        raw = self.goals.get_current(**self.context.memory_coordinates)
        self.assertTrue(raw["goal_id"].startswith("goal_"))
        self.assertNotIn(raw["goal_id"], json.dumps(created))
        conflict, _ = self.call(self.goal_handler, action="create", objective="不能覆盖")
        self.assertIn('"goal_id": "goal1"', conflict.followup_context)
        self.assertIn("current_goal_exists", conflict.followup_context)
        self.assertNotIn("检查短引用流程", conflict.followup_context)
        current_receipt = self.goal_handler._model_result({"ok": False, "status": "conflict",
            "reason": "current_goal_exists", "current_goal": raw},
            coordinates=self.context.memory_coordinates, action="create")
        self.assertIn('"current_goal": {"goal_id": "goal1", "revision": 1, "status": "active"}',
                      current_receipt.followup_context)
        self.assertNotIn(raw["goal_id"], current_receipt.followup_context)
        updated = self.goal(action="update", goal_id="goal1", expected_revision=1,
            changes={"progress": "第一步", "checklist": [{"text": "测试", "done": True}]})
        self.assertEqual(updated["goal"]["revision"], 2)
        self.assertNotIn("progress", updated["goal"])
        conflict, _ = self.call(self.goal_handler, action="pause", goal_id="goal1", expected_revision=1)
        self.assertIn("goal_revision_conflict", conflict.followup_context)
        self.assertIn('"revision": 2', conflict.followup_context)
        self.assertIn("guidance", conflict.followup_context)
        current = self.goal(action="get", goal_id="goal1")["goal"]
        self.assertEqual(current["objective"], raw["objective"])
        self.assertEqual(current["progress"], "第一步")
        self.assertNotIn("session_id", current)
        self.assertEqual(self.goal(action="get", goal_id=raw["goal_id"])["goal"], current)
        self.assertEqual(self.goal(action="list")["goals"][0]["goal_id"], "goal1")
        self.goal_handler.reference_store = HostJobStore(self.root / "jobs.db")
        paused = self.goal(action="pause", goal_id="goal1", expected_revision=2)
        self.assertEqual(paused["goal"]["status"], "paused")
        self.goal(action="resume", goal_id="goal1", expected_revision=3)
        done = self.goal(action="complete", goal_id="goal1", expected_revision=4)
        self.assertEqual(done["goal"]["status"], "complete")
        self.assertEqual(self.goal()["goal"]["goal_id"], "goal1")
        self.assertEqual(self.goals.get_current(**self.context.memory_coordinates)["goal_id"], raw["goal_id"])

    def test_question_association_update_and_actual_answer_readback(self):
        self.goal(action="create", objective="关联目标")
        published = self.question(action="publish", prompt="下一步选哪个？", kind="single",
            options=[{"option_id": "keep", "label": "保持"}, {"option_id": "change", "label": "改变"}],
            goal_id="goal1")
        self.assertEqual(published["question"], {"question_id": "question1", "revision": 1, "status": "pending"})
        self.assertTrue(published["receiver_available"])
        self.assertFalse(published["displayed"])
        raw = self.questions.list_questions(**self.context.memory_coordinates)[0]
        raw_goal = self.goals.get_current(**self.context.memory_coordinates)["goal_id"]
        self.assertEqual(raw["goal_id"], raw_goal)
        self.assertEqual(self.question(action="get", question_id="question1")["question"]["goal_id"], "goal1")
        updated = self.question(action="update", question_id="question1", expected_revision=1,
            changes={"prompt": "继续选择", "goal_id": "goal1"})
        self.assertEqual(updated["question"]["revision"], 2)
        conflict, _ = self.call(self.question_handler, action="close", question_id="question1", expected_revision=1)
        self.assertIn("question_revision_conflict", conflict.followup_context)
        self.assertIn('"question_id": "question1"', conflict.followup_context)
        self.assertNotIn(raw["question_id"], conflict.followup_context)
        self.assertEqual(self.question(action="list")["questions"][0]["goal_id"], "goal1")
        self.question_handler.reference_store = HostJobStore(self.root / "jobs.db")
        receipt = self.questions.answer(raw["question_id"], 2, ["keep"], "", "answer-original", "desktop:master",
            timestamp=124, **self.context.memory_coordinates)
        self.assertTrue(receipt["ok"])
        read = self.question(action="get", question_id="question1")["question"]
        self.assertEqual(read["status"], "answered")
        self.assertNotIn("question_id", read["answer"])
        full = self.question(action="get", question_id="question1", detail="full")["question"]
        self.assertEqual(full["answer"]["question_id"], "question1")
        self.assertEqual(full["answer"]["accepted_at"], 124)
        self.assertEqual(read["answer"]["selected"], ["keep"])
        self.assertEqual(read["answer"]["actor_id"], "desktop:master")
        self.assertEqual(read["answer"]["delivery_status"], "pending")
        self.assertNotIn("answer_id", read["answer"])
        self.assertEqual(receipt["answer"]["answer_id"], "answer-original")
        self.assertEqual(receipt["question"]["question_id"], raw["question_id"])
        self.assertEqual(self.question(action="get", question_id=raw["question_id"])["question"], read)

    def test_unknown_reference_has_recovery_and_no_write(self):
        for handler, arguments, reason in (
            (self.goal_handler, {"action": "get", "goal_id": "goal99"}, "goal_reference_unknown"),
            (self.question_handler, {"action": "get", "question_id": "question99"}, "question_reference_unknown"),
            (self.question_handler, {"action": "publish", "prompt": "问题", "kind": "text", "goal_id": "goal99"},
             "goal_reference_unknown"),
        ):
            with self.subTest(reason=reason):
                result, _ = self.call(handler, **arguments)
                self.assertIn(reason, result.followup_context)
                self.assertIn("guidance", result.followup_context)
        self.assertIsNone(self.goals.get_current(**self.context.memory_coordinates))
        self.assertEqual(self.questions.list_questions(**self.context.memory_coordinates), [])

    def test_object_alias_scope_follows_memory_not_task_or_actor(self):
        self.goal(action="create", objective="当前会话目标")
        context = replace(self.context, request_context={"actor_stable_id": "desktop:master"})
        result, read = self.call(self.goal_handler, context=context, action="get", goal_id="goal1")
        self.assertFalse(result.stream_events)
        self.assertEqual(read["goal"]["goal_id"], "goal1")
        result, _ = self.call(self.goal_handler, context=replace(context, session_id="another"),
            action="get", goal_id="goal1")
        self.assertIn("goal_reference_unknown", result.followup_context)

    def test_execution_receipt_uses_domain_goal_then_projects_known_id(self):
        service = self.goals
        class Continuation:
            def arm(inner, *, context, goal):
                self.assertEqual(goal, service.get_current(**context.memory_coordinates))
                self.assertTrue(goal["goal_id"].startswith("goal_"))
                return {"available": True, "armed": True, "status": "armed", "goal_id": goal["goal_id"]}
            def execution_state(inner, **coordinates):
                return {"available": True, "armed": False, "status": "disarmed"}
        self.goal_handler.continuation = Continuation()
        created = self.goal(action="create", objective="真实执行状态")
        self.assertEqual(created["execution"]["goal_id"], "goal1")
        self.assertTrue(created["execution"]["armed"])
        self.assertTrue(created["execution"]["available"])
        self.assertNotIn("auto_continue_available", created)
        program_context = replace(self.context, result_consumer="program")
        _, program = self.call(self.goal_handler, context=program_context, action="get")
        self.assertTrue(program["auto_continue_available"])
        read = self.goal()
        self.assertFalse(read["execution"]["armed"])
        self.assertEqual(read["goal"]["status"], "active")

    def test_desktop_handler_and_scope_only_static_projection_keep_full_dto(self):
        desktop = _DesktopGoalHandler(service=self.goals)
        context = replace(self.context, result_consumer="desktop_goal")
        result = desktop.execute(call={"type": "manage_goal", "action": "create", "objective": "桌面原始 DTO"},
                                 context=context)
        raw = self.goals.get_current(**context.memory_coordinates)
        self.assertEqual(result["goal"]["goal_id"], raw["goal_id"])
        self.assertEqual(result["goal"]["objective"], "桌面原始 DTO")
        self.assertEqual(ManageGoalToolHandler._public_goal(raw), result["goal"])
        paused = desktop.execute(call={"type": "manage_goal", "action": "pause", "goal_id": raw["goal_id"],
            "expected_revision": 1}, context=context)
        self.assertEqual(paused["goal"]["revision"], 2)
        self.assertEqual(paused["goal"]["goal_id"], raw["goal_id"])
        self.assertEqual(paused["goal"]["objective"], "桌面原始 DTO")
        question = self.questions.publish(prompt="原始问题 DTO", kind="text", **context.memory_coordinates)["question"]
        public = ManageQuestionToolHandler._public_question(question)
        self.assertEqual(public["question_id"], question["question_id"])
        self.assertEqual(public["prompt"], question["prompt"])
        self.assertNotIn("profile_user_id", public)


if __name__ == "__main__":
    unittest.main()
