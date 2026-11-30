"""Entry-level contracts for the QQ turn's file/artifact delivery stage.

Covers the two blocks that moved out of _process_qq_turn_streaming: one
physical artifact is sent once with its strongest delivery state, and a partial
file delivery still reports itself to the user.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming

from tests.test_qq_voice_delivery import FakeQQGateway


class _FileGateway(FakeQQGateway):
    def __init__(self, file_result):
        super().__init__()
        self.file_result = dict(file_result)
        self.file_calls: list[list[dict]] = []
        self.delivery_notes: list[tuple[str, str]] = []

    def send_generated_files(self, context, tool_events):
        self.file_calls.append([dict(event) for event in tool_events])
        return dict(self.file_result)

    def add_delivery_note(self, session_id, note):
        self.delivery_notes.append((session_id, note))
        return {"ok": True}


def _context():
    return SimpleNamespace(
        session_id="qq_group_shared_1",
        profile_user_id="owner",
        character_pack_id="",
        reply_mode="text",
    )


class QQTurnFileDeliveryStageTests(unittest.TestCase):
    def test_one_artifact_is_sent_once_with_its_strongest_delivery_state(self):
        receipt = {
            "type": "generated_file_ready",
            "send_to_user": False,
            "generated_file": {"generated_id": "gen_7", "name": "报告.md"},
        }
        handoff = {
            "type": "generated_file_ready",
            "send_to_user": True,
            "generated_file": {"generated_id": "gen_7", "name": "报告.md"},
        }
        gateway = _FileGateway({"ok": True, "count": 1, "results": [{"ok": True}]})

        class Engine:
            def process_turn_stream(self, payload):
                yield {"type": "generated_file_ready", "send_to_user": False,
                       "generated_file": dict(receipt["generated_file"])}
                yield {"type": "final_ui", "payload": {
                    "speech": "报告写好了。",
                    "_emotion_model_authored": False,
                    "tool_events": [handoff],
                }}

        _process_qq_turn_streaming(
            engine=Engine(),
            qq_gateway=gateway,
            context=_context(),
            turn_payload={"message": "写报告"},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True),
        )

        self.assertEqual(len(gateway.file_calls), 1)
        self.assertEqual(len(gateway.file_calls[0]), 1)
        self.assertTrue(gateway.file_calls[0][0]["send_to_user"])

    def test_a_partial_file_delivery_is_reported_to_the_user(self):
        gateway = _FileGateway({
            "ok": False,
            "status": "partial",
            "count": 2,
            "results": [{"ok": True}, {"ok": False}],
        })

        class Engine:
            def process_turn_stream(self, payload):
                yield {"type": "final_ui", "payload": {
                    "speech": "文件做好了。",
                    "_emotion_model_authored": False,
                    "tool_events": [
                        {"type": "generated_file_ready", "send_to_user": True,
                         "generated_file": {"generated_id": "gen_8", "absolute_path": "C:/tmp/a.md"}},
                    ],
                }}

        result = _process_qq_turn_streaming(
            engine=Engine(),
            qq_gateway=gateway,
            context=_context(),
            turn_payload={"message": "导出"},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True),
        )

        self.assertEqual(
            gateway.text_sends[-1],
            ["这次只有一部分音频/文件发送成功，完整生成结果仍保留在工作台，可以稍后补发。"],
        )
        self.assertEqual(result["file_delivery_feedback_result"]["status"], "partial_notice_sent")
        self.assertEqual(gateway.delivery_notes[-1][0], "qq_group_shared_1")


if __name__ == "__main__":
    unittest.main()
