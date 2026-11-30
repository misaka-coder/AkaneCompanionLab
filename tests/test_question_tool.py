"""Actual question tool contract, receiver honesty and host-owned authority."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.questions import QuestionService
from companion_v01.questions.service import MAX_CUSTOM_LENGTH, MAX_OPTIONS, MAX_OPTION_LABEL_LENGTH, MAX_QUESTION_TEXT_LENGTH
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.questions import QUESTION_TOOL_SPEC
from companion_v01.tools.handlers.questions import ManageQuestionToolHandler
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs


class QuestionToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.service = QuestionService(store=MemoryStore(Path(temporary.name)))
        self.context = ToolExecutionContext(profile_user_id="owner", session_id="private", now_ts=42,
            visual_payload={}, character_pack_id="cecilia", client_mode="desktop_pet")
        self.handler = ManageQuestionToolHandler(service=self.service, owner_qq_provider=lambda: "12345",
            question_receiver_available=lambda context: True, agent_delegation_active=lambda context: False)

    def call(self, *, context=None, handler=None, **call):
        result = (handler or self.handler).execute(call={"type": "manage_question", **call}, context=context or self.context)
        return result, json.loads(result.followup_context) if not result.stream_events else None

    def publish(self, context=None):
        result, payload = self.call(context=context, action="publish", prompt="人类问题", kind="text")
        self.assertFalse(result.stream_events, result.followup_context)
        return payload["question"]

    def test_native_schema_single_authority_and_no_identity_arguments(self):
        self.assertIs(self.handler.tool_spec(), QUESTION_TOOL_SPEC)
        native = build_openai_native_tool_specs({"manage_question": self.handler})
        self.assertEqual(native[0]["function"]["name"], "manage_question")
        self.assertNotIn("profile_user_id", QUESTION_TOOL_SPEC.input_schema["properties"])
        self.assertNotIn("actor_id", QUESTION_TOOL_SPEC.input_schema["properties"])
        self.assertEqual(QUESTION_TOOL_SPEC.execution_class, "sync")
        self.assertEqual(QUESTION_TOOL_SPEC.schema_version, 3)
        self.assertEqual(native[0]["function"]["parameters"]["properties"]["detail"]["enum"], ["standard", "full"])
        self.assertIn("get(detail='full')", QUESTION_TOOL_SPEC.description)

    def test_publish_immediate_receipt_pending_not_displayed_and_reads_sanitized(self):
        result, payload = self.call(action="publish", prompt="提问", kind="text")
        self.assertFalse(result.stream_events)
        self.assertEqual(payload["status"], "pending")
        self.assertTrue(payload["receiver_available"])
        self.assertFalse(payload["displayed"])
        question = payload["question"]
        self.assertEqual(question["revision"], 1)
        self.assertNotIn("profile_user_id", question)
        _, read = self.call(action="get", question_id=question["question_id"])
        self.assertEqual({key: read["question"][key] for key in question}, question)
        self.assertEqual(read["question"]["prompt"], "提问")
        _, listed = self.call(action="list", limit=1)
        self.assertEqual(listed["questions"][0]["question_id"], question["question_id"])
        self.assertEqual(listed["questions"][0]["prompt_preview"], "提问")
        self.assertNotIn("options", listed["questions"][0])
        self.assertEqual(listed["next_offset"], 1)

    def test_receiver_unavailable_never_publishes_or_claims_display(self):
        handler = ManageQuestionToolHandler(service=self.service)
        result, _ = self.call(handler=handler, action="publish", prompt="无接收", kind="text")
        self.assertIn("question_receiver_unavailable", result.followup_context)
        self.assertEqual(self.service.list_questions(**self.context.memory_coordinates), [])

    def test_active_delegation_blocked_but_independent_work_session_allowed(self):
        scope = AgentSessionScope("subagent_" + "a" * 32, "worker", "owner", "private", "cecilia", run_id="job_x")
        child = replace(self.context, agent_session=scope)
        blocked = ManageQuestionToolHandler(service=self.service, question_receiver_available=lambda context: True,
            agent_delegation_active=lambda context: bool(context.agent_session.run_id))
        result, _ = self.call(handler=blocked, context=child, action="publish", prompt="问题", kind="text")
        self.assertIn("question_coordinator_required", result.followup_context)
        self.assertIn("agent_message", result.followup_context)
        # An actual dialogue run can also have run_id. The trusted provider, not lineage, decides.
        self.publish(child)
        standalone = replace(child, agent_session=replace(scope, run_id=""))
        self.publish(standalone)
        self.assertEqual(len(self.service.list_questions(**scope.memory_coordinates)), 2)
        self.assertEqual(self.service.list_questions(**self.context.memory_coordinates), [])

    def test_default_delegation_provider_fails_closed_only_when_active_run_unknown(self):
        scope = AgentSessionScope("subagent_a", "worker", "owner", "private", "cecilia", run_id="job_x")
        handler = ManageQuestionToolHandler(service=self.service, question_receiver_available=lambda context: True)
        result, _ = self.call(handler=handler, context=replace(self.context, agent_session=scope),
            action="publish", prompt="问题", kind="text")
        self.assertIn("question_coordinator_required", result.followup_context)
        result, _ = self.call(handler=handler, context=replace(self.context, agent_session=replace(scope, run_id="")),
            action="publish", prompt="问题", kind="text")
        self.assertFalse(result.stream_events)

    def test_agent_get_list_do_not_reach_parent(self):
        question = self.publish()
        scope = AgentSessionScope("subagent_a", "worker", "owner", "private", "cecilia")
        child = replace(self.context, agent_session=scope)
        _, read = self.call(context=child, action="get", question_id=question["question_id"])
        self.assertIsNone(read["question"])
        _, listed = self.call(context=child, action="list")
        self.assertEqual(listed["questions"], [])

    def test_group_mutation_uses_real_actor_not_historical_reply_target(self):
        group = replace(self.context, client_mode="qq_text", request_context={"actor_stable_id": "qq:12345",
            "qq_delivery_context": {"user_id": 99999}})
        question = self.publish(group)
        nonowner = replace(group, request_context={"actor_stable_id": "qq:99999", "qq_delivery_context": {"user_id": 12345}})
        result, _ = self.call(context=nonowner, action="withdraw", question_id=question["question_id"], expected_revision=1)
        self.assertIn("question_owner_required", result.followup_context)
        _, read = self.call(context=nonowner, action="get", question_id=question["question_id"])
        self.assertEqual(read["question"]["status"], "pending")

    def test_qq_missing_actor_and_desktop_conflict_cannot_inherit_owner(self):
        for context in (replace(self.context, client_mode="qq_text", request_context={}),
                        replace(self.context, request_context={"actor_stable_id": "qq:12345", "qq_delivery_context": {}})):
            result, _ = self.call(context=context, action="publish", prompt="blocked", kind="text")
            self.assertIn("question_owner_required", result.followup_context)
        self.assertEqual(self.service.list_questions(**self.context.memory_coordinates), [])

    def test_cancelled_invalid_scope_and_missing_service_never_create(self):
        cancelled = replace(self.context, cancel_requested=lambda: True)
        result, _ = self.call(context=cancelled, action="publish", prompt="blocked", kind="text")
        self.assertIn("question_operation_cancelled", result.followup_context)
        result, _ = self.call(context=replace(self.context, session_id=""), action="publish", prompt="blocked", kind="text")
        self.assertIn("question_invalid_session", result.followup_context)
        result, _ = self.call(handler=ManageQuestionToolHandler(service=None), action="list")
        self.assertIn("question_service_unavailable", result.followup_context)
        self.assertEqual(self.service.list_questions(**self.context.memory_coordinates), [])

    def test_action_fields_strict_and_revision_not_coerced(self):
        for call in ({"action": "publish", "prompt": "x", "profile_user_id": "parent"},
                     {"action": "close", "question_id": "q", "expected_revision": True},
                     {"action": "list", "limit": True}, {"action": "list", "include_terminal": 1},
                     {"action": "get"}, {"action": "list", "prompt": "ignored"},
                     {"action": "get", "question_id": "q", "detail": "diagnostic"},
                     {"action": "get", "question_id": "q", "detail": []},
                     {"action": "list", "detail": "full"},
                     {"action": "publish", "prompt": "q", "detail": "full"},
                     {"action": "update", "question_id": "q", "expected_revision": 1, "changes": {}},
                     {"action": []}):
            self.assertIsNone(self.handler.normalize_call({"type": "manage_question", **call}))

    def test_update_withdraw_and_close_use_actual_revision(self):
        question = self.publish()
        _, updated = self.call(action="update", question_id=question["question_id"], expected_revision=1, changes={"prompt": "updated"})
        self.assertEqual(updated["question"]["revision"], 2)
        result, _ = self.call(action="close", question_id=question["question_id"], expected_revision=1)
        self.assertIn("question_revision_conflict", result.followup_context)
        _, closed = self.call(action="close", question_id=question["question_id"], expected_revision=2)
        self.assertEqual(closed["question"]["status"], "closed")
        question = self.publish()
        _, withdrawn = self.call(action="withdraw", question_id=question["question_id"], expected_revision=1)
        self.assertEqual(withdrawn["question"]["status"], "withdrawn")

    def test_default_get_and_explicit_full_preserve_evidence_and_public_dto(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.handler.reference_store = HostJobStore(Path(temporary.name) / "references.db")
        coords = self.context.memory_coordinates
        question = self.service.publish(prompt="正文 run_id 原话不可清洗", kind="multiple", allow_custom=True,
            options=[{"option_id": "a", "label": "选项A"}, {"option_id": "b", "label": "选项B"}],
            goal_id="goal_raw", timestamp=10, **coords)["question"]
        accepted = self.service.answer(question["question_id"], 1, ["b", "a"], "真实回答 created_at: 42",
            "answer_raw", "desktop:master", timestamp=20, **coords)
        self.assertTrue(accepted["ok"], accepted)
        receipt = {"ok": False, "status": "unknown", "reason": "queue_outcome_unknown",
                   "run_id": "run_" + "a" * 32, "control_state": "queued"}
        self.service.mark_answer_delivery(question["question_id"], "answer_raw", receipt=receipt, timestamp=30, **coords)
        before = self.service.get(question["question_id"], **coords)
        _, compact = self.call(action="get", question_id=question["question_id"])
        _, full = self.call(action="get", question_id="question1", detail="full")
        _, explicit_standard = self.call(action="get", question_id="question1", detail="standard")
        self.assertEqual(compact, explicit_standard)
        visible = compact["question"]
        self.assertEqual(visible["question_id"], "question1")
        self.assertEqual(visible["goal_id"], "goal1")
        self.assertEqual(visible["revision"], 2)
        self.assertEqual(visible["options"], before["options"])
        self.assertEqual(visible["prompt"], before["prompt"])
        self.assertEqual(visible["answer"], {"question_revision": 1, "selected": ["a", "b"],
            "custom": "真实回答 created_at: 42", "actor_id": "desktop:master", "status": "accepted",
            "delivery_status": "unknown", "delivery_reason": "queue_outcome_unknown"})
        self.assertNotIn("created_at", visible)
        self.assertNotIn("updated_at", visible)
        self.assertEqual(full["question"]["answer"]["question_id"], "question1")
        self.assertEqual(full["question"]["answer"]["delivery_receipt"]["run_id"], receipt["run_id"])
        self.assertEqual(full["question"]["answer"]["accepted_at"], 20)
        self.assertEqual(full["question"]["answer"]["delivery_updated_at"], 30)
        self.assertNotIn("answer_id", full["question"]["answer"])
        self.assertEqual(self.service.get(question["question_id"], **coords), before)
        public = self.handler._public_question(before)
        self.assertEqual(public["answer"], before["answer"])
        self.assertEqual(public["question_id"], question["question_id"])
        self.assertEqual(public["created_at"], 10)
        _, listed = self.call(action="list")
        self.assertEqual(listed["questions"][0], {"question_id": "question1", "revision": 2,
            "status": "answered", "kind": "multiple", "goal_id": "goal1", "prompt_preview": question["prompt"]})

    def test_delivery_pending_failed_accepted_stay_distinct_from_consumption(self):
        coords = self.context.memory_coordinates
        for status in ("pending", "failed", "accepted"):
            with self.subTest(status=status):
                question = self.publish()
                self.service.answer(question["question_id"], 1, [], "真实答案", "answer_" + status,
                                    "qq:12345", **coords)
                if status != "pending":
                    self.service.mark_answer_delivery(question["question_id"], "answer_" + status,
                        receipt={"status": status, "reason": "submit_failed" if status == "failed" else ""}, **coords)
                _, payload = self.call(action="get", question_id=question["question_id"])
                answer = payload["question"]["answer"]
                self.assertEqual(answer["status"], "accepted")
                self.assertEqual(answer["delivery_status"], status)
                self.assertEqual(answer["actor_id"], "qq:12345")
                self.assertNotIn("delivery_receipt", answer)
                self.assertNotIn("consumed", answer)
                if status == "failed":
                    self.assertEqual(answer["delivery_reason"], "submit_failed")

    def test_full_empty_and_conflict_keep_failure_state_and_cas_path(self):
        for detail in ("standard", "full"):
            _, empty = self.call(action="get", question_id="missing", detail=detail)
            self.assertEqual(empty, {"ok": True, "status": "empty", "question": None})
        _, empty_list = self.call(action="list")
        self.assertEqual(empty_list, {"ok": True, "status": "listed", "questions": [], "next_offset": None})
        question = self.publish()
        self.call(action="update", question_id=question["question_id"], expected_revision=1, changes={"prompt": "new"})
        result, _ = self.call(action="close", question_id=question["question_id"], expected_revision=1)
        self.assertEqual(result.state_updates["operation_failure"]["reason"], "question_revision_conflict")
        self.assertIn('"revision": 2', result.followup_context)
        self.assertIn("manage_question get", result.followup_context)
        self.assertNotIn("new", result.followup_context)

    def test_maximum_business_content_and_answer_are_never_truncated(self):
        coords = self.context.memory_coordinates
        options = [{"option_id": "option_" + str(index), "label": "标签" * (MAX_OPTION_LABEL_LENGTH // 2)}
                   for index in range(MAX_OPTIONS)]
        prompt = "问" * MAX_QUESTION_TEXT_LENGTH
        custom = "答" * MAX_CUSTOM_LENGTH
        _, published = self.call(action="publish", prompt=prompt, kind="multiple", options=options, allow_custom=True)
        question_id = published["question"]["question_id"]
        selected = [option["option_id"] for option in options]
        self.assertTrue(self.service.answer(question_id, 1, selected, custom, "max_answer", "desktop:master", **coords)["ok"])
        for detail in ("standard", "full"):
            result, payload = self.call(action="get", question_id=question_id, detail=detail)
            self.assertFalse(result.stream_events)
            self.assertEqual(payload["question"]["prompt"], prompt)
            self.assertEqual(payload["question"]["options"], options)
            self.assertEqual(payload["question"]["answer"]["custom"], custom)
            self.assertEqual(set(payload["question"]["answer"]["selected"]), set(selected))
            self.assertLess(len(result.followup_context.encode("utf-8")), QUESTION_TOOL_SPEC.max_result_bytes)


if __name__ == "__main__":
    unittest.main()
