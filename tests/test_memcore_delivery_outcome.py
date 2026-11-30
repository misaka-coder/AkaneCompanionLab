import unittest
from types import SimpleNamespace

from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from tests.test_qq_voice_delivery import FakeQQGateway


class MemcoreDeliveryOutcomeTests(unittest.TestCase):
    def deliver(self, frame, gateway=None, *, stream=True, turn_kind=""):
        class Engine:
            def process_turn_stream(self, _payload):
                if stream:
                    yield {"type": "final_ui", "payload": frame}

            def process_turn(self, _payload):
                return frame
        return _process_qq_turn_streaming(engine=Engine(), qq_gateway=gateway or FakeQQGateway(),
            context=SimpleNamespace(session_id="private", profile_user_id="owner", character_pack_id="", reply_mode="text"),
            turn_payload={"message": "test", "turn_kind": turn_kind}, config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True))

    def test_unavailable_image_route_keeps_its_host_notice_without_claiming_model_success(self):
        from companion_v01.agent.generation.failures import GenerationInputFailureMixin

        frame = GenerationInputFailureMixin._multimodal_unavailable_output("fixture_image_route_missing")
        for stream in (True, False):
            with self.subTest(stream=stream):
                gateway = FakeQQGateway()
                result = self.deliver(frame, gateway, stream=stream)
                self.assertEqual(gateway.text_sends, [[frame["speech"]]])
                self.assertEqual(result["reply_messages"], [frame["speech"]])
                self.assertNotIn("fixture_image_route_missing", gateway.text_sends[0][0])
                self.assertFalse(result["send_result"]["ok"])
                self.assertTrue(result["send_result"]["failure_notice_sent"])
                self.assertTrue(result["send_result"]["transport_ok"])
                self.assertEqual(result["model_status"], "failed")
                self.assertFalse(gateway.emotion_sends)

    def test_provider_timeout_tells_the_user_the_model_timed_out(self):
        from companion_v01.agent.generation.failures import GenerationFailureMixin

        frame = GenerationFailureMixin._final_service_failure_output(reason="provider_timeout")
        for stream in (True, False):
            with self.subTest(stream=stream):
                gateway = FakeQQGateway()
                result = self.deliver(frame, gateway, stream=stream)
                self.assertEqual(gateway.text_sends, [[frame["speech"]]])
                self.assertEqual(result["reply_messages"], [frame["speech"]])
                self.assertIn("模型响应超时", gateway.text_sends[0][0])
                self.assertNotIn("可交付的文字结果", gateway.text_sends[0][0])
                self.assertNotIn("provider_timeout", gateway.text_sends[0][0])
                self.assertFalse(result["send_result"]["ok"])
                self.assertTrue(result["send_result"]["failure_notice_sent"])
                self.assertEqual(result["model_status"], "failed")
                self.assertFalse(gateway.emotion_sends)

    def test_plugin_event_timeout_keeps_the_existing_silent_failure_path(self):
        from companion_v01.agent.generation.failures import GenerationFailureMixin

        frame = GenerationFailureMixin._final_service_failure_output(reason="provider_timeout")
        for stream in (True, False):
            with self.subTest(stream=stream):
                gateway = FakeQQGateway()
                result = self.deliver(frame, gateway, stream=stream, turn_kind="plugin_event")
                self.assertFalse(gateway.text_sends)
                self.assertEqual(result["final_failure_notice_result"]["status"], "skipped")
                self.assertEqual(result["model_status"], "failed")

    def test_other_host_service_failures_keep_the_generic_notice(self):
        from companion_v01.agent.generation.failures import GenerationFailureMixin

        for reason in ("provider_unreachable", "provider_rate_limited", "provider_native_tools_unsupported"):
            with self.subTest(reason=reason):
                gateway = FakeQQGateway()
                result = self.deliver(
                    GenerationFailureMixin._final_service_failure_output(reason=reason), gateway
                )
                self.assertEqual(len(gateway.text_sends), 1)
                self.assertIn("没有形成可交付的文字结果", gateway.text_sends[0][0])
                self.assertEqual(result["model_status"], "failed")

    def test_model_authored_frame_never_gets_its_speech_replaced(self):
        frame = {
            "speech": "model wrote this",
            "_transient_final_failure": True,
            "_emotion_model_authored": True,
            "_service_failure": {"status": "unavailable", "reason": "provider_timeout"},
        }
        gateway = FakeQQGateway()
        self.deliver(frame, gateway)
        self.assertIn("没有形成可交付的文字结果", gateway.text_sends[0][0])

    def test_plugin_image_route_failure_keeps_the_existing_silent_failure_path(self):
        from companion_v01.agent.generation.failures import GenerationInputFailureMixin

        frame = GenerationInputFailureMixin._multimodal_unavailable_output()
        for stream in (True, False):
            with self.subTest(stream=stream):
                gateway = FakeQQGateway()
                result = self.deliver(frame, gateway, stream=stream, turn_kind="plugin_event")
                self.assertFalse(gateway.text_sends)
                self.assertEqual(result["final_failure_notice_result"]["status"], "skipped")
                self.assertEqual(result["model_status"], "failed")

    def test_failure_notice_is_not_successful_model_delivery_in_either_mode(self):
        for stream in (True, False):
            result = self.deliver({"speech": "host fallback", "_transient_final_failure": True}, stream=stream)
            self.assertTrue(result["final_failure_notice_result"]["ok"])
            self.assertFalse(result["send_result"]["ok"])
            self.assertTrue(result["send_result"]["failure_notice_sent"])
            self.assertTrue(result["send_result"]["transport_ok"])
            self.assertEqual(result["send_result"]["reason"], "model_turn_incomplete")
            self.assertEqual(result["model_status"], "failed")

    def test_failed_notice_keeps_failure_visible(self):
        class FailedGateway(FakeQQGateway):
            def send_reply(self, _context, _message):
                return {"ok": False, "reason": "transport_unavailable"}
        result = self.deliver({"_transient_final_failure": True}, FailedGateway())
        self.assertFalse(result["send_result"]["ok"])
        self.assertFalse(result["send_result"]["failure_notice_sent"])
        self.assertFalse(result["send_result"]["transport_ok"])
        self.assertEqual(result["final_failure_notice_result"]["reason"], "transport_unavailable")

    def test_persistence_failure_preserves_real_reply_but_not_overall_success(self):
        gateway = FakeQQGateway()
        result = self.deliver({"speech": "Real model response", "_memcore_failure": {
            "status": "failed", "reason": "input_turn_completion_failed"}}, gateway)
        self.assertEqual(gateway.text_sends, [["Real model response"]])
        self.assertFalse(result["send_result"]["ok"])
        self.assertTrue(result["send_result"]["transport_ok"])
        self.assertTrue(result["send_result"]["partial_delivery"])
        self.assertEqual(result["send_result"]["reason"], "reply_persistence_failed")
        self.assertEqual(result["model_status"], "completed")

    def test_completed_reply_remains_successful(self):
        result = self.deliver({"speech": "Real response"})
        self.assertTrue(result["send_result"]["ok"])
        self.assertEqual(result["model_status"], "completed")
        self.assertNotIn("failure_notice_sent", result["send_result"])

    def test_file_notices_report_actual_transport_and_do_not_claim_user_was_notified(self):
        for file_status in ("failed", "partial", "sent"):
            for notice_ok in (False, True):
                with self.subTest(file_status=file_status, notice_ok=notice_ok):
                    class Gateway(FakeQQGateway):
                        def __init__(self):
                            super().__init__()
                            self.notes = []

                        def send_generated_files(self, context, tool_events):
                            return {"ok": file_status == "sent", "status": file_status, "count": 1,
                                    "results": [{"ok": file_status == "sent"}]}

                        def send_reply(self, context, message):
                            return {"ok": notice_ok, "reason": "" if notice_ok else "transport_unavailable"}

                        def add_delivery_note(self, session_id, note):
                            self.notes.append(note)

                    gateway = Gateway()
                    result = self.deliver({"speech": ""}, gateway)
                    key = "final_reply_fallback_result" if file_status == "sent" else "file_delivery_feedback_result"
                    prefix = {"sent": "generated_result_notice", "partial": "partial_notice", "failed": "failure_notice"}[file_status]
                    self.assertEqual(result[key]["status"], prefix + ("_sent" if notice_ok else "_failed"))
                    self.assertEqual(result[key]["ok"], notice_ok)
                    if not notice_ok:
                        self.assertEqual(result[key]["reason"], "transport_unavailable")
                        self.assertNotIn("用户已收到通知", "".join(gateway.notes))
                    if file_status == "failed":
                        self.assertIn("失败提示已发送" if notice_ok else "失败提示也未发送成功", "".join(gateway.notes))


if __name__ == "__main__":
    unittest.main()
