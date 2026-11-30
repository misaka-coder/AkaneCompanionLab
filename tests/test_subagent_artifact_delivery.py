"""Real scoped file registration and QQ handoff; transport is isolated."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.delivery.text import reply_text_segments
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.tools.handlers.generated_media import SendFileToolHandler
from tests import test_workspace_artifact_handoff as fixtures


class ChildArtifactDeliveryTests(unittest.TestCase):
    setUp = fixtures.WorkspaceArtifactHandoffTests.setUp

    def prepare(self):
        (self.project / "report.md").write_text("Original bytes.\n", encoding="utf-8")
        handler = SendFileToolHandler(generated_file_service=self.h.generated_service,
                                     project_workspace_service=self.service)
        result = handler.execute(call=handler.normalize_call({"type": "send_file", "path": "report.md"}),
                                 context=self.context)
        deliveries = [dict(event["file"]) for event in result.stream_events
            if event.get("type") == "file_ready" and event.get("send_to_user")]
        self.assertEqual(len(deliveries), 1, result)
        self.qq = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id=self.context.profile_user_id, session_id=self.context.session_id)
        self.gateway = NapCatQQGateway()
        self.sender = build_qq_agent_reply_sender(qq_gateway=self.gateway,
            engine=SimpleNamespace(_get_generated_file_service=lambda: self.h.generated_service))
        return deliveries

    def test_send_file_event_is_delivered_without_modifying_or_registering_it_again(self):
        deliveries = self.prepare()
        (self.project / "report.md").write_text("Later edit.", encoding="utf-8")
        with (patch.object(self.gateway, "send_reply", return_value={"ok": True}),
              patch.object(self.gateway, "send_file", return_value={"ok": True}) as send,
              patch.object(self.h.generated_service, "register_workspace_artifact", side_effect=AssertionError)):
            result = self.sender(delivery_context=self.qq.to_delivery_context(), text="报告完成。", deliveries=deliveries)
        self.assertTrue(result["ok"], result)
        self.assertEqual(send.call_count, 1)
        resource = self.h.generated_service.resolve_input_resource(profile_user_id=self.context.profile_user_id,
            session_id=self.context.session_id, target=deliveries[0]["handle"], timestamp=None)
        from pathlib import Path
        self.assertEqual(Path(resource["absolute_path"]).read_text(encoding="utf-8"), "Original bytes.\n")

    def test_delivery_retry_does_not_repeat_the_text_that_was_already_sent(self):
        deliveries = self.prepare()
        with (patch.object(self.gateway, "send_reply", return_value={"ok": True}) as text,
              patch.object(self.gateway, "send_file", side_effect=[{"ok": False, "reason": "fixture_failure"}, {"ok": True}]) as file):
            first = self.sender(delivery_context=self.qq.to_delivery_context(), text="报告完成。", deliveries=deliveries)
            self.assertFalse(first["ok"], first)
            second = self.sender(delivery_context=self.qq.to_delivery_context(), text="报告完成。", deliveries=deliveries,
                                 prior_delivery=first)
        self.assertTrue(second["ok"], second)
        self.assertEqual(text.call_count, 1)
        self.assertEqual(file.call_count, 2)

    def test_foreign_session_cannot_deliver_another_sessions_handle(self):
        deliveries = self.prepare()
        other = replace(self.qq, session_id="another-session")
        with (patch.object(self.gateway, "send_reply", return_value={"ok": True}),
              patch.object(self.gateway, "send_file", return_value={"ok": True}) as send):
            result = self.sender(delivery_context=other.to_delivery_context(), text="Requested file.", deliveries=deliveries)
        self.assertFalse(result["ok"], result)
        self.assertEqual(send.call_count, 0)

    def test_markdown_code_block_keeps_its_newlines_and_indentation(self):
        body = "报告：\n\n```python\ndef f():\n    return 1\n\nprint(f())\n```\n\n检查通过。"
        parts = reply_text_segments(body)
        self.assertEqual(parts[1], "```python\ndef f():\n    return 1\n\nprint(f())\n```")
        self.assertEqual("\n\n".join(parts), body)

    def test_qq_prose_is_plain_but_technical_symbols_and_code_keep_their_content(self):
        body = ("## **检查结果**\n\n修复**已完成**，*检查通过*，__可以继续__。\n\n"
                "* 文件：`report.md`\n* 保留 C#、#topic、*.py、**/*.py、src/**/tests/**、a_b_c 和 2 * 3 * 4。\n\n"
                "```python\n# **literal**\n    pattern = '**/*.py'\n\nprint(pattern)\n```\n\n"
                "正文中的 `**literal**` 与 ``a`b__c`` 保留。\n\n***\n\n结束。")
        self.assertEqual(reply_text_segments(body), [
            "检查结果", "修复已完成，检查通过，可以继续。",
            "• 文件：`report.md`", "• 保留 C#、#topic、*.py、**/*.py、src/**/tests/**、a_b_c 和 2 * 3 * 4。",
            "```python\n# **literal**\n    pattern = '**/*.py'\n\nprint(pattern)\n```",
            "正文中的 `**literal**` 与 ``a`b__c`` 保留。", "结束。"])

    def test_longer_or_unclosed_fences_keep_code_prose_markers_literal(self):
        for code in ("````markdown\n```python\n# **literal**\n```\n\n* literal\n````",
                     "~~~python\n# **literal**\n\n* literal"):
            with self.subTest(code=code):
                self.assertEqual(reply_text_segments("## 示例\n\n" + code), ["示例", code])

    def test_qq_message_cap_merges_the_tail_without_dropping_it(self):
        paragraphs = [f"第 {i} 段。" for i in range(1, 12)]
        body = "\n\n".join(paragraphs)
        gateway = NapCatQQGateway()
        with patch("config.QQ_REPLY_MAX_SEGMENTS", 3, create=True):
            parts = gateway.render_reply_messages({"speech": body})
        displayed = [part.rstrip("。") for part in paragraphs]
        self.assertEqual(parts, [*displayed[:2], "\n".join(displayed[2:])])
        with patch("config.QQ_REPLY_MAX_SEGMENTS", 1, create=True):
            self.assertEqual(gateway.render_reply_messages({"speech": body}), ["\n".join(displayed)])

    def test_retry_of_plain_qq_delivery_only_sends_the_failed_sentence(self):
        self.prepare()
        body = "## 完成\n\n**修复**已验证。\n\n* 说明已发出。"
        with (patch("config.QQ_REPLY_SEGMENT_DELAY_SECONDS", 0),
              patch.object(self.gateway, "send_reply", side_effect=[
                  {"ok": True}, {"ok": False, "reason": "fixture_failure"},
                  {"ok": True}, {"ok": True}]) as send):
            first = self.sender(delivery_context=self.qq.to_delivery_context(), text=body)
            self.assertFalse(first["ok"], first)
            second = self.sender(delivery_context=self.qq.to_delivery_context(), text=body, prior_delivery=first)
        self.assertTrue(second["ok"], second)
        self.assertEqual([call.args[1] for call in send.call_args_list],
                         ["完成", "修复已验证", "• 说明已发出", "修复已验证"])

    def test_silent_share_keeps_a_real_scoped_handle_without_requesting_a_model(self):
        from companion_v01.agent.assembly import build_subagent_runtime
        from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
        from companion_v01.jobs.contracts import HostJobOwner
        from companion_v01.jobs.store.service import HostJobStore
        from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks, _providers
        deliveries = self.prepare()
        store = HostJobStore(self.project / "share-test.db")
        engine = _Engine(store)
        engine._get_generated_file_service = lambda: self.h.generated_service
        runtime = build_subagent_runtime(engine=engine, store=store, background_tasks=_HoldingBackgroundTasks(),
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        runtime.providers = _providers(lambda *args, **kwargs: self.fail("no child model should run"))
        owner = HostJobOwner(self.context.profile_user_id, self.context.session_id)
        admitted = runtime.submit(owner=owner, task="Discuss the report.", working_directory=str(self.project),
            conversation_ref="parent-ref", channel="qq_text")
        self.assertTrue(admitted["ok"], admitted)
        scope = AgentMessageScope(profile_user_id=owner.profile_user_id, session_id=owner.session_id, channel="qq_text")
        request = AgentMessageRequest(message_id="share-report", sender="subagent", sender_id=admitted["agent_id"],
            recipient="parent_model", body="The agreed report is ready.", disposition="memory_only", scope=scope,
            artifacts=({"handle": deliveries[0]["handle"]},))
        with patch.object(engine.agent_messages, "submit_host_turn", side_effect=AssertionError("silent means no turn")):
            result = engine.agent_messages.send(request)
        self.assertTrue(result["ok"], result)
        fields = engine.timeline_events[0]["event"]["fields"]
        self.assertEqual(fields["agent_sender_id"], admitted["agent_id"])
        self.assertIn(deliveries[0]["handle"], fields["artifact_handles"])
        rejected = engine.agent_messages.send(replace(request, message_id="foreign-share",
            scope=replace(scope, session_id="another-session")))
        self.assertFalse(rejected["ok"], rejected)
        self.assertEqual(len(engine.timeline_events), 1)


if __name__ == "__main__":
    unittest.main()
