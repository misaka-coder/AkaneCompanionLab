"""Isolated HTTP substitutes exercise real QQ transport, stream and final settlement."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.delivery.stream import QQTextReplyStream
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.channels.qq.onebot.transport import OneBotActionTransport
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks
from tests.test_onebot_transport import _Response, _Session, _config


def ack():
    return _Response({"status": "ok", "retcode": 0, "data": {"message_id": 42}})


class QQTextUnknownDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True, QQ_STREAM_IMMEDIATE_SEGMENTS=0)
        self.context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id="owner", session_id="qq_pri_unknown_test", reply_mode="text")
        self.gateway = NapCatQQGateway()
        self.http = _Session([])
        self.gateway._onebot_transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="", bot_id="1"), session=self.http)
        self.enterContext(patch("config.QQ_REPLY_SEGMENT_DELAY_SECONDS", 0))
        self.enterContext(patch.object(self.gateway, "send_emotion_mface",
                                      return_value={"ok": True, "status": "skipped"}))
        self.sender = build_qq_agent_reply_sender(engine=None, qq_gateway=self.gateway, config_module=self.config)
        self.delivery = None
        self.sequence = 0

    def consume(self, event):
        self.delivery = self.sender(delivery_context=self.context.to_delivery_context(), text="",
            stream_event={**event, "delivery_sequence": self.sequence}, prior_delivery=self.delivery)
        self.sequence += 1
        # Every event reconstructs from serializable checkpoint data.
        self.delivery = json.loads(json.dumps(self.delivery))
        return self.delivery

    def finish(self, text):
        self.delivery = self.sender(delivery_context=self.context.to_delivery_context(), text=text,
                                    prior_delivery=self.delivery)
        return self.delivery

    def bodies(self):
        return ["".join(segment["data"]["text"] for segment in call[2]["json"]["message"]
                        if segment["type"] == "text") for call in self.http.calls]

    def character_turn(self, events, text, *, frame=None):
        class Engine:
            def process_turn_stream(self, payload):
                yield from events
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": frame if frame is not None else
                       {"speech": text, "tool_events": []}}
        return _process_qq_turn_streaming(engine=Engine(), qq_gateway=self.gateway,
            context=self.context, turn_payload={"message": "test"}, config_module=self.config)

    def test_unknown_survives_state_only_events_and_repeated_final_without_resend(self):
        self.http.responses = [requests.ReadTimeout("private connection detail"), ack()]
        first = self.consume({"type": "speech_segment", "text": "结果已生成。"})
        self.assertFalse(first["ok"])
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(first["reason"], "timeout")
        self.assertEqual(first["stream"]["streamed"], [])
        self.assertEqual(first["stream"]["deferred"], [])
        receipt = first["stream"]["results"][0]
        self.assertEqual(receipt, {"ok": False, "status": "unknown", "reason": "timeout",
                                  "text": "结果已生成。", "message_id": ""})
        for event in ({"type": "assistant_stage_decision", "has_tool_call": False},
                      {"type": "final", "payload": {}}, {"type": "turn_stopped"}):
            result = self.consume(event)
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "unknown")
        for _ in range(2):
            result = self.finish("结果已生成。")
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "unknown")
        self.assertEqual(self.bodies(), ["结果已生成"])

    def test_mixed_attempts_retry_only_failed_and_new_text_keep_unknown(self):
        self.http.responses = [requests.ReadTimeout(), requests.ConnectTimeout(), ack(), ack(), ack()]
        for text in ("未知结果。", "明确失败。", "已经送达。"):
            self.consume({"type": "speech_segment", "text": text})
        self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        for _ in range(2):
            result = self.finish("未知结果。明确失败。已经送达。新的尾句。")
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["reason"], "timeout")
        self.assertEqual(self.bodies(), ["未知结果", "明确失败", "已经送达", "明确失败", "新的尾句"])

    def test_known_connect_failure_retries_once_and_sent_does_not_retry(self):
        self.http.responses = [requests.ConnectTimeout(), ack()]
        first = self.consume({"type": "speech_segment", "text": "明确未发送。"})
        self.assertEqual(first["stream"]["results"][0]["status"], "failed")
        self.assertEqual(first["stream"]["deferred"], ["明确未发送。"])
        self.assertTrue(self.finish("明确未发送。")["ok"])
        self.assertTrue(self.finish("明确未发送。")["ok"])
        self.assertEqual(self.bodies(), ["明确未发送", "明确未发送"])

    def test_unknown_recovery_replay_and_intentional_repeat_keep_occurrences(self):
        self.http.responses = [requests.ReadTimeout(), ack()]
        self.consume({"type": "speech_segment", "text": "收到。"})
        self.consume({"type": "speech_reset"})
        self.consume({"type": "speech_segment", "text": "收到！"})
        self.consume({"type": "speech_segment", "text": "收到。"})
        self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        result = self.finish("收到。收到！收到。")
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["ok"])
        self.assertEqual(self.bodies(), ["收到", "收到"])
        self.assertEqual(len(result["stream"]["results"]), 2)
        self.assertEqual(len(result["stream"]["streamed"]), 1)

    def test_execution_unknown_receipt_remains_unresolved_after_snapshot(self):
        with patch.object(self.gateway, "_call_and_track_outbound", return_value={
                "ok": False, "status": "execution_unknown", "reason": "fixture_unknown"}) as transport:
            self.consume({"type": "speech_segment", "text": "待核实。"})
            self.consume({"type": "assistant_stage_decision", "has_tool_call": False})
            result = self.finish("待核实。")
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["stream"]["results"][0]["status"], "execution_unknown")

    def test_same_body_unknown_and_failed_retry_only_the_failed_occurrence(self):
        for errors in ((requests.ReadTimeout(), requests.ConnectTimeout()),
                       (requests.ConnectTimeout(), requests.ReadTimeout())):
            with self.subTest(errors=errors):
                self.delivery = None
                self.http.calls.clear()
                self.http.responses = [*errors, ack()]
                for _ in range(2):
                    self.consume({"type": "speech_segment", "text": "收到。"})
                for _ in range(2):
                    result = self.finish("收到。收到。")
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["status"], "partial")
                self.assertEqual(self.bodies(), ["收到", "收到", "收到"])

    def test_character_unknown_is_not_success_or_automatically_resent(self):
        self.http.responses = [requests.ReadTimeout(), ack()]
        result = self.character_turn([{"type": "speech_segment", "text": "唯一正文。"}], "唯一正文。")
        self.assertEqual(self.bodies(), ["唯一正文"])
        self.assertFalse(result["send_result"]["ok"])
        self.assertFalse(result["send_result"]["text_result"]["ok"])
        self.assertEqual(result["send_result"]["results"][0]["status"], "unknown")
        self.assertEqual(result["send_result"]["count"], 1)
        self.assertEqual(result["delivery_summary"]["text_sent_count"], 0)
        self.assertFalse(result["delivery_summary"]["all_succeeded"])
        self.assertEqual(result["final_failure_notice_result"]["reason"], "text_delivery_unresolved")

    def test_character_final_only_unknown_does_not_prompt_user_to_repeat(self):
        self.http.responses = [requests.ReadTimeout(), ack()]
        result = self.character_turn([], "最终正文。")
        self.assertEqual(self.bodies(), ["最终正文"])
        self.assertFalse(result["send_result"]["ok"])
        self.assertEqual(result["final_failure_notice_result"]["reason"], "text_delivery_unresolved")

    def test_real_provider_failure_still_notifies_after_unknown_stream(self):
        self.http.responses = [requests.ReadTimeout(), ack()]
        frame = {"speech": "模型响应超时，请稍后再试。", "tool_events": [],
                 "_transient_final_failure": True, "_emotion_model_authored": False,
                 "_service_failure": {"reason": "provider_timeout"}}
        result = self.character_turn([{"type": "speech_segment", "text": "过程正文。"}], "", frame=frame)
        self.assertEqual(self.bodies(), ["过程正文", "模型响应超时，请稍后再试"])
        self.assertFalse(result["send_result"]["ok"])
        self.assertEqual(result["model_status"], "failed")
        self.assertTrue(result["send_result"]["failure_notice_sent"])

    def test_character_unknown_with_new_tail_is_partial_delivery(self):
        self.http.responses = [requests.ReadTimeout(), ack()]
        result = self.character_turn([{"type": "speech_segment", "text": "未知正文。"}], "未知正文。新尾句。")
        self.assertEqual(self.bodies(), ["未知正文", "新尾句"])
        self.assertFalse(result["send_result"]["ok"])
        self.assertEqual(result["send_result"]["count"], 2)
        self.assertEqual(result["delivery_summary"]["text_sent_count"], 1)
        self.assertTrue(result["delivery_summary"]["partial_delivery"])

    def test_character_known_failure_compensation_preserves_failed_attempt_but_succeeds(self):
        self.http.responses = [requests.ConnectTimeout(), ack()]
        result = self.character_turn([{"type": "speech_segment", "text": "重试正文。"}], "重试正文。")
        self.assertEqual(self.bodies(), ["重试正文", "重试正文"])
        self.assertTrue(result["send_result"]["ok"])
        self.assertTrue(result["send_result"]["text_result"]["ok"])
        self.assertEqual(result["send_result"]["results"][0]["status"], "failed")
        self.assertEqual(result["delivery_summary"]["text_sent_count"], 1)
        self.assertTrue(result["delivery_summary"]["all_succeeded"])

    def test_character_compensated_failure_does_not_hide_unknown(self):
        self.http.responses = [requests.ConnectTimeout(), requests.ReadTimeout(), ack()]
        result = self.character_turn([
            {"type": "speech_segment", "text": "明确失败。"},
            {"type": "speech_segment", "text": "未决正文。"}], "明确失败。未决正文。")
        self.assertEqual(self.bodies(), ["明确失败", "未决正文", "明确失败"])
        self.assertFalse(result["send_result"]["ok"])
        self.assertFalse(result["send_result"]["text_result"]["ok"])
        self.assertEqual(result["send_result"]["results"][1]["status"], "unknown")
        self.assertTrue(result["delivery_summary"]["partial_delivery"])

    def test_character_partial_deferred_compensation_does_not_succeed(self):
        first, second = "甲" * 1000 + "。", "乙" * 1000 + "。"
        self.http.responses = [requests.ConnectTimeout(), requests.ConnectTimeout(), ack(), requests.ConnectTimeout()]
        result = self.character_turn([
            {"type": "speech_segment", "text": first},
            {"type": "speech_segment", "text": second}], first + second)
        self.assertEqual(self.bodies(), [first[:-1], second[:-1], first[:-1], second[:-1]])
        self.assertFalse(result["send_result"]["ok"])
        self.assertFalse(result["send_result"]["text_result"]["ok"])
        self.assertEqual(result["delivery_summary"]["text_sent_count"], 1)
        self.assertTrue(result["delivery_summary"]["partial_delivery"])

    def test_legacy_unidentifiable_failure_blocks_only_this_stream_final(self):
        for reason in ("", "timeout", "fixture_failure"):
            with self.subTest(reason=reason):
                self.delivery = {"stream": {"results": [{"ok": False, "reason": reason, "message_id": ""}],
                                            "deferred": ["旧正文。"]}}
                for _ in range(2):
                    result = self.finish("旧正文。新的尾句。")
                    self.assertEqual(result["status"], "unknown")
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["reason"], reason or "legacy_text_receipt_unresolved")
                self.assertEqual(self.http.calls, [])
        self.delivery = None  # A different run is not locked by old history.
        self.http.responses = [ack()]
        self.assertTrue(self.finish("新运行。")["ok"])
        self.assertEqual(self.bodies(), ["新运行"])

    def test_legacy_explicit_failed_or_local_unsent_still_compensates(self):
        for receipt in ({"ok": False, "status": "failed", "reason": "timeout"},
                        {"ok": False, "reason": "empty_target_or_message"}):
            with self.subTest(receipt=receipt):
                self.delivery = {"stream": {"results": [receipt], "deferred": ["旧正文。"]}}
                self.http.responses = [ack()]
                self.assertTrue(self.finish("旧正文。")["ok"])
                self.assertTrue(self.finish("旧正文。")["ok"])
        self.assertEqual(self.bodies(), ["旧正文", "旧正文"])

    def test_legacy_success_without_status_still_does_not_resend(self):
        self.delivery = {"stream": {"results": [{"ok": True, "reason": "", "message_id": "42"}],
                                    "streamed": ["已送达。"]}}
        self.assertTrue(self.finish("已送达。")["ok"])
        self.assertEqual(self.http.calls, [])

    def test_snapshot_does_not_persist_transport_parameters_or_credentials(self):
        with patch.object(self.gateway, "send_reply", return_value={"ok": False, "status": "unknown",
                "code": "timeout", "params": {"token": "fixture-secret"}, "http_status": 500}):
            stream = QQTextReplyStream(qq_gateway=self.gateway, context=self.context, config_module=self.config)
            stream.consume({"type": "speech_segment", "text": "未决正文。"})
        receipt = stream.snapshot()["results"][0]
        self.assertEqual(set(receipt), {"ok", "status", "reason", "text", "message_id"})
        self.assertNotIn("fixture-secret", json.dumps(stream.snapshot()))

    def test_job_checkpoint_reopen_and_terminal_dispatch_keep_unknown_without_resend(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "jobs.db"
            store = HostJobStore(path)
            engine = _Engine(store)
            runtime = build_subagent_runtime(engine=engine, store=store,
                background_tasks=_HoldingBackgroundTasks(), completion_publisher=None, completion_work=None,
                conversation_ref_issuer=lambda _: "parent-ref")
            engine.agent_reply_senders.register("qq", self.sender)
            owner = HostJobOwner(self.context.profile_user_id, self.context.session_id)
            started = runtime.submit(owner=owner, task="测试未知回执", working_directory=temp,
                conversation_ref="parent-ref", channel="qq_text",
                reply_delivery={"channel": "qq", "context": self.context.to_delivery_context()})
            self.assertTrue(started["ok"], started)
            self.http.responses = [requests.ReadTimeout(), ack()]
            progress = engine.publish_subagent_progress(agent_id=started["agent_id"], run_id=started["job_id"],
                owner=owner, event={"type": "progress", "text": "结果待核实。", "progress_id": "0", "delivery_sequence": 0})
            self.assertFalse(progress["delivery_ok"])
            reopened = HostJobStore(path)
            engine.host_subagent_jobs.store = reopened
            engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(
                engine=engine, qq_gateway=self.gateway, config_module=self.config))
            checkpoint = reopened.get(started["job_id"], owner=owner).checkpoint["agent_reply_delivery"]
            self.assertEqual(checkpoint["stream"]["results"][0]["status"], "unknown")
            self.assertEqual(checkpoint["stream"]["results"][0]["text"], "结果待核实。")
            claim = reopened.claim(started["job_id"], worker_id="test")
            done = reopened.succeed(started["job_id"], claim_token=claim["claim_token"],
                                     result={"reply_text": "结果待核实。"})
            self.assertTrue(done["ok"], done)
            for _ in range(2):
                job = reopened.get(started["job_id"], owner=owner)
                result = asyncio.run(_dispatch_host_job_completion(engine, None, job))
                self.assertFalse(result.ok)
                receipt = reopened.get(started["job_id"], owner=owner).delivery_receipt
                self.assertEqual(receipt["delivery_status"], "unknown")
                self.assertEqual(receipt["reason"], "timeout")
            self.assertEqual(self.bodies(), ["结果待核实"])


if __name__ == "__main__":
    unittest.main()
