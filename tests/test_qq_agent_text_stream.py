"""QQ character and working Agent text share streaming and durable final dedup."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from memcore import StreamingSpeechParser

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks


class QQAgentTextStreamTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True, QQ_STREAM_IMMEDIATE_SEGMENTS=0)
        self.context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id="owner", session_id="qq_pri_test", reply_mode="text")
        self.gateway = NapCatQQGateway()
        self.sends = []
        self.failures_remaining = 0

        def transport(action, params, *, timeout):
            self.assertEqual(action, "send_private_msg")
            self.assertEqual(params["user_id"], self.context.target_id)
            self.sends.append("".join(segment["data"]["text"] for segment in params["message"]
                                      if segment["type"] == "text"))
            if self.failures_remaining:
                self.failures_remaining -= 1
                return {"ok": False, "reason": "fixture_transport_failure"}
            return {"ok": True, "data": {"message_id": len(self.sends)}}

        self.enterContext(patch.object(self.gateway, "_call_and_track_outbound", side_effect=transport))
        self.enterContext(patch("config.QQ_REPLY_SEGMENT_DELAY_SECONDS", 0))
        self.sender = build_qq_agent_reply_sender(engine=None, qq_gateway=self.gateway, config_module=self.config)
        self.delivery = None
        self.sequence = 0

    def consume(self, event):
        self.delivery = self.sender(delivery_context=self.context.to_delivery_context(), text="",
            stream_event={**event, "delivery_sequence": self.sequence}, prior_delivery=self.delivery)
        self.sequence += 1
        return self.delivery

    def finish(self, text):
        self.delivery = self.sender(delivery_context=self.context.to_delivery_context(), text=text,
                                    prior_delivery=self.delivery)
        return self.delivery

    @staticmethod
    def parser_events(text, mode):
        parser = StreamingSpeechParser(mode=mode)
        wire = json.dumps({"speech": text}, ensure_ascii=False) if mode == "memcore_json" else text
        events = []
        for start in range(0, len(wire), 7):
            events.extend(parser.feed(wire[start:start + 7]))
        events.extend(parser.finish())
        return events

    def test_plain_and_json_streams_have_the_same_live_sentence_delivery(self):
        text = "第一句。第二句！她说：“继续看《文档》吧。”结束。"
        events = self.parser_events(text, "plain")
        for event in events:
            self.consume(event)
        self.assertGreater(len(self.sends), 1)
        live = list(self.sends)
        self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        self.assertTrue(self.finish(text)["ok"])
        self.assertEqual(self.sends, live)

        self.sends.clear()
        json_events = self.parser_events(text, "memcore_json")
        outer = self
        class Engine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload):
                yield from json_events
                # The same sentences have already arrived before finalization.
                outer.assertEqual(outer.sends, live)
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": {"speech": text, "tool_events": []}}

        with patch.object(self.gateway, "send_emotion_mface", return_value={"ok": True, "status": "skipped"}):
            result = _process_qq_turn_streaming(engine=Engine(), qq_gateway=self.gateway,
                context=self.context, turn_payload={"message": "测试"}, config_module=self.config)
        self.assertTrue(result["send_result"]["ok"], result)
        self.assertEqual(self.sends, live)

    def test_repeated_sentences_within_one_stage_survive_but_next_stage_replay_does_not(self):
        for text in ("收到。", "收到。"):
            self.consume({"type": "speech_segment", "text": text})
        self.consume({"type": "assistant_stage_decision", "has_tool_call": True})
        self.consume({"type": "speech_segment", "text": "收到。收到。新的结果。"})
        self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        self.finish("收到。收到。新的结果。")
        self.assertEqual(self.sends, ["收到", "收到", "新的结果"])

    def test_failed_live_send_is_retried_once_at_final_and_not_after_success(self):
        self.failures_remaining = 1
        failed = self.consume({"type": "speech_segment", "text": "过程说明。"})
        self.assertFalse(failed["ok"], failed)
        self.assertEqual(failed["reason"], "fixture_transport_failure")
        self.consume({"type": "assistant_stage_decision", "has_tool_call": True})
        self.consume({"type": "speech_segment", "text": "已完成！"})
        self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        self.assertTrue(self.finish("已完成！")["ok"])
        self.assertTrue(self.finish("已完成！")["ok"])
        self.assertEqual(self.sends, ["过程说明", "已完成！", "过程说明"])

    def test_stream_switch_and_quota_use_the_same_config_and_keep_tail(self):
        for enabled, quota, expected_live in ((False, 0, 0), (True, 1, 1), (True, 0, 3)):
            with self.subTest(enabled=enabled, quota=quota):
                self.config.QQ_STREAM_REPLIES_ENABLED = enabled
                self.config.QQ_STREAM_IMMEDIATE_SEGMENTS = quota
                self.delivery = None
                self.sends.clear()
                for text in ("第一句。", "第二句！", "第三句？"):
                    self.consume({"type": "speech_segment", "text": text})
                self.assertEqual(len(self.sends), expected_live)
                self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
                self.assertTrue(self.finish("第一句。第二句！第三句？")["ok"])
                visible = "\n".join(self.sends)
                for phrase in ("第一句", "第二句", "第三句"):
                    self.assertEqual(visible.count(phrase), 1)

    def test_tool_receipt_only_suppresses_text_really_delivered_to_this_chat(self):
        for receipt, expected in (({"ok": True, "status": "success", "current_conversation_text": "已发送！"}, []),
                                  ({"ok": False, "status": "failed", "current_conversation_text": "已发送！"}, ["已发送！"]),
                                  ({"ok": True, "status": "success"}, ["已发送！"])):
            with self.subTest(receipt=receipt):
                self.delivery = None
                self.sends.clear()
                self.consume({"type": "qq_visible_action_receipt", "message_id": "tool-1", **receipt})
                self.consume({"type": "speech_segment", "text": "已发送！"})
                self.assertTrue(self.finish("已发送！")["ok"])
                self.assertEqual(self.sends, expected)

    def test_final_only_tool_receipt_is_used_when_streaming_is_off(self):
        self.config.QQ_STREAM_REPLIES_ENABLED = False
        self.consume({"type": "final", "payload": {"tool_events": [{
            "type": "qq_visible_action_receipt", "ok": True, "status": "success",
            "current_conversation_text": "工具已发送。"}]}})
        self.assertTrue(self.finish("工具已发送。")["ok"])
        self.assertEqual(self.sends, [])

    def test_stopped_run_discards_deferred_text_and_next_run_is_independent(self):
        self.config.QQ_STREAM_IMMEDIATE_SEGMENTS = 1
        self.consume({"type": "speech_segment", "text": "已发送。"})
        self.consume({"type": "speech_segment", "text": "不应再发送。"})
        self.consume({"type": "turn_stopped"})
        self.finish("")
        self.assertEqual(self.sends, ["已发送"])
        self.delivery = None
        self.consume({"type": "speech_segment", "text": "已发送。"})
        self.assertEqual(self.sends, ["已发送", "已发送"])

    def test_main_cancellation_after_last_event_does_not_flush_a_failed_send(self):
        self.failures_remaining = 1
        stopped = False
        class Engine:
            def process_turn_stream(self, payload):
                nonlocal stopped
                yield {"type": "speech_segment", "text": "取消后不要补发。"}
                stopped = True
        with cancellation_scope(lambda: stopped):
            result = _process_qq_turn_streaming(engine=Engine(), qq_gateway=self.gateway,
                context=self.context, turn_payload={"message": "测试"}, config_module=self.config)
        self.assertEqual(result["send_result"]["status"], "stopped")
        self.assertEqual(self.sends, ["取消后不要补发"])

    def test_final_display_preserves_code_and_does_not_mutate_raw_answer(self):
        text = "## 结果\n\n修复已完成。验证已通过！\n链接：https://example.test/?a=1&b=2\n\n```python\n# **literal**\n    x = '*.py'\n```"
        self.finish(text)
        self.assertEqual(self.sends, ["结果", "修复已完成", "验证已通过！",
            "链接：https://example.test/?a=1&b=2", "```python\n# **literal**\n    x = '*.py'\n```"])
        self.assertTrue(text.startswith("## 结果"))

    def bind_job(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "jobs.db"
        self.store = HostJobStore(self.path)
        self.engine = _Engine(self.store)
        runtime = build_subagent_runtime(engine=self.engine, store=self.store,
            background_tasks=_HoldingBackgroundTasks(), completion_publisher=None, completion_work=None,
            conversation_ref_issuer=lambda _: "parent-ref")
        self.engine.agent_reply_senders.register("qq", self.sender)
        self.owner = HostJobOwner(self.context.profile_user_id, self.context.session_id)
        started = runtime.submit(owner=self.owner, task="测试长任务", working_directory=str(self.path.parent),
            conversation_ref="parent-ref", channel="qq_text",
            reply_delivery={"channel": "qq", "context": self.context.to_delivery_context()})
        self.assertTrue(started["ok"], started)
        return started

    def complete_job(self, started, text):
        claim = self.store.claim(started["job_id"], worker_id="test")
        done = self.store.succeed(started["job_id"], claim_token=claim["claim_token"], result={"reply_text": text})
        self.assertTrue(done["ok"], done)
        job = self.store.get(started["job_id"], owner=self.owner)
        result = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(result.ok, result)
        return job

    def test_delivery_survives_public_trace_overflow_and_reopened_sender(self):
        started = self.bind_job()
        for index in range(51):
            result = self.engine.publish_subagent_progress(agent_id=started["agent_id"], run_id=started["job_id"],
                owner=self.owner, event={"type": "progress", "text": f"步骤{index}！",
                                        "progress_id": str(index), "delivery_sequence": index})
            self.assertTrue(result["delivery_ok"], result)
        self.assertEqual(len(self.sends), 51)
        trace = self.store.subagent_progress(started["job_id"], owner=self.owner)
        self.assertEqual(len(trace), 40)
        self.assertFalse(any(e.get("progress_id") == "0" for e in trace))
        self.engine.host_subagent_jobs.store = HostJobStore(self.path)
        self.engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(
            engine=self.engine, qq_gateway=self.gateway, config_module=self.config))
        self.engine.publish_subagent_progress(agent_id=started["agent_id"], run_id=started["job_id"],
            owner=self.owner, event={"type": "progress", "text": "步骤0！", "progress_id": "0", "delivery_sequence": 0})
        self.assertEqual(len(self.sends), 51)
        self.complete_job(started, "".join(f"步骤{index}！" for index in range(51)))
        self.assertEqual(len(self.sends), 51)

    def test_silent_final_still_retries_deferred_process_text(self):
        started = self.bind_job()
        self.failures_remaining = 1
        self.engine.publish_subagent_progress(agent_id=started["agent_id"], run_id=started["job_id"], owner=self.owner,
            event={"type": "progress", "text": "保留这条过程说明。", "progress_id": "0", "delivery_sequence": 0})
        self.complete_job(started, "")
        self.assertEqual(self.sends, ["保留这条过程说明", "保留这条过程说明"])

    def test_final_channel_exception_keeps_successful_stream_receipts_for_retry(self):
        started = self.bind_job()
        self.engine.publish_subagent_progress(agent_id=started["agent_id"], run_id=started["job_id"], owner=self.owner,
            event={"type": "progress", "text": "已经发出！", "progress_id": "0", "delivery_sequence": 0})
        claim = self.store.claim(started["job_id"], worker_id="test")
        self.store.succeed(started["job_id"], claim_token=claim["claim_token"],
                           result={"reply_text": "已经发出！新的尾句！"})
        job = self.store.get(started["job_id"], owner=self.owner)
        with patch.object(self.gateway, "send_replies", side_effect=OSError("fixture failure")):
            first = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertFalse(first.ok, first)
        self.assertEqual(first.reason, "agent_reply_OSError")
        job = self.store.get(job.job_id, owner=self.owner)
        second = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(second.ok, second)
        self.assertEqual(self.sends, ["已经发出！", "新的尾句！"])


if __name__ == "__main__":
    unittest.main()
