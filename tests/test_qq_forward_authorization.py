"""Single-message forwards require both trusted source and destination."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.gateway import NapCatQQGateway
from tests.test_onebot_action_tool import _Transport


class QQForwardAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("companion_v01.channels.qq.gateway.config.MASTER_QQ", "10001"))
        self.gateway = NapCatQQGateway()
        self.transport = _Transport()
        self.gateway._onebot_transport = self.transport

    def context(self, group):
        return QQMessageContext(should_respond=True, reason="mention", is_group=group,
            target_id=20001 if group else 10002, group_id=20001 if group else 0,
            user_id=10002, source_message_id="30001", session_id="group" if group else "private",
            reply_reference={"message_id": "30002", "conversation_kind": "group" if group else "private",
                             "conversation_id": "20001" if group else "10002"})

    def call(self, context, **kwargs):
        return self.gateway.call_model_onebot_action(context,
            action="forward_group_single_msg" if context.is_group else "forward_friend_single_msg", **kwargs)

    def test_arbitrary_source_is_rejected_before_transport_even_with_selector(self):
        for group in (True, False):
            for selector in (None, {"kind": "current_message"}):
                with self.subTest(group=group, selector=selector):
                    result = self.call(self.context(group), params={"message_id": "99999"}, message_selector=selector)
                    self.assertEqual(result["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])

    def test_merged_and_regular_sends_reject_unverified_nested_node_sources(self):
        bad = {"type": "node", "data": {"id": "99999"}}
        nested = {"type": "node", "data": {"user_id": "10002", "content": [bad]}}
        cq_nested = {"type": "node", "data": {"content": "[CQ:node,id=99999]"}}
        for group in (True, False):
            actions = ("send_group_msg", "send_group_forward_msg") if group else (
                "send_private_msg", "send_private_forward_msg")
            for action in actions:
                fields = ("messages", "message") if "forward" in action else ("message",)
                for field in fields:
                    for content in (bad, [bad], nested, cq_nested, "[CQ:node,id=99999]",
                                    "[CQ:node,content=&#91;CQ:node&#44;id=99999&#93;]"):
                        with self.subTest(action=action, field=field, content=content):
                            result = self.gateway.call_model_onebot_action(
                                self.context(group), action=action, params={field: content})
                            self.assertEqual(result["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])

    def test_merged_sends_keep_constructed_content_and_verified_message_references(self):
        for group in (True, False):
            context = self.context(group)
            self.gateway._remember_successful_outbound(
                "send_group_msg" if group else "send_private_msg",
                {"group_id" if group else "user_id": context.target_id},
                {"ok": True, "data": {"message_id": "30003"}})
            for content in (
                [{"type": "node", "data": {"id": value}} for value in ("30001", "30002", "30003")],
                {"type": "node", "data": {"content": "[CQ:node,id=30002]"}},
                {"type": "node", "data": {"content": [{"type": "text", "data": {"text": "[CQ:node,id=99999]"}}]}},
            ):
                result = self.gateway.call_model_onebot_action(context,
                    action="send_group_forward_msg" if group else "send_private_forward_msg",
                    params={"messages": content})
                self.assertTrue(result["ok"], result)

    def test_merged_owner_bypass_and_cross_destination_guard(self):
        for group in (True, False):
            context = self.context(group)
            action = "send_group_forward_msg" if group else "send_private_forward_msg"
            target = "group_id" if group else "user_id"
            params = {target: 99999, "messages": [{"type": "node", "data": {"id": "30001"}}]}
            result = self.gateway.call_model_onebot_action(context, action=action, params=params)
            self.assertEqual(result["status"], "forbidden")
            params["messages"][0]["data"]["id"] = "99999"
            result = self.gateway.call_model_onebot_action(replace(context, user_id=10001), action=action, params=params)
            self.assertTrue(result["ok"])

    def test_recent_bot_source_from_another_conversation_is_not_trusted(self):
        self.gateway._remember_successful_outbound("send_group_msg", {"group_id": 99999},
            {"ok": True, "data": {"message_id": "40001"}})
        result = self.gateway.call_model_onebot_action(self.context(True), action="send_group_forward_msg",
            params={"messages": {"type": "node", "data": {"id": "40001"}}})
        self.assertEqual(result["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])

    def test_auto_escape_only_makes_top_level_message_strings_inert(self):
        for auto_escape in (True, "true"):
            result = self.gateway.call_model_onebot_action(self.context(True), action="send_group_msg",
                params={"message": "[CQ:node,id=99999]", "auto_escape": auto_escape})
            self.assertTrue(result["ok"])
            for content in ("[CQ:node,id=99999]", {"type": "node", "data": {"content": "[CQ:node,id=99999]"}}):
                result = self.gateway.call_model_onebot_action(self.context(True), action="send_group_forward_msg",
                    params={"messages": content, "auto_escape": auto_escape})
                self.assertEqual(result["status"], "forbidden")

    def test_forward_message_alias_never_uses_auto_escape_to_skip_source_checks(self):
        for group in (True, False):
            for auto_escape in (True, "true"):
                with self.subTest(group=group, auto_escape=auto_escape):
                    result = self.gateway.call_model_onebot_action(self.context(group),
                        action="send_group_forward_msg" if group else "send_private_forward_msg",
                        params={"message": "[CQ:node,id=99999]", "auto_escape": auto_escape})
                    self.assertEqual(result["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])

    def test_current_and_host_resolved_sources_can_forward_to_current_destination(self):
        for group in (True, False):
            context = self.context(group)
            for params, selector in (({"message_id": "30001"}, None), ({}, {"kind": "current_message"}),
                                     ({}, {"kind": "replied_message"})):
                with self.subTest(group=group, selector=selector):
                    self.assertTrue(self.call(context, params=params, message_selector=selector)["ok"])
            self.gateway._remember_successful_outbound(
                "send_group_msg" if group else "send_private_msg",
                {"group_id" if group else "user_id": context.target_id},
                {"ok": True, "data": {"message_id": "30003"}})
            self.assertTrue(self.call(context, params={}, message_selector={"kind": "recent_bot_message"})["ok"])

    def test_trusted_source_does_not_grant_cross_destination_access(self):
        for group in (True, False):
            with self.subTest(group=group):
                result = self.call(self.context(group), params={"group_id" if group else "user_id": 99999},
                                   message_selector={"kind": "replied_message"})
                self.assertEqual(result["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])

    def test_owner_retains_explicit_cross_conversation_authority(self):
        for group in (True, False):
            context = replace(self.context(group), user_id=10001)
            self.assertTrue(self.call(context, params={"message_id": "99999",
                "group_id" if group else "user_id": 88888})["ok"])

    def test_forward_resource_id_is_not_a_verified_message_id(self):
        context = self.context(True)
        context = replace(context, forward_references=({"source_message_id": "30001", "forward_id": "99999",
            "conversation_kind": "group", "conversation_id": "20001"},))
        self.assertEqual(context.verified_forward_ids, ("99999",))
        self.assertEqual(self.call(context, params={"message_id": "99999"})["status"], "forbidden")
        self.assertEqual(self.transport.calls, [])
