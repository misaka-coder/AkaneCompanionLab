"""The QQ vision follow-up carries the same image notice as the direct turn.

model_runtime/requests/images.py reports every normalization loss and every
left-out picture through one ``notice`` string. The direct-attachment turn
forwards it; the deferred vision follow-up used to drop it, which left the model
believing it had seen pictures that were resized, re-encoded or never sent.
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from companion_v01.channels.qq.turns.followups import QQFollowupRuntime

NOTICE = "【图片加载】已送入模型 1 张（img_001）。未送入 1 张（img_002：单图超出输出体积上限）。"


class _Engine:
    def __init__(self, native_result: dict) -> None:
        self.native_result = native_result
        self.prepare_calls: list[dict] = []

    def wait_for_qq_attachments_settled(self, **_kwargs):
        return {
            "ready": ["attach_1"],
            "pending": [],
            "failed": [],
            "kinds_by_id": {"attach_1": "image"},
        }

    def prepare_qq_native_image_inputs(self, **kwargs):
        self.prepare_calls.append(kwargs)
        return self.native_result


class _Gateway:
    def send_reply(self, *_args, **_kwargs):
        return {"ok": True, "results": []}


class VisionFollowupNoticeTests(unittest.TestCase):
    def _run(self, native_result: dict) -> dict:
        captured: dict = {}

        def prepare_payload(**kwargs):
            captured["extra_context_note"] = kwargs.get("extra_context_note", "")
            return {"message": "m"}

        async def run_turn(**_kwargs):
            return {"send_result": {"ok": True, "results": []}}

        runtime = QQFollowupRuntime(
            engine=_Engine(native_result),
            config_module=SimpleNamespace(QQ_ATTACHMENT_READY_WAIT_SECONDS=0.01, VISION_REQUEST_TIMEOUT=1.0),
            qq_gateway=_Gateway(),
            logger=SimpleNamespace(error=lambda *_a, **_k: None, exception=lambda *_a, **_k: None),
            log_event=lambda *_a, **_k: None,
            prepare_payload=prepare_payload,
            run_turn=run_turn,
        )
        context = SimpleNamespace(
            profile_user_id="p1",
            session_id="s1",
            user_id=1,
            clean_message="",
            sender_label="",
            attachments=[{"attachment_id": "attach_1", "kind": "image"}],
            chat_model_override="",
        )
        asyncio.run(
            runtime.vision_followup(
                context=context,
                event={"time": 1712400000, "message_id": "m1"},
                attachment_ids=["attach_1"],
                attachments_registered=[{"attachment_id": "attach_1", "kind": "image"}],
            )
        )
        return captured

    def test_native_notice_reaches_the_followup_context(self) -> None:
        captured = self._run(
            {
                "ok": True,
                "status": "partial",
                "images": [
                    {
                        "attachment_id": "attach_1",
                        "attachment_handle": "img_001",
                        "media_type": "image/webp",
                        "data_url": "data:image/webp;base64,c2FtcGxl",
                    }
                ],
                "skipped": [{"attachment_handle": "img_002", "reason": "image_size_limit"}],
                "notice": NOTICE,
            }
        )
        note = captured["extra_context_note"]
        self.assertIn("【本轮 QQ 图片内容】", note)
        self.assertIn(NOTICE, note)

    def test_followup_without_a_notice_is_unchanged(self) -> None:
        captured = self._run({"ok": True, "status": "ready", "images": [], "skipped": []})
        note = captured["extra_context_note"]
        self.assertIn("【本轮 QQ 图片内容】", note)
        self.assertNotIn("【图片加载】", note)


if __name__ == "__main__":
    unittest.main()
