"""Real scoped preparation and QQ audio transport; no external sends."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.tools.handlers.generated_media import SendFileToolHandler
from tests import test_workspace_artifact_handoff as fixtures


class AgentLeafDeliveryTests(unittest.TestCase):
    setUp = fixtures.WorkspaceArtifactHandoffTests.setUp

    def prepare(self):
        (self.project / "voice.wav").write_bytes(b"RIFF-audio-fixture")
        handler = SendFileToolHandler(generated_file_service=self.h.generated_service,
                                     project_workspace_service=self.service)
        result = handler.execute(call=handler.normalize_call({"type": "send_file", "path": "voice.wav"}),
                                 context=self.context)
        delivery = next(dict(event["file"]) for event in result.stream_events if event["type"] == "file_ready")
        self.qq = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id=self.context.profile_user_id, session_id=self.context.session_id)
        self.gateway = NapCatQQGateway()
        self.sender = build_qq_agent_reply_sender(qq_gateway=self.gateway,
            engine=SimpleNamespace(_get_generated_file_service=lambda: self.h.generated_service))
        return {**delivery, "delivery_mode": "both"}

    def send(self, item, prior=None):
        return self.sender(delivery_context=self.qq.to_delivery_context(), text="", deliveries=[item],
                           prior_delivery=prior)

    def test_both_retries_only_the_explicit_failed_leaf(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={"ok": True, "data": {"message_id": 7}}) as voice,
              patch.object(self.gateway, "send_file", side_effect=[
                  {"ok": False, "status": "failed", "reason": "fixture_rejected"},
                  {"ok": True, "data": {"message_id": 8}}]) as file):
            first = self.send(item)
            self.assertEqual(first["status"], "partial")
            self.assertEqual(first["reason"], "fixture_rejected")
            second = self.send(item, first)
            third = self.send(item, second)
        self.assertTrue(second["ok"], second)
        self.assertTrue(third["ok"], third)
        self.assertEqual((voice.call_count, file.call_count), (1, 2))
        leaf = second["file_receipts"][item["handle"]]["results"][0]
        self.assertEqual(leaf["voice_result"]["data"]["message_id"], 7)
        self.assertEqual(leaf["file_result"]["data"]["message_id"], 8)

    def test_unknown_leaf_is_preserved_while_explicit_failed_leaf_can_retry(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={
                  "ok": False, "status": "unknown", "code": "timeout", "reason": "timeout"}) as voice,
              patch.object(self.gateway, "send_file", side_effect=[
                  {"ok": False, "status": "failed", "reason": "fixture_rejected"}, {"ok": True}]) as file):
            first = self.send(item)
            second = self.send(item, first)
            self.send(item, second)
        self.assertFalse(second["ok"])
        self.assertEqual(second["status"], "partial")
        self.assertEqual((voice.call_count, file.call_count), (1, 2))
        self.assertEqual(second["file_receipts"][item["handle"]]["results"][0]["voice_result"]["status"], "unknown")

    def test_raised_transport_is_unknown_and_keeps_other_ack(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={"ok": True, "message_id": "v"}) as voice,
              patch.object(self.gateway, "send_file", side_effect=TimeoutError) as file):
            first = self.send(item)
            second = self.send(item, first)
        self.assertEqual(second["status"], "partial")
        self.assertEqual((voice.call_count, file.call_count), (1, 1))
        self.assertEqual(second["file_receipts"][item["handle"]]["results"][0]["voice_result"]["message_id"], "v")

    def test_sequential_modes_preserve_both_leaves_for_terminal_reentry(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={"ok": True, "message_id": "v"}) as voice,
              patch.object(self.gateway, "send_file", return_value={"ok": True, "message_id": "f"}) as file):
            first = self.send({**item, "delivery_mode": "file"})
            second = self.send({**item, "delivery_mode": "voice"}, first)
            final = self.send(item, second)
        self.assertTrue(final["ok"], final)
        self.assertEqual((voice.call_count, file.call_count), (1, 1))
        leaf = final["file_receipts"][item["handle"]]["results"][0]
        self.assertEqual(leaf["voice_result"]["message_id"], "v")
        self.assertEqual(leaf["file_result"]["message_id"], "f")

    def test_failed_flattened_legacy_both_receipt_is_not_blindly_replayed(self):
        item = self.prepare()
        old = {"file_receipts": {item["handle"]: {"ok": False, "results": [{"ok": False, "message_id": ""}]}}}
        with (patch.object(self.gateway, "send_voice") as voice, patch.object(self.gateway, "send_file") as file):
            result = self.send(item, old)
        self.assertFalse(result["ok"])
        self.assertEqual(result["file_receipts"][item["handle"]]["status"], "unknown")
        voice.assert_not_called()
        file.assert_not_called()

    def test_failed_voice_retry_does_not_repeat_successful_file(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", side_effect=[
                  {"ok": False, "status": "failed", "reason": "fixture_rejected"}, {"ok": True}]) as voice,
              patch.object(self.gateway, "send_file", return_value={"ok": True, "message_id": "f"}) as file):
            first = self.send(item)
            second = self.send(item, first)
        self.assertTrue(second["ok"], second)
        self.assertEqual((voice.call_count, file.call_count), (2, 1))

    def test_successful_legacy_receipt_does_not_prove_a_new_both_intent(self):
        item = self.prepare()
        old = {"file_receipts": {item["handle"]: {"ok": True, "results": [{"ok": True, "message_id": "old"}]}}}
        with (patch.object(self.gateway, "send_voice") as voice, patch.object(self.gateway, "send_file") as file):
            result = self.send(item, old)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["file_receipts"][item["handle"]]["status"], "unknown")
        self.assertEqual(result["file_receipts"][item["handle"]]["results"][0]["message_id"], "old")
        voice.assert_not_called()
        file.assert_not_called()

    def test_preparation_rejection_keeps_prior_success_and_unknown_leaves(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={"ok": True, "message_id": "v"}),
              patch.object(self.gateway, "send_file", return_value={"ok": False, "status": "unknown", "reason": "timeout"})):
            first = self.send(item)
        with (patch.object(self.h.generated_service, "send_file", return_value={"ok": False, "reason": "scope_denied"}),
              patch.object(self.gateway, "send_voice") as voice, patch.object(self.gateway, "send_file") as file):
            second = self.send(item, first)
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["reason"], "scope_denied")
        self.assertEqual(second["file_receipts"][item["handle"]]["results"], first["file_receipts"][item["handle"]]["results"])
        voice.assert_not_called()
        file.assert_not_called()

    def test_both_unknown_reentry_does_not_send_either_leaf(self):
        item = self.prepare()
        with (patch.object(self.gateway, "send_voice", return_value={"ok": False, "status": "unknown", "reason": "timeout"}) as voice,
              patch.object(self.gateway, "send_file", return_value={"ok": False, "status": "unknown", "reason": "timeout"}) as file):
            first = self.send(item)
            second = self.send(item, first)
        self.assertFalse(second["ok"])
        self.assertEqual((voice.call_count, file.call_count), (1, 1))

    def test_receipt_for_another_identity_does_not_mark_current_file_as_sent(self):
        item = self.prepare()
        prior = {"file_receipts": {item["handle"]: {"ok": False, "delivery_mode": "both", "results": [{
            "source_type": "generated", "source_id": "another-id", "delivery_mode": "both",
            "voice_result": {"ok": True}, "file_result": {"ok": True}}]}}}
        with (patch.object(self.gateway, "send_voice", return_value={"ok": True}) as voice,
              patch.object(self.gateway, "send_file", return_value={"ok": True}) as file):
            result = self.send(item, prior)
        self.assertTrue(result["ok"], result)
        self.assertEqual((voice.call_count, file.call_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
