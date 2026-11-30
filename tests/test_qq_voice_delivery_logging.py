from __future__ import annotations

import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from companion_v01.channels.qq.inbound.router import QQInboundEventHandler


class QQVoiceDeliveryLoggingTests(unittest.TestCase):
    def _complete(self, *, voice_ok, voice_count, voice_reason):
        handler = SimpleNamespace(runtime_metrics=Mock(), log_event=Mock())
        send_result = {
            "ok": voice_ok,
            "results": [{"ok": True}],
            "delivery": {"reply_mode": "both", "voice_enabled": True, "voice_reason": voice_reason},
            "voice_result": {"ok": voice_ok, "count": voice_count},
        }
        response = QQInboundEventHandler._completed_event_response(
            handler,
            context=SimpleNamespace(session_id="qq_group_shared_1108", profile_user_id="qq_group_shared_1108",
                                    character_pack_id="cecilia", reason="group_mention", attachments=[]),
            started_at=time.perf_counter(), turn_result={"model_status": "completed"},
            reply_messages=["测试。"], send_result=send_result,
            emotion_mface_result={}, emotion_image_result={}, file_send_result={},
            final_failure_notice_result={}, attachments_registered=[], turn_timing={},
        )
        return handler, json.loads(response.body), handler.log_event.call_args.kwargs

    def test_voice_approval_failure_is_visible_in_structured_log(self):
        handler, response, log = self._complete(
            voice_ok=False, voice_count=0, voice_reason="capability_approval_required")
        self.assertEqual(response["status"], "send_failed")
        self.assertFalse(log["sent"])
        self.assertEqual(log["reply_mode"], "both")
        self.assertTrue(log["voice_enabled"])
        self.assertFalse(log["voice_sent"])
        self.assertEqual(log["voice_reason"], "capability_approval_required")
        self.assertEqual(log["model_status"], "completed")
        self.assertFalse(handler.runtime_metrics.observe_request.call_args.kwargs["ok"])

    def test_successful_voice_requires_a_real_send_count(self):
        for count in (0, 1):
            with self.subTest(count=count):
                _, response, log = self._complete(voice_ok=True, voice_count=count, voice_reason="")
                self.assertEqual(response["status"], "ok")
                self.assertEqual(log["voice_sent"], count > 0)
                self.assertEqual(log["voice_reason"], "")

    def test_voice_log_does_not_expose_provider_error_details(self):
        for reason in ("provider failure at C:\\private\\voice.wav", "https://private.test/?key=secret", "x" * 121):
            with self.subTest(reason=reason):
                _, _, log = self._complete(voice_ok=False, voice_count=0, voice_reason=reason)
                self.assertEqual(log["voice_reason"], "voice_delivery_failed")


if __name__ == "__main__":
    unittest.main()
