"""Behavior locks for mention projection (R13) and the default reply mode (R12).

These exercise the real entry points instead of the shared helper: the
top-level addressing list, the quoted-message mentions, ``mentioned_actors``
and the merged-forward node mentions each keep their own output shape.
"""

from __future__ import annotations

import unittest

from companion_v01.channels.qq.validation import _safe_reply_mode
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.memcore_integration.lifecycle import MemcoreLifecycleMixin
from companion_v01.memcore_integration.support import MemcoreSupportMixin
from companion_v01.memcore_integration.writes.inputs import (
    MemcoreInputAssemblyMixin,
    _project_forward_references,
)


class _TimelineProjectionHost(MemcoreInputAssemblyMixin, MemcoreSupportMixin, MemcoreLifecycleMixin):
    """Minimal host that reaches the real timeline-input entry point."""

    _memcore_module = None


def _mention(actor_id: str, display_name: str = "", is_assistant: bool = False) -> dict[str, object]:
    return {"actor_id": actor_id, "display_name": display_name, "is_assistant": is_assistant}


class MentionProjectionTests(unittest.TestCase):
    def test_top_level_addressing_mentions_keep_duplicates_and_the_assistant_flag(self) -> None:
        normalized = AkaneMemoryEngine._normalize_message_addressing(
            {
                "message_addressing": {
                    "mode": "current_request",
                    "addressed_to_assistant": False,
                    "mentions": [
                        _mention("qq:1", "阿一"),
                        _mention("qq:1", "阿一"),
                        _mention("assistant", "", True),
                    ],
                }
            },
            fallback_mode="current_request",
        )

        self.assertEqual(
            normalized["mentions"],
            [
                {"actor_id": "qq:1", "display_name": "阿一", "is_assistant": False},
                {"actor_id": "qq:1", "display_name": "阿一", "is_assistant": False},
                {"actor_id": "assistant", "display_name": "", "is_assistant": True},
            ],
        )

    def test_mention_lists_read_the_first_sixteen_inputs_before_filtering(self) -> None:
        unusable_window = [_mention("")] * 16 + [_mention("qq:late", "后来者")]
        normalized = AkaneMemoryEngine._normalize_message_addressing(
            {"message_addressing": {"mode": "observed", "mentions": unusable_window}},
            fallback_mode="observed",
        )
        self.assertEqual(normalized["mentions"], [])

        # A duplicate inside the window does not free a slot for the entry after it.
        duplicate_window = [_mention("qq:5", "甲"), _mention("qq:5", "甲")] + [_mention("")] * 14 + [_mention("qq:late")]
        normalized = AkaneMemoryEngine._normalize_message_addressing(
            {"message_addressing": {"mode": "observed", "mentions": duplicate_window}},
            fallback_mode="observed",
        )
        self.assertEqual(
            normalized["mentions"],
            [
                {"actor_id": "qq:5", "display_name": "甲", "is_assistant": False},
                {"actor_id": "qq:5", "display_name": "甲", "is_assistant": False},
            ],
        )

    def test_mention_ids_are_truncated_before_the_unique_check(self) -> None:
        colliding_a = "q" * 160 + "a"
        colliding_b = "q" * 160 + "b"

        top_level = AkaneMemoryEngine._normalize_message_addressing(
            {"message_addressing": {"mode": "observed", "mentions": [_mention(colliding_a, "甲"), _mention(colliding_b, "乙")]}},
            fallback_mode="observed",
        )
        self.assertEqual([item["actor_id"] for item in top_level["mentions"]], ["q" * 160, "q" * 160])

        quoted = AkaneMemoryEngine._normalize_message_addressing(
            {
                "message_addressing": {
                    "mode": "current_request",
                    "reply_reference": {
                        "actor_id": "qq:9",
                        "actor_display_name": "引用者",
                        "message_id": "quoted-2",
                        "excerpt": "旧消息正文",
                        "mentions": [_mention(colliding_a, "甲"), _mention(colliding_b, "乙")],
                    },
                }
            },
            fallback_mode="current_request",
        )
        self.assertEqual(
            quoted["reply_reference"]["mentions"],
            [{"actor_id": "q" * 160, "display_name": "甲", "is_assistant": False}],
        )

    def test_forward_node_mentions_dedupe_without_mutating_the_input(self) -> None:
        raw_mentions = [_mention("qq:5", "甲"), {"actor_id": "qq:5", "display_name": "甲"}, _mention("qq:6", "乙")]
        payload = {
            "forward_references": [
                {
                    "source_part_id": "event-1:1:forward",
                    "forward_id": "forward-1",
                    "status": "resolved",
                    "nodes": [{"index": 1, "actor_id": "30003", "text": "节点正文", "mentions": raw_mentions}],
                }
            ]
        }

        references = AkaneMemoryEngine._normalize_forward_references(payload)

        self.assertEqual(
            references[0]["nodes"][0]["mentions"],
            [
                {"actor_id": "qq:5", "display_name": "甲", "is_assistant": False},
                {"actor_id": "qq:6", "display_name": "乙", "is_assistant": False},
            ],
        )
        self.assertEqual(
            raw_mentions,
            [_mention("qq:5", "甲"), {"actor_id": "qq:5", "display_name": "甲"}, _mention("qq:6", "乙")],
        )

    def test_memcore_forward_projection_keeps_deduped_node_mentions(self) -> None:
        projected = _project_forward_references(
            [
                {
                    "forward_id": "forward-1",
                    "status": "resolved",
                    "nodes": [
                        {
                            "index": 1,
                            "actor_id": "30003",
                            "text": "节点正文",
                            "mentions": [_mention("qq:1", "甲"), {"actor_id": "qq:1", "display_name": "甲"}, {"actor_id": ""}],
                        }
                    ],
                }
            ]
        )

        self.assertEqual(
            projected[0]["nodes"][0]["mentions"],
            [{"actor_id": "qq:1", "display_name": "甲", "is_assistant": False}],
        )


class TimelineAddressingProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.host = _TimelineProjectionHost()

    def _timeline_payload(self, addressing: dict[str, object]) -> dict[str, object]:
        entry = self.host._build_timeline_input(
            role="user",
            record={
                "source_id": "qq:event-1",
                "content": "你怎么看？",
                "timestamp": 1_700_000_000,
                "message_addressing": addressing,
            },
            actor_stable_id="qq:2",
            actor_display_name="李四",
            turn_role=None,
        )
        return dict(entry.payload)

    def test_mentioned_actors_drop_the_assistant_flag_while_quoted_mentions_keep_it(self) -> None:
        payload = self._timeline_payload(
            {
                "mode": "current_request",
                "addressed_to_assistant": True,
                "mentions": [_mention("assistant", "", True), _mention("qq:40004", "天为")],
                "reply_reference": {
                    "actor_id": "qq:40004",
                    "actor_display_name": "天为",
                    "message_id": "quoted-1",
                    "excerpt": "旧消息正文",
                    "mentions": [_mention("assistant", "", True)],
                },
            }
        )

        self.assertEqual(
            payload["mentioned_actors"],
            [
                {"actor_id": "assistant", "display_name": ""},
                {"actor_id": "qq:40004", "display_name": "天为"},
            ],
        )
        self.assertEqual(
            payload["reply_reference"]["mentions"],
            [{"actor_id": "assistant", "display_name": "", "is_assistant": True}],
        )


class DefaultReplyModeTests(unittest.TestCase):
    def test_the_caller_default_decides_the_fallback(self) -> None:
        self.assertEqual(_safe_reply_mode("", default="auto"), "text")
        self.assertEqual(_safe_reply_mode("", default="voice"), "voice")
        self.assertEqual(_safe_reply_mode("", default=""), "")
        self.assertEqual(_safe_reply_mode("", default="bogus"), "text")
        self.assertEqual(_safe_reply_mode(None, default=""), "")

    def test_explicit_aliases_still_normalize_to_a_real_mode(self) -> None:
        self.assertEqual(_safe_reply_mode("自动", default=""), "text")
        self.assertEqual(_safe_reply_mode("语音", default=""), "voice")
        self.assertEqual(_safe_reply_mode("all", default=""), "both")
        self.assertEqual(_safe_reply_mode("TEXT-VOICE", default=""), "both")
        self.assertEqual(_safe_reply_mode("auto", default="voice"), "text")

    def test_unknown_input_falls_back_to_the_caller_default(self) -> None:
        self.assertEqual(_safe_reply_mode("多啦A梦", default="voice"), "voice")
        self.assertEqual(_safe_reply_mode("多啦A梦", default=""), "")
        self.assertEqual(_safe_reply_mode("多啦A梦", default="bogus"), "text")
        self.assertEqual(_safe_reply_mode("多啦A梦", default="auto"), "text")


if __name__ == "__main__":
    unittest.main()
