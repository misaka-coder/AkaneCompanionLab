"""Real transport facts, not planned replies or aggregate success, govern delivery."""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.channels.qq.delivery.outcomes import successful_send_count, summarize_qq_delivery
from companion_v01.channels.qq.delivery.messages import QQMessageDelivery
from companion_v01.channels.qq.turns.attention import QQGroupAttentionRuntime
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.channels.qq.turns.runner import QQTurnRunner
from companion_v01.channels.qq.inbound.router import QQInboundEventHandler
from tests.test_qq_voice_delivery import FakeQQGateway


class OutcomeGateway(FakeQQGateway):
    def add_delivery_note(self, *_args):
        pass

    def send_voice(self, _context, **_kwargs):
        self.voice_sends.append("voice")
        return {"ok": True}


class QQDeliveryOutcomeTests(unittest.TestCase):
    def deliver(self, *, mode="text", stream=False, gateway=None, frame=None):
        frame = frame if frame is not None else {"speech": "正文。", "emotion": "happy", "tool_events": []}

        class Engine:
            def process_turn_stream(self, _payload):
                if stream:
                    yield {"type": "speech_segment", "text": frame["speech"]}
                    yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": frame}

        return _process_qq_turn_streaming(
            engine=Engine(), qq_gateway=gateway or OutcomeGateway(),
            context=SimpleNamespace(session_id="qq_group_shared_test", profile_user_id="qq_group_shared_test",
                                    reply_mode=mode, is_group=True, group_id=1),
            turn_payload={"message": "test"},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=stream),
        )

    def test_counts_only_successful_leaves_in_partial_batches(self):
        receipt = {"ok": False, "status": "partial", "count": 3, "results": [
            {"ok": False}, {"ok": True},
            {"ok": False, "voice_result": {"ok": True}, "file_result": {"ok": False}},
        ]}
        self.assertEqual(successful_send_count(receipt), 2)
        for receipt in ({"ok": True, "count": 0, "results": []},
                        {"ok": True, "status": "skipped"}, {"ok": False, "count": 10}):
            self.assertEqual(successful_send_count(receipt), 0)

    def test_voice_failure_does_not_suppress_emotion_after_successful_text(self):
        for stream in (False, True):
            for reason in ("voice_synthesis_failed", "tts_irodori_connection_failed"):
                with self.subTest(stream=stream, reason=reason), patch(
                    "companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                    return_value={"ok": False, "reason": reason},
                ):
                    gateway = OutcomeGateway()
                    result = self.deliver(mode="both", stream=stream, gateway=gateway)
                    self.assertEqual(gateway.emotion_sends, ["happy"])
                    self.assertFalse(result["send_result"]["ok"])
                    self.assertEqual(result["send_result"]["delivery"]["voice_reason"], reason)
                    self.assertEqual(result["delivery_summary"]["text_sent_count"], 1)
                    self.assertTrue(result["delivery_summary"]["partial_delivery"])
                    self.assertEqual(len(gateway.text_sends), 1)

    def test_failed_text_is_not_visible_even_when_planned_messages_exist(self):
        class FailedGateway(OutcomeGateway):
            def send_replies(self, _context, messages):
                return {"ok": False, "count": len(messages), "results": [{"ok": False} for _ in messages]}

            def send_reply(self, *_args):
                return {"ok": False}

        for stream in (False, True):
            with self.subTest(stream=stream):
                gateway = FailedGateway()
                result = self.deliver(gateway=gateway, stream=stream)
                self.assertFalse(result["delivery_summary"]["any_delivered"])
                self.assertFalse(result["reply_messages"])
                self.assertFalse(gateway.emotion_sends)
                self.assertFalse(QQGroupAttentionRuntime.has_visible_delivery(None, result))

    def test_successful_host_notice_does_not_qualify_as_model_reply(self):
        class FailedBodyGateway(OutcomeGateway):
            def send_replies(self, _context, messages):
                return {"ok": False, "count": len(messages), "results": [{"ok": False} for _ in messages]}

        gateway = FailedBodyGateway()
        result = self.deliver(gateway=gateway)
        self.assertTrue(result["delivery_summary"]["any_delivered"])
        self.assertFalse(result["delivery_summary"]["reply_delivered"])
        self.assertEqual(result["delivery_summary"]["notice_sent_count"], 1)
        self.assertFalse(gateway.emotion_sends)
        self.assertFalse(QQGroupAttentionRuntime.has_visible_delivery(None, result))

    def test_partial_text_success_keeps_only_delivered_messages(self):
        class PartialGateway(OutcomeGateway):
            def send_replies(self, _context, messages):
                self.text_sends.append(messages)
                return {"ok": False, "count": 2, "results": [{"ok": True}, {"ok": False}]}

        gateway = PartialGateway()
        result = self.deliver(gateway=gateway, frame={"speech_segments": ["第一句", "第二句"], "emotion": "happy"})
        self.assertEqual(result["reply_messages"], ["第一句"])
        self.assertEqual(gateway.emotion_sends, ["happy"])
        self.assertTrue(result["delivery_summary"]["partial_delivery"])
        self.assertTrue(QQGroupAttentionRuntime.has_visible_delivery(None, result))

    def test_voice_only_success_is_visible_without_text_or_incomplete_notice(self):
        with patch("companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                   return_value={"ok": True, "path": "unused"}):
            gateway = OutcomeGateway()
            result = self.deliver(mode="voice", gateway=gateway)
        self.assertFalse(gateway.text_sends)
        self.assertEqual(gateway.emotion_sends, ["happy"])
        self.assertEqual(result["delivery_summary"]["voice_sent_count"], 1)
        self.assertTrue(QQGroupAttentionRuntime.has_visible_delivery(None, result))

    def test_partial_file_delivery_is_visible_and_all_failed_files_are_not(self):
        for ok in (False, True):
            class FileGateway(OutcomeGateway):
                def send_generated_files(self, *_args):
                    return {"ok": False, "status": "partial" if ok else "failed", "count": 2,
                            "results": [{"ok": ok}, {"ok": False}]}

                def send_reply(self, *_args):
                    return {"ok": False}

            gateway = FileGateway()
            result = self.deliver(gateway=gateway, frame={"speech": "", "emotion": "happy"})
            with self.subTest(ok=ok):
                self.assertEqual(result["delivery_summary"]["file_sent_count"], int(ok))
                self.assertEqual(bool(gateway.emotion_sends), ok)
                self.assertEqual(QQGroupAttentionRuntime.has_visible_delivery(None, result), ok)

    def test_nested_audio_success_survives_another_artifact_resolution_failure(self):
        class FileGateway(OutcomeGateway):
            def send_generated_files(self, context, _events):
                return QQMessageDelivery(gateway=self)._send_generated_file_targets(context, [
                    {"delivery_mode": "both", "is_audio": True, "path": "unused.wav"},
                ])

            def send_file(self, *_args, **_kwargs):
                return {"ok": False, "status": "failed"}

        gateway = FileGateway()
        with patch("companion_v01.channels.qq.turns.streaming._hydrate_plugin_managed_artifact_events",
                   return_value=([], [{"ok": False, "reason": "managed_artifact_unavailable"}])):
            result = self.deliver(gateway=gateway, frame={"speech": "", "emotion": "happy"})
        self.assertEqual(result["file_send_result"]["status"], "partial")
        self.assertEqual(result["delivery_summary"]["file_sent_count"], 1)
        self.assertEqual(gateway.emotion_sends, ["happy"])
        self.assertTrue(QQGroupAttentionRuntime.has_visible_delivery(None, result))
        self.assertEqual(result["final_failure_notice_result"]["status"], "skipped")
        # A failed aggregate can still contain an authenticated successful leaf.
        failed_aggregate = {**result["file_send_result"], "status": "failed"}
        self.assertEqual(successful_send_count(failed_aggregate), 1)

    def test_stopped_turn_keeps_already_delivered_stream_text(self):
        gateway = OutcomeGateway()
        result = self.deliver(stream=True, gateway=gateway,
                              frame={"speech": "已经发出。", "_turn_stopped": True, "emotion": "happy"})
        self.assertEqual(result["delivery_summary"]["text_sent_count"], 1)
        self.assertTrue(result["delivery_summary"]["reply_delivered"])
        self.assertFalse(gateway.emotion_sends)

    def test_silence_host_authored_and_incomplete_frames_do_not_send_emotion(self):
        for flag in ("_deliberate_silence", "_transient_final_failure", "_turn_stopped", "host_authored"):
            frame = {"speech": "正文", "emotion": "happy", flag: True}
            if flag == "host_authored":
                frame["_emotion_model_authored"] = False
            gateway = OutcomeGateway()
            self.deliver(frame=frame, gateway=gateway)
            self.assertFalse(gateway.emotion_sends, flag)

    def test_planned_text_and_artifact_markers_never_imply_delivery(self):
        result = {"reply_messages": ["not sent"], "send_result": {"ok": True},
                  "frame": {"tool_events": [{"type": "file_ready", "send_to_user": True}]}}
        self.assertFalse(summarize_qq_delivery(result)["any_delivered"])
        self.assertFalse(QQGroupAttentionRuntime.has_visible_delivery(None, result))

    def test_logging_reports_text_delivery_and_voice_failure_separately(self):
        gateway = OutcomeGateway()
        with patch("companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                   return_value={"ok": False, "reason": "tts_irodori_connection_failed"}):
            result = self.deliver(mode="both", gateway=gateway)
        handler = SimpleNamespace(runtime_metrics=Mock(), log_event=Mock())
        response = QQInboundEventHandler._completed_event_response(
            handler, context=SimpleNamespace(session_id="test", profile_user_id="test", character_pack_id="",
                                              reason="group_mention", attachments=[]),
            started_at=time.perf_counter(), turn_result=result, reply_messages=result["reply_messages"],
            send_result=result["send_result"], emotion_mface_result=result["emotion_mface_result"],
            emotion_image_result=result["emotion_image_result"], file_send_result=result["file_send_result"],
            final_failure_notice_result=result["final_failure_notice_result"], attachments_registered=[], turn_timing={},
        )
        log = handler.log_event.call_args.kwargs
        self.assertTrue(log["sent"])
        self.assertTrue(log["partial_delivery"])
        self.assertFalse(log["voice_sent"])
        self.assertEqual(json.loads(response.body)["sent_count"], 1)
        self.assertEqual(json.loads(response.body)["status"], "send_failed")

    def test_stop_acknowledgements_keep_confirmed_failed_and_unknown_delivery_facts(self):
        context = SimpleNamespace(
            profile_user_id="profile", session_id="session", user_id=1,
            clean_message="/停止", dialogue_target=None,
        )
        for control in (
            {"ok": True, "status": "requested"},
            {"ok": False, "status": "finalizing"},
            {"ok": False, "status": "busy_other_actor"},
            {"ok": False, "status": "idle"},
        ):
            for receipt, expected in (
                ({"ok": True, "status": "ok", "data": {"message_id": 1}}, 1),
                ({"ok": False, "status": "failed", "reason": "transport_error"}, 0),
                ({"ok": False, "status": "unknown", "reason": "timeout"}, 0),
            ):
                with self.subTest(control=control["status"], receipt=receipt["status"]):
                    gateway = SimpleNamespace(master_qq="1", send_reply=Mock(return_value=receipt))
                    runner = QQTurnRunner(
                        engine=object(), config_module=object(), qq_gateway=gateway,
                        log_event=Mock(), turn_coordinator=SimpleNamespace(request_stop=Mock(return_value=control)),
                        tts_client=None, settings=None, plugin_conversation_ref_issuer=None,
                        plugin_inputs=None, plugin_turn_router=None, attention=None,
                        session_queue=None, stream_processor=None,
                    )
                    result = asyncio.run(runner._run_admitted(
                        context=context, event={}, turn_payload={"message": "/停止"},
                    ))
                    summary = summarize_qq_delivery(result)
                    self.assertEqual(summary["text_sent_count"], expected)
                    self.assertEqual(summary["any_delivered"], bool(expected))
                    self.assertEqual(summary["all_succeeded"], receipt["ok"])
                    self.assertEqual(result["send_result"]["text_result"], receipt)
                    gateway.send_reply.assert_called_once()


if __name__ == "__main__":
    unittest.main()
