"""Reply addressing uses admitted messages and the existing Jobs delivery path."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.conversation.agent_messages import AgentMessageRequest
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler
from tests import test_agent_messages as fixtures


class AgentMessageReplyRoutingTests(unittest.TestCase):
    build = fixtures.AgentMessageServiceTests.build

    def setUp(self):
        self.service = self.build()
        self.runtime.background_tasks = fixtures._HoldingBackgroundTasks()
        self.scope = fixtures._scope(actor_stable_id="qq:10001")
        self.first = self.register("first", "大猫娘")
        self.second = self.register("second", "大猫娘")
        self.worker = self.register("worker", "复核")
        self.other = self.register("other", "另一位复核")

    def register(self, key, label):
        result = self.runtime.register(owner=fixtures.OWNER, label=label,
            character_pack_id="cecilia", channel="qq_text", actor_id="qq:10001",
            idempotency_key=key, conversation_ref="parent-ref", working_directory=str(Path.cwd()))
        self.assertTrue(result["ok"], result)
        return result["agent_id"]

    def send(self, message_id, sender, target, *, sender_kind="subagent", recipient="subagent", **kwargs):
        return self.service.send(AgentMessageRequest(message_id, sender_kind, sender, recipient,
            "Check the source and report back.", kwargs.pop("scope", self.scope),
            recipient_agent_id=target, **kwargs))

    def assignment(self):
        result = self.send("assignment", self.first, self.worker)
        self.assertTrue(result["ok"], result)
        return result

    def reply(self, **overrides):
        values = dict(message_id="answer", sender="subagent", sender_id=self.worker, recipient="",
            body="Source verified.", scope=self.scope, reply_to="assignment")
        values.update(overrides)
        return AgentMessageRequest(**values)

    def assert_rejected_without_delivery(self, request, reason):
        with patch.object(self.runtime, "submit", wraps=self.runtime.submit) as submit, \
             patch.object(self.service, "submit_host_turn") as parent, \
             patch.object(self.engine, "record_plugin_timeline_event") as memory:
            result = self.service.send(request)
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["reason"], reason, result)
            submit.assert_not_called()
            parent.assert_not_called()
            memory.assert_not_called()

    def test_reply_disambiguates_duplicate_names_and_records_one_delivery(self):
        self.assignment()
        for index, fields in enumerate(({}, {"recipient": "subagent"},
                                       {"recipient": "subagent", "recipient_agent_id": "大猫娘"},
                                       {"recipient": "subagent", "recipient_agent_id": self.first})):
            with self.subTest(fields=fields):
                request = self.reply(message_id=f"answer-{index}", **fields)
                accepted = self.service.send(request)
                self.assertTrue(accepted["ok"], accepted)
                self.assertEqual(accepted["agent_id"], self.first)
                duplicate = self.service.send(request)
                self.assertTrue(duplicate["ok"], duplicate)
                self.assertTrue(duplicate["duplicate"], duplicate)
        receipt = self.service.read(message_id="assignment", scope=self.scope)
        replies = receipt["reply"]["messages"]
        self.assertEqual(len(replies), 4)
        self.assertEqual({item["agent_recipient_id"] for item in replies}, {self.first})

    def test_new_message_with_a_duplicate_name_still_requires_a_choice(self):
        self.assert_rejected_without_delivery(self.reply(reply_to="", recipient="subagent",
            recipient_agent_id="大猫娘"), "subagent_target_ambiguous")

    def test_reply_accepts_original_and_current_names_after_rename(self):
        self.assignment()
        self.store.set_agent_view_preference(owner=fixtures.OWNER, character_pack_id="cecilia",
            channel="qq_text", agent_id=self.first, label="主控")
        for index, name in enumerate(("大猫娘", "主控")):
            with self.subTest(name=name):
                accepted = self.service.send(self.reply(message_id=f"renamed-answer-{index}",
                    recipient="subagent", recipient_agent_id=name))
                self.assertTrue(accepted["ok"], accepted)
                self.assertEqual(accepted["agent_id"], self.first)

    def test_conflicting_explicit_recipient_is_rejected(self):
        self.assignment()
        for fields in ({"recipient": "subagent", "recipient_agent_id": self.second},
                       {"recipient": "subagent", "recipient_agent_id": "另一位复核"},
                       {"recipient": "parent_model"}):
            with self.subTest(fields=fields):
                self.assert_rejected_without_delivery(self.reply(**fields), "agent_message_reply_recipient_mismatch")

    def test_other_agents_message_and_unknown_reference_are_not_reply_addresses(self):
        self.assignment()
        self.assert_rejected_without_delivery(self.reply(sender_id=self.other), "agent_message_reply_not_received")
        self.assert_rejected_without_delivery(self.reply(reply_to="missing"), "agent_message_reply_not_received")

    def test_reply_to_queued_followup_uses_its_sender_instead_of_initial_delegator(self):
        self.assignment()
        followup = self.send("followup", self.second, self.worker)
        self.assertTrue(followup["ok"], followup)
        accepted = self.service.send(self.reply(reply_to="followup"))
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(accepted["agent_id"], self.second)

    def test_deleted_sender_does_not_redirect_to_an_agent_with_the_same_name(self):
        self.assignment()
        deleted = self.runtime.delete(self.first, owner=fixtures.OWNER, character_pack_id="cecilia",
                                      channel="qq_text", actor_id="qq:10001")
        self.assertTrue(deleted["ok"], deleted)
        self.assert_rejected_without_delivery(self.reply(recipient="subagent", recipient_agent_id="大猫娘"),
                                              "agent_message_binding_unavailable")

    def test_reply_to_character_and_back_reuses_existing_receipts(self):
        assignment = self.send("assignment", "parent_model", self.worker, sender_kind="parent_model")
        self.assertTrue(assignment["ok"], assignment)
        with patch.object(self.service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="reply")) as parent:
            reply = self.service.send(self.reply())
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(parent.call_args.args[0].data["agent_recipient"], "parent_model")
        self.assertEqual(parent.call_args.args[0].data["reply_to"], "assignment")
        acknowledgement = self.service.send(self.reply(message_id="ack", sender="parent_model",
            sender_id="parent_model", reply_to="answer"))
        self.assertTrue(acknowledgement["ok"], acknowledgement)
        self.assertEqual(acknowledgement["agent_id"], self.worker)
        self.assertEqual(self.service.read(message_id="answer", scope=self.scope)["reply"]["status"], "received")

    def ask_character(self):
        self.assignment()
        with patch.object(self.service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="question")):
            asked = self.send("question", self.worker, "", recipient="parent_model")
        self.assertTrue(asked["ok"], asked)

    def test_parent_reply_cannot_cross_owner_role_or_channel(self):
        self.ask_character()
        for scope in (replace(self.scope, profile_user_id="someone-else"),
                      replace(self.scope, session_id="another-conversation"),
                      replace(self.scope, character_pack_id="another-character"),
                      replace(self.scope, channel="desktop_pet")):
            with self.subTest(scope=scope):
                self.assert_rejected_without_delivery(self.reply(sender="parent_model", sender_id="parent_model",
                    reply_to="question", scope=scope), "agent_message_reply_not_received")

    def test_rejected_character_input_does_not_become_a_reply_address(self):
        self.assignment()
        with patch.object(self.service, "submit_host_turn", return_value=None):
            result = self.send("rejected-question", self.worker, "", recipient="parent_model")
        self.assertFalse(result["ok"], result)
        self.assert_rejected_without_delivery(self.reply(sender="parent_model", sender_id="parent_model",
            reply_to="rejected-question"), "agent_message_reply_not_received")

    def test_human_input_has_no_agent_reply_address(self):
        sent = self.send("assignment", "qq:10001", self.worker, sender_kind="human")
        self.assertTrue(sent["ok"], sent)
        self.assert_rejected_without_delivery(self.reply(), "agent_message_reply_sender_not_agent")

    def test_reply_keeps_current_authority_instead_of_inheriting_the_original_sender(self):
        from tests.test_subagent_policy import SubagentPolicyTests
        self.assignment()
        scope = replace(self.scope, actor_stable_id="qq:20002", actor_profile_user_id="qq_20002",
            authorization_profile_user_id="qq_20002", capability_selection=SubagentPolicyTests().selection(("web_search",)))
        accepted = self.service.send(self.reply(scope=scope))
        self.assertTrue(accepted["ok"], accepted)
        payload = self.store.get(accepted["job_id"], owner=fixtures.OWNER).payload
        self.assertEqual(payload["allowed_tools"], ["web_search"])
        self.assertEqual(payload["execution_context"]["actor_stable_id"], "qq:20002")
        self.assertEqual(payload["execution_context"]["authorization_profile_user_id"], "qq_20002")

    def test_memory_only_reply_uses_the_same_address_without_waking_its_recipient(self):
        self.assignment()
        with patch.object(self.runtime, "submit", wraps=self.runtime.submit) as submit:
            result = self.service.send(self.reply(disposition="memory_only"))
            submit.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "recorded")
        event = self.engine.timeline_events[-1]
        self.assertEqual(event["user_id"], self.first)
        self.assertEqual(event["event"]["fields"]["reply_to"], "assignment")

    def test_model_tool_can_reply_with_only_body_and_message_id(self):
        self.assignment()
        handler = AgentMessageToolHandler(service=self.service)
        agent = AgentSessionScope(self.worker, "复核", fixtures.OWNER.profile_user_id,
            fixtures.OWNER.session_id, "cecilia", conversation_ref="parent-ref")
        context = ToolExecutionContext(profile_user_id=fixtures.OWNER.profile_user_id,
            session_id=fixtures.OWNER.session_id, now_ts=1, visual_payload={}, client_mode="qq_text",
            character_pack_id="cecilia", agent_session=agent, invocation_id="reply-call",
            request_context={"actor_stable_id": "qq:10001"})
        result = handler.execute(call={"type": "agent_message", "action": "send", "body": "Done.",
                                       "reply_to": "assignment"}, context=context)
        payload = json.loads(result.followup_context)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["agent_id"], self.first)
        self.assertIsNone(handler.normalize_call({"type": "agent_message", "action": "send", "body": "No target."}))


if __name__ == "__main__":
    unittest.main()
