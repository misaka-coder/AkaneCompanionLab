from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.channels.qq.delivery.replies import _send_qq_delivery
from companion_v01.channels.qq.delivery.stream import _filter_unsent_reply_messages
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.channels.qq.turns.reply_audio import _synthesize_qq_voice_file
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.capabilities.configuration.voice_profiles import save_voice_profile_config
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.agent.controls.coordinator import TurnCoordinator


class FakeTTSClient:
    async def synthesize(self, text: str) -> bytes:
        return b"audio:" + text.encode("utf-8")


class FakeQQGateway:
    def __init__(self) -> None:
        self.text_sends: list[list[str]] = []
        self.voice_sends: list[str] = []
        self.emotion_sends: list[str] = []

    def resolve_reply_mode(self, session_id: str) -> str:
        return "auto"

    def render_reply_messages(self, frame: dict) -> list[str]:
        segments = frame.get("speech_segments")
        if isinstance(segments, list) and segments:
            return [str(item) for item in segments if str(item).strip()]
        speech = str(frame.get("speech") or "").strip()
        return [speech] if speech else []

    def send_replies(self, context, messages: list[str]) -> dict:
        clean = [str(item).strip() for item in messages if str(item).strip()]
        self.text_sends.append(clean)
        return {"ok": bool(clean), "count": len(clean), "results": [{"ok": True, "message": item} for item in clean]}

    def send_reply(self, context, message: str) -> dict:
        clean = str(message or "").strip()
        self.text_sends.append([clean] if clean else [])
        return {"ok": bool(clean), "message": clean}

    def send_voice(self, context, *, audio_path: str, name: str = "") -> dict:
        self.voice_sends.append(audio_path)
        return {"ok": Path(audio_path).exists(), "file": audio_path}

    def send_generated_files(self, context, tool_events):
        return {"ok": True, "count": 0, "results": []}

    def send_music_cards(self, context, tool_events):
        return {"ok": True, "status": "skipped", "count": 0, "results": []}

    def send_market_charts(self, context, tool_events, *, authorization=""):
        return {"ok": True, "count": 0, "results": []}

    def send_finance_reports(self, context, tool_events, *, authorization=""):
        return {"ok": True, "count": 0, "results": []}

    def send_emotion_mface(self, context, frame, *, qq_delivery_config):
        self.emotion_sends.append(str(frame.get("emotion") or ""))
        return {"ok": True, "status": "sent"}

    def send_stickers(self, context, tool_events):
        return {"ok": True, "count": 0, "results": []}


class QQVoiceDeliveryTests(unittest.TestCase):
    def test_intentional_mface_skip_does_not_send_an_image_fallback(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, _payload):
                yield {
                    "type": "final_ui", "payload": {
                        "reply_medium": "text", "speech": "我在。", "emotion": "happy", "tool_events": [],
                    },
                }

        context = SimpleNamespace(
            session_id="qq_pri_1", profile_user_id="qq_1", reply_mode="text",
            is_group=False, sender_label="伙伴",
        )
        for reason in ("dedupe_interval", "delivery_in_progress", "group_emotion_disabled"):
            with self.subTest(reason=reason):
                gateway = FakeQQGateway()
                with (
                    patch.object(gateway, "send_emotion_mface", return_value={"ok": True, "status": "skipped", "reason": reason}),
                    patch("companion_v01.channels.qq.turns.streaming._send_qq_emotion_image_fallback") as fallback,
                ):
                    result = _process_qq_turn_streaming(
                        engine=FakeEngine(), qq_gateway=gateway, tts_client=FakeTTSClient(),
                        context=context, turn_payload={"user_id": "qq_pri_1", "real_user_id": "qq_1", "message": "在吗"},
                        config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=False),
                    )
                self.assertTrue(result["send_result"]["ok"])
                self.assertEqual(result["emotion_image_result"]["reason"], reason)
                fallback.assert_not_called()

    def test_plugin_single_message_waits_for_final_and_applies_envelope_once(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, _payload: dict):
                yield {"type": "speech_segment", "text": "第一段。"}
                yield {"type": "speech_segment", "text": "第二段。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "主人，第一段。\n\n第二段。",
                        "speech_segments": ["主人，第一段。", "第二段。"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_finance_push",
                profile_user_id="qq_finance_push",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={
                "message": "处理财经事件",
                "plugin_text_delivery": "single_message",
                "plugin_text_prefix": "【财经快讯｜10:01】",
                "plugin_text_suffix": "原文链接：https://example.test/news",
                "plugin_text_strip_leading_addresses": ["主人"],
            },
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        expected = "【财经快讯｜10:01】\n第一段。\n\n第二段。\n原文链接：https://example.test/news"
        self.assertEqual(gateway.text_sends, [[expected]])
        self.assertEqual(result["reply_messages"], [expected])
        self.assertNotIn("streamed_count", result["send_result"])

    def test_confirmed_stop_does_not_rerun_turn_or_send_missing_final_notice(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, _payload: dict):
                yield {
                    "type": "turn_stopped",
                    "reason": "user_stopped",
                    "payload": {
                        "status": "stopped",
                        "reason": "user_stopped",
                        "speech": "",
                        "tool_events": [],
                    },
                }

            def process_turn(self, _payload: dict):
                raise AssertionError("a confirmed stop must not rerun the user turn")

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(session_id="qq-stop", reply_mode="text"),
            turn_payload={"user_id": "qq-stop", "message": "long task"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertTrue(result["send_result"]["ok"])
        self.assertEqual(result["send_result"]["status"], "stopped")
        self.assertEqual(result["final_failure_notice_result"]["status"], "skipped")
        self.assertEqual(gateway.text_sends, [])

    def test_session_turn_coordinator_serializes_the_same_timeline(self) -> None:
        async def exercise() -> list[str]:
            coordinator = TurnCoordinator()
            entered: list[str] = []
            first_entered = asyncio.Event()
            release_first = asyncio.Event()

            async def worker(name: str) -> None:
                async with coordinator.hold("qq_group_shared_1", "qq_group_1"):
                    entered.append(name)
                    if name == "first":
                        first_entered.set()
                        await release_first.wait()

            first = asyncio.create_task(worker("first"))
            await first_entered.wait()
            second = asyncio.create_task(worker("second"))
            await asyncio.sleep(0)
            self.assertEqual(entered, ["first"])
            release_first.set()
            await asyncio.gather(first, second)
            return entered

        self.assertEqual(asyncio.run(exercise()), ["first", "second"])

    def test_session_turn_coordinator_keeps_different_timelines_concurrent(self) -> None:
        async def exercise() -> int:
            coordinator = TurnCoordinator()
            active = 0
            maximum = 0
            both_entered = asyncio.Event()
            release = asyncio.Event()

            async def worker(session_id: str) -> None:
                nonlocal active, maximum
                async with coordinator.hold("qq_group_shared", session_id):
                    active += 1
                    maximum = max(maximum, active)
                    if active == 2:
                        both_entered.set()
                    await release.wait()
                    active -= 1

            tasks = [
                asyncio.create_task(worker("qq_group_1")),
                asyncio.create_task(worker("qq_group_2")),
            ]
            await asyncio.wait_for(both_entered.wait(), timeout=1)
            release.set()
            await asyncio.gather(*tasks)
            return maximum

        self.assertEqual(asyncio.run(exercise()), 2)

    def test_streamed_segments_use_only_one_onebot_reply_frame(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "在"}
                yield {"type": "speech_segment", "text": "怎么了"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "在\n怎么了",
                        "speech_segments": ["在", "怎么了"],
                        "tool_events": [],
                    },
                }

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"status": "ok", "retcode": 0, "data": {}}

        gateway = NapCatQQGateway()
        # Context construction may resolve group/member display names before
        # the send assertions below. Keep those lookups isolated as well.
        with patch(
            "companion_v01.channels.qq.onebot.transport.requests.Session.request",
            return_value=FakeResponse(),
        ):
            context = gateway.build_message_context(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "self_id": 10001,
                    "group_id": 30003,
                    "user_id": 20002,
                    "message_id": "stream-route-reply-budget-1",
                    "message": [
                        {"type": "at", "data": {"qq": "10001"}},
                        {"type": "text", "data": {"text": " 在吗"}},
                    ],
                }
            )
        with patch(
            "companion_v01.channels.qq.onebot.transport.requests.Session.request",
            side_effect=[FakeResponse(), FakeResponse()],
        ) as request:
            result = _process_qq_turn_streaming(
                engine=FakeEngine(),
                qq_gateway=gateway,
                context=context,
                turn_payload=context.to_turn_payload(),
                config_module=SimpleNamespace(
                    QQ_STREAM_REPLIES_ENABLED=True,
                    QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                    QQ_REPLY_MAX_SEGMENTS=8,
                    QQ_VOICE_MAX_SEGMENTS=3,
                    QQ_VOICE_MAX_TEXT_CHARS=280,
                ),
            )

        self.assertTrue(result["send_result"]["ok"])
        self.assertEqual(request.call_count, 2)
        messages = [call.kwargs["json"]["message"] for call in request.call_args_list]
        self.assertEqual([segment["type"] for segment in messages[0]], ["reply", "text"])
        self.assertEqual([segment["type"] for segment in messages[1]], ["text"])
        self.assertEqual(sum(segment["type"] == "reply" for message in messages for segment in message), 1)

    def test_speech_derived_complete_sentences_are_sent_immediately_without_final_resend(self) -> None:
        delivery_observed_during_generation: list[list[list[str]]] = []

        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "1. 第一条"}
                delivery_observed_during_generation.append([list(item) for item in gateway.text_sends])
                yield {"type": "speech_segment", "text": "2. 第二条"}
                delivery_observed_during_generation.append([list(item) for item in gateway.text_sends])
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "1. 第一条\n2. 第二条",
                        "speech_segments": ["1. 第一条", "2. 第二条"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_authoritative_segments",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "列两项"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["1. 第一条"], ["2. 第二条"]])
        self.assertEqual(
            delivery_observed_during_generation,
            [
                [["1. 第一条"]],
                [["1. 第一条"], ["2. 第二条"]],
            ],
        )
        self.assertEqual(result["reply_messages"], ["1. 第一条", "2. 第二条"])
        self.assertEqual(result["send_result"].get("streamed_count"), 2)

    def test_stream_immediate_quota_defers_and_preserves_every_later_tool_preface(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                for index in range(1, 11):
                    yield {"type": "speech_segment", "text": f"工具阶段说明 {index}"}
                    yield {"type": "assistant_stage_decision", "has_tool_call": True}
                yield {"type": "speech_segment", "text": "任务已经完成"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "任务已经完成",
                        "speech_segments": ["任务已经完成"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_stream_deferred",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "执行长任务"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=2,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        delivered_text = "\n".join(item for batch in gateway.text_sends for item in batch)
        delivered_lines = delivered_text.splitlines()
        for index in range(1, 11):
            self.assertEqual(delivered_lines.count(f"工具阶段说明 {index}"), 1)
        self.assertEqual(delivered_lines.count("任务已经完成"), 1)
        self.assertEqual(result["send_result"]["streamed_count"], 2)
        self.assertGreater(result["send_result"]["deferred_count"], 0)

    def test_zero_stream_immediate_quota_keeps_every_tool_preface_live(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                for index in range(1, 13):
                    yield {"type": "speech_segment", "text": f"实时工具阶段 {index}"}
                    yield {"type": "assistant_stage_decision", "has_tool_call": True}
                yield {"type": "speech_segment", "text": "任务完成"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "任务完成",
                        "speech_segments": ["任务完成"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_stream_unlimited",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "执行长任务"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=0,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        delivered = [item for batch in gateway.text_sends for item in batch]
        for index in range(1, 13):
            self.assertEqual(delivered.count(f"实时工具阶段 {index}"), 1)
        self.assertEqual(delivered.count("任务完成"), 1)
        self.assertEqual(result["send_result"]["streamed_count"], 13)
        self.assertEqual(result["send_result"]["deferred_count"], 0)

    def test_long_stream_segment_is_split_without_losing_its_tail(self) -> None:
        speech = "长" * 2005

        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": speech}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": speech,
                        "speech_segments": [speech],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_long_stream_segment",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "输出长文本"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=1,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual("".join(item for batch in gateway.text_sends for item in batch), speech)

    def test_intentionally_repeated_speech_sentences_are_both_delivered(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "index": 0, "text": "好。"}
                yield {"type": "speech_segment", "index": 1, "text": "好。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "好。好。",
                        "speech_segments": ["好。", "好。"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_repeated_speech",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "强调一下"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["好。"], ["好。"]])

    def test_final_retry_preserves_one_unsent_repeated_sentence_occurrence(self) -> None:
        self.assertEqual(_filter_unsent_reply_messages(["好。", "好。"], ["好。"]), ["好。"])

    def test_failed_immediate_sentence_send_is_retried_from_final_speech(self) -> None:
        class FailFirstGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.immediate_attempts: list[str] = []

            def send_reply(self, context, message: str) -> dict:
                clean = str(message or "").strip()
                self.immediate_attempts.append(clean)
                return {"ok": False, "reason": "onebot_send_failed", "message": clean}

        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "index": 0, "text": "第一句。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "第一句。",
                        "speech_segments": ["第一句。"],
                        "tool_events": [],
                    },
                }

        gateway = FailFirstGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_retry_failed_stream",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "说一句"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.immediate_attempts, ["第一句。"])
        self.assertEqual(gateway.text_sends, [["第一句。"]])
        self.assertEqual(result["reply_messages"], ["第一句。"])
        self.assertTrue(result["send_result"]["ok"])

    def test_auto_mode_sends_native_tool_preface_before_final_reply(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "我先看看这张图。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": True, "tool_type": "generate_image"}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "图片好了。",
                        "speech_segments": ["图片好了。"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="auto",
            ),
            turn_payload={"message": "生图"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["我先看看这张图。"], ["图片好了。"]])

    def test_streamed_generated_file_event_survives_empty_final_model_reply(self) -> None:
        class DeliveryGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_events: list[dict] = []

            def add_delivery_note(self, session_id: str, note: str) -> None:
                return None

            def send_generated_files(self, context, tool_events):
                self.delivery_events = list(tool_events or [])
                return {
                    "ok": True,
                    "status": "sent",
                    "count": 1,
                    "results": [{"ok": True, "generated_id": "generated::image-1"}],
                }

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "assistant_stage_decision", "has_tool_call": True, "tool_type": "generate_image"}
                yield {
                    "type": "generated_file_ready",
                    "send_to_user": True,
                    "generated_file": {
                        "generated_id": "generated::image-1",
                        "generated_handle": "gen_001",
                        "absolute_path": "C:/managed/gen_001.png",
                        "file_ext": "png",
                    },
                }
                yield {"type": "final_ui", "payload": {"speech": "", "tool_events": []}}

        gateway = DeliveryGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "生成图片"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(
            len([item for item in gateway.delivery_events if item.get("type") == "generated_file_ready"]),
            1,
        )
        self.assertEqual(result["final_reply_fallback_result"]["status"], "generated_result_notice_sent")
        self.assertIn("结果已经生成", repr(gateway.text_sends))

    def test_streamed_and_final_attachment_delivery_event_is_merged_once(self) -> None:
        class DeliveryGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_events: list[dict] = []

            def add_delivery_note(self, session_id: str, note: str) -> None:
                return None

            def send_generated_files(self, context, tool_events):
                self.delivery_events = list(tool_events or [])
                file_events = [item for item in self.delivery_events if item.get("type") == "file_ready"]
                return {
                    "ok": True,
                    "status": "sent",
                    "count": len(file_events),
                    "results": [{"ok": True} for _item in file_events],
                }

        file_event = {
            "type": "file_ready",
            "send_to_user": True,
            "client_mode": "qq_text",
            "file": {
                "source_type": "attachment",
                "source_id": "attachment::same",
                "attachment_id": "attachment::same",
                "handle": "img_001",
                "absolute_path": "C:/managed/img_001.png",
                "name": "img_001.png",
            },
        }

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield dict(file_event)
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "给你。",
                        "speech_segments": ["给你。"],
                        "tool_events": [dict(file_event)],
                    },
                }

        gateway = DeliveryGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "发我刚才那张图"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(
            len([item for item in gateway.delivery_events if item.get("type") == "file_ready"]),
            1,
        )
        self.assertEqual(result["file_send_result"]["count"], 1)

    def test_send_file_event_supersedes_same_turn_generation_receipt(self) -> None:
        class DeliveryGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_events: list[dict] = []

            def add_delivery_note(self, session_id: str, note: str) -> None:
                return None

            def send_generated_files(self, context, tool_events):
                self.delivery_events = list(tool_events or [])
                sendable = [item for item in self.delivery_events if bool(item.get("send_to_user"))]
                return {
                    "ok": bool(sendable),
                    "status": "sent" if sendable else "failed",
                    "count": len(sendable),
                    "results": [{"ok": True} for _item in sendable],
                }

        generated_receipt = {
            "type": "generated_file_ready",
            "send_to_user": False,
            "generated_file": {
                "generated_id": "generated::test-file",
                "generated_handle": "gen_146",
                "absolute_path": "C:/managed/test.txt",
                "file_ext": "txt",
            },
        }
        delivery_event = {
            "type": "file_ready",
            "send_to_user": True,
            "client_mode": "qq_text",
            "file": {
                "source_type": "generated",
                "source_id": "generated::test-file",
                "generated_id": "generated::test-file",
                "handle": "gen_146",
                "absolute_path": "C:/managed/test.txt",
                "name": "测试文件.txt",
            },
        }

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "assistant_stage_decision", "has_tool_call": True, "tool_type": "send_file"}
                yield dict(generated_receipt)
                yield {"type": "assistant_stage_decision", "has_tool_call": True, "tool_type": "send_file"}
                yield dict(delivery_event)
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "文件准备好了。",
                        "speech_segments": ["文件准备好了。"],
                        "tool_events": [dict(generated_receipt), dict(delivery_event)],
                    },
                }

        gateway = DeliveryGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "写个文件发给我"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        file_events = [
            item for item in gateway.delivery_events if item.get("type") in {"generated_file_ready", "file_ready"}
        ]
        self.assertEqual(len(file_events), 1)
        self.assertEqual(file_events[0]["type"], "file_ready")
        self.assertTrue(file_events[0]["send_to_user"])
        self.assertEqual(result["file_send_result"]["status"], "sent")
        self.assertEqual(result["file_send_result"]["count"], 1)

    def test_non_file_tool_event_is_not_duplicated_when_stream_events_are_merged(self) -> None:
        class DeliveryGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.tool_events: list[dict] = []

            def send_stickers(self, context, tool_events):
                self.tool_events = list(tool_events or [])
                return {"ok": True, "count": 0, "results": []}

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "speech": "完成。",
                        "speech_segments": ["完成。"],
                        "tool_events": [{"type": "state_update", "value": "ready"}],
                    },
                }

        gateway = DeliveryGateway()
        _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "更新状态"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.tool_events, [{"type": "state_update", "value": "ready"}])

    def test_native_tool_preface_is_sent_but_system_working_status_is_not(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "我先看看这张图。"}
                yield {
                    "type": "assistant_stage_decision",
                    "has_tool_call": True,
                    "tool_type": "image_understanding",
                }
                yield {"type": "assistant_working", "message": "系统正在处理图片。"}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "看好了，画面里是一只猫。",
                        "speech_segments": ["看好了，画面里是一只猫。"],
                        "tool_events": [],
                    },
                }

        gateway = FakeQQGateway()
        _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "看看这张图"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(
            gateway.text_sends,
            [["我先看看这张图。"], ["看好了，画面里是一只猫。"]],
        )
        self.assertNotIn("系统正在处理图片。", repr(gateway.text_sends))

    def test_streamed_segments_are_not_resent_as_one_final_bubble(self) -> None:
        streamed = [
            "第一段已经发出",
            "第二段也已经发出",
            "第三段同样发出",
        ]
        final = "第一段已经发出。\n\n第二段也已经发出！\n\n第三段同样发出。"

        self.assertEqual(_filter_unsent_reply_messages([final], streamed), [])

    def test_streamed_prefix_keeps_only_new_final_tail(self) -> None:
        streamed = ["第一段已经发出", "第二段也已经发出"]
        final = "第一段已经发出。\n第二段也已经发出。\n这是最终阶段新增的结论。"

        self.assertEqual(_filter_unsent_reply_messages([final], streamed), ["这是最终阶段新增的结论"])

    def test_streamed_normal_reply_does_not_append_transient_persona_fallback(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "这是模型已经正常生成并发出的回复。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "speech": "我在认真听你说，要不要再多告诉我一点？",
                        "speech_segments": ["我在认真听你说，要不要再多告诉我一点？"],
                        "tool_events": [],
                        "_transient_final_failure": True,
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "继续说"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["这是模型已经正常生成并发出的回复。"]])
        self.assertEqual(result["reply_messages"], ["这是模型已经正常生成并发出的回复。"])
        self.assertEqual(result["send_result"]["deferred_count"], 0)
        self.assertNotIn("我在认真听你说", repr(gateway.text_sends))

    def test_transient_failure_without_text_sends_visible_failure_notice(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "emotion": "concerned",
                        "speech": "我在认真听你说，要不要再多告诉我一点？",
                        "speech_segments": ["我在认真听你说，要不要再多告诉我一点？"],
                        "tool_events": [],
                        "_transient_final_failure": True,
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_failure",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "继续处理"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(len(gateway.text_sends), 1)
        self.assertIn("没有形成可交付的文字结果", gateway.text_sends[0][0])
        self.assertTrue(result["final_failure_notice_result"]["ok"])
        self.assertEqual(result["reply_messages"], [gateway.text_sends[0][0]])

    def test_plugin_event_transient_failure_returns_silently_for_durable_retry(self) -> None:
        class FakeEngine:
            desktop_pet_character_resources = None

            def process_turn_stream(self, _payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "emotion": "concerned",
                        "speech": "我在认真听你说，要不要再多告诉我一点？",
                        "speech_segments": ["我在认真听你说，要不要再多告诉我一点？"],
                        "tool_events": [],
                        "_transient_final_failure": True,
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_finance_push",
                profile_user_id="qq_finance_push",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={
                "message": "处理财经事件",
                "turn_kind": "plugin_event",
                "plugin_text_delivery": "single_message",
            },
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [])
        self.assertEqual(result["reply_messages"], [])
        self.assertFalse(result["send_result"].get("final_failure_notice", False))
        self.assertEqual(result["final_failure_notice_result"]["status"], "skipped")
        self.assertTrue(result["final_frame_received"])

    def test_same_turn_recovered_final_never_sends_the_failure_notice(self) -> None:
        # A malformed final that recovers in the same turn must be delivered
        # like any normal reply: QQ sends the recovered speech and never the
        # "没有形成可交付的文字结果" terminal notice.
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "turn_start", "speaker": "Akane"}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "emotion": "normal",
                        "speech": "重新生成后正常交付的答复。",
                        "speech_segments": ["重新生成后正常交付的答复。"],
                        "tool_events": [],
                        "_final_recovery": {"kind": "plain_text"},
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_recovered",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "继续处理"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["重新生成后正常交付的答复。"]])
        self.assertNotIn("没有形成可交付的文字结果", repr(gateway.text_sends))
        self.assertFalse(bool(result.get("send_result", {}).get("final_failure_notice")))

    def test_plain_text_recovery_delivers_text_without_invented_emotion(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "emotion": "不满",
                        "speech": "搜索完成，结果已经整理好了。",
                        "speech_segments": ["搜索完成，结果已经整理好了。"],
                        "tool_events": [],
                        "_final_recovery": {"kind": "plain_text_wrap"},
                        "_emotion_model_authored": False,
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_group_recovered",
                profile_user_id="qq_group_recovered",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "搜一下"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends, [["搜索完成，结果已经整理好了。"]])
        self.assertEqual(gateway.emotion_sends, [])
        self.assertEqual(result["emotion_mface_result"]["reason"], "emotion_not_model_authored")
        self.assertEqual(result["emotion_image_result"]["reason"], "emotion_not_model_authored")

    def test_tool_preface_without_final_frame_is_not_treated_as_completed_reply(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "我先检查一下。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": True}

            def process_turn(self, payload: dict):
                raise AssertionError("a missing final frame must not rerun a turn with possible side effects")

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_missing_final",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "检查 shell"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends[0], ["我先检查一下。"])
        self.assertIn("没有形成可交付的文字结果", gateway.text_sends[1][0])
        self.assertTrue(result["send_result"].get("final_failure_notice"))
        self.assertTrue(result["final_failure_notice_result"]["ok"])
        self.assertEqual(result["reply_messages"], [gateway.text_sends[0][0], gateway.text_sends[1][0]])

    def test_tool_preface_before_transient_final_failure_gets_terminal_notice(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "speech_segment", "text": "我先检查一下。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": True}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "speech": "我在认真听你说，要不要再多告诉我一点？",
                        "speech_segments": ["我在认真听你说，要不要再多告诉我一点？"],
                        "tool_events": [],
                        "_transient_final_failure": True,
                    },
                }

        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_transient_after_tool",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "检查 shell"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=True,
                QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(gateway.text_sends[0], ["我先检查一下。"])
        self.assertIn("没有形成可交付的文字结果", gateway.text_sends[1][0])
        self.assertTrue(result["send_result"].get("final_failure_notice"))
        self.assertTrue(result["final_failure_notice_result"]["ok"])

    def _run_streamed_voice_delivery(self, *, mode, voice_file, voice_send_result=None):
        class FakeEngine:
            def process_turn_stream(self, _payload):
                yield {"type": "speech_segment", "text": "欢迎回来。"}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": {
                    "speech": "欢迎回来。", "emotion": "normal", "tool_events": [],
                    "utterances": [{"text": "欢迎回来。", "say": "おかえりなさい。", "style": "calm"}],
                }}

        gateway = FakeQQGateway()
        with (
            patch("companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                  return_value=voice_file) as prepare_audio,
            patch.object(gateway, "send_voice", return_value=voice_send_result or {
                "ok": True, "status": "sent",
            }) as send_voice,
        ):
            result = _process_qq_turn_streaming(
                engine=FakeEngine(), qq_gateway=gateway,
                context=SimpleNamespace(session_id="qq_group_shared_1108496096",
                    profile_user_id="qq_group_shared_1108496096", character_pack_id="cecilia",
                    reply_mode=mode),
                turn_payload={"message": "在吗"},
                config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True),
            )
        prepare_audio.assert_called_once()
        self.assertEqual(prepare_audio.call_args.kwargs["frame"]["utterances"][0]["say"], "おかえりなさい。")
        self.assertEqual(gateway.text_sends, [["欢迎回来。"]])
        self.assertEqual(result["model_status"], "completed")
        return result["send_result"], send_voice

    def test_streamed_both_preserves_tts_revocation_failure(self) -> None:
        result, send_voice = self._run_streamed_voice_delivery(mode="both", voice_file={
            "ok": False, "reason": "plugin_capability_revoked",
        })
        self.assertFalse(result["voice_result"]["ok"])
        self.assertEqual(result["delivery"]["voice_reason"], "plugin_capability_revoked")
        send_voice.assert_not_called()
        self.assertFalse(result["ok"], "Successful streamed text must not hide failed required voice")

    def test_streamed_both_preserves_voice_send_failure(self) -> None:
        result, send_voice = self._run_streamed_voice_delivery(mode="both",
            voice_file={"ok": True, "path": "unused-test-audio.wav"},
            voice_send_result={"ok": False, "reason": "voice_send_failed"})
        send_voice.assert_called_once()
        self.assertFalse(result["ok"])
        self.assertFalse(result["voice_result"]["ok"])
        self.assertEqual(result["delivery"]["voice_reason"], "voice_send_failed")
        self.assertEqual(result["streamed_count"], 1)

    def test_voice_only_tts_failure_keeps_successful_text_fallback(self) -> None:
        result, send_voice = self._run_streamed_voice_delivery(mode="voice", voice_file={
            "ok": False, "reason": "tts_irodori_connection_failed",
        })
        self.assertTrue(result["ok"], "Voice-only mode intentionally accepts delivered fallback text")
        self.assertTrue(result["text_result"]["fallback_from_voice"])
        self.assertFalse(result["voice_result"]["ok"])
        self.assertEqual(result["delivery"]["voice_reason"], "tts_irodori_connection_failed")
        send_voice.assert_not_called()

    def test_three_groups_reply_tts_do_not_require_separate_approval(self) -> None:
        from tests.tts_plugin_harness import configured_tts_fixture

        with configured_tts_fixture() as fixture:
            for group in ("qq_group_shared_900010001", "qq_group_shared_1108496096", "qq_group_shared_999999"):
                with self.subTest(group=group):
                    result = _synthesize_qq_voice_file(engine=fixture.engine, config_module=fixture.config,
                        tts_client=None, text="群聊语音测试。", context=SimpleNamespace(
                            profile_user_id=group, session_id=group, character_pack_id="reimu"))
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["tts_profile_user_id"], "master")
            self.assertEqual(len(fixture.calls), 3, "Automatic reply consumes selected voice without per-group tool grants")

    def test_group_reply_voice_uses_owner_config_but_keeps_real_execution_identity(self) -> None:
        from tests.tts_plugin_harness import configured_tts_fixture
        from companion_v01.plugins.host_services.capabilities import EnginePluginCapabilityProvider
        identities = []
        call_reply_tts = EnginePluginCapabilityProvider.call_reply_tts

        async def record(provider, arguments, *, context):
            identities.append((context.profile_user_id, context.session_id, context.client_mode))
            return await call_reply_tts(provider, arguments, context=context)

        with configured_tts_fixture() as fixture:
            context = SimpleNamespace(profile_user_id="qq_group_shared_123456",
                session_id="qq-session", character_pack_id="reimu")
            kwargs = dict(engine=fixture.engine, config_module=fixture.config,
                tts_client=FakeTTSClient(), text="群聊语音测试", context=context)
            with patch.object(EnginePluginCapabilityProvider, "call_reply_tts", new=record):
                for group in ("qq_group_shared_123456", "qq_group_shared_654321"):
                    context.profile_user_id = group
                    result = _synthesize_qq_voice_file(**kwargs)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result["tts_profile_user_id"], "master")
                    self.assertEqual(fixture.calls[-1]["voice_profile_id"], "dania")
                    self.assertEqual(fixture.calls[-1]["reference_bytes"], fixture.audio)
            self.assertEqual(identities, [(group, "qq-session", "qq")
                for group in ("qq_group_shared_123456", "qq_group_shared_654321")])

    def test_cache_io_failures_preserve_previous_audio_and_clean_temporary_files(self) -> None:
        from tests.tts_plugin_harness import configured_tts_fixture

        for operation in ("mkdir", "write_bytes", "replace"):
            with self.subTest(operation=operation), configured_tts_fixture() as fixture:
                kwargs = dict(
                    engine=fixture.engine,
                    config_module=fixture.config,
                    tts_client=FakeTTSClient(),
                    text="缓存失败测试",
                    context=SimpleNamespace(
                        profile_user_id="qq_group_shared_123456", session_id="cache-session", character_pack_id="reimu",
                    ),
                )
                first = _synthesize_qq_voice_file(**kwargs)
                self.assertTrue(first["ok"], first)
                path = Path(first["path"])
                original = path.read_bytes()
                children = set(path.parent.iterdir())
                real_operation = getattr(Path, operation)

                def fail_cache_io(target, *args, **options):
                    is_cache = target.name == "qq_voice_cache" if operation == "mkdir" else target.parent.name == "qq_voice_cache"
                    if is_cache:
                        if operation == "write_bytes":
                            real_operation(target, args[0][:8])
                        raise OSError("private-cache-path-and-key")
                    return real_operation(target, *args, **options)

                with patch.object(Path, operation, autospec=True, side_effect=fail_cache_io):
                    failed = _synthesize_qq_voice_file(**kwargs)
                self.assertFalse(failed["ok"])
                self.assertEqual(failed["reason"], "voice_cache_write_failed")
                self.assertNotIn("path", failed)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(set(path.parent.iterdir()), children)

    def test_unexpected_synthesis_error_has_safe_reason_and_delivers_text_once(self) -> None:
        import json

        for mode in ("voice", "both"):
            with self.subTest(mode=mode), patch(
                "companion_v01.channels.qq.turns.reply_audio._synthesize_qq_voice_file",
                side_effect=RuntimeError("provider-url?api_key=private-key-and-path"),
            ):
                gateway = FakeQQGateway()
                result = _send_qq_delivery(
                    engine=SimpleNamespace(),
                    qq_gateway=gateway,
                    context=SimpleNamespace(reply_mode=mode, session_id="safe-failure"),
                    frame={},
                    reply_messages=["保留这句文字"],
                    unsent_reply_messages=["保留这句文字"],
                    streamed_messages=[],
                    config_module=SimpleNamespace(),
                )
                self.assertEqual(result["ok"], mode == "voice")
                self.assertFalse(result["voice_result"]["ok"])
                self.assertEqual(result["delivery"]["voice_reason"], "voice_synthesis_failed")
                self.assertEqual(gateway.text_sends, [["保留这句文字"]])
                self.assertEqual(gateway.voice_sends, [])
                self.assertNotIn("private-key-and-path", json.dumps(result))

    def test_bilingual_delivery_uses_say_styles_and_sends_one_complete_record(self) -> None:
        import io
        import json
        import wave

        from tests.tts_plugin_harness import configured_tts_fixture
        with configured_tts_fixture() as fixture:
            characters = fixture.root / "characters"
            (characters / "cecilia").mkdir(parents=True)
            (characters / "cecilia/character.json").write_text(json.dumps({"speech_output": {
                "enabled": True, "language": "日语", "default_style": "calm", "styles": {
                    "calm": {"profile_id": "dania"}, "happy": {"profile_id": "cecilia_happy"}}}}), encoding="utf-8")
            fixture.engine.desktop_pet_character_resources.characters_dir = characters
            save_voice_profile_config(base_dir=fixture.config.DATA_DIR / "users_data", profile_user_id="master",
                voice_profile_id="cecilia_happy", payload={"enabled": True,
                    "refAudioPath": str(fixture.root / "happy.wav"), "promptText": "別の参考です。",
                    "textLang": "all_ja", "promptLang": "all_ja"})
            fixture.config.QQ_VOICE_MAX_SEGMENTS = 3
            units = [{"style": "calm", "text": "欢迎回来。今天辛苦了。先坐下吧。慢慢休息。",
                      "say": "おかえりなさい。お疲れ様です。座ってください。ゆっくり休んでね。"},
                     {"style": "happy", "text": "好开心呀。", "say": "嬉しいです。"}]
            gateway = FakeQQGateway()
            result = _send_qq_delivery(engine=fixture.engine, qq_gateway=gateway,
                context=SimpleNamespace(profile_user_id="qq_group_shared_123456", session_id="qq-session",
                    character_pack_id="cecilia", reply_mode="both"),
                frame={"reply_medium": "both", "emotion": "开心", "utterances": units},
                reply_messages=[u["text"] for u in units], unsent_reply_messages=[u["text"] for u in units],
                streamed_messages=[], config_module=fixture.config)
            self.assertTrue(result["ok"], result)
            self.assertEqual(gateway.text_sends, [[u["text"] for u in units]])
            self.assertEqual([c["text"] for c in fixture.calls],
                ["おかえりなさい。", "お疲れ様です。", "座ってください。", "ゆっくり休んでね。", "嬉しいです。"])
            self.assertEqual([c["voice_profile_id"] for c in fixture.calls], ["dania"] * 4 + ["cecilia_happy"])
            self.assertEqual(fixture.calls[0]["prompt_text"], "中性参考文本", "UI emotion must not override voice style")
            self.assertEqual(len(gateway.voice_sends), 1)
            with wave.open(gateway.voice_sends[0], "rb") as combined, wave.open(io.BytesIO(fixture.audio), "rb") as source:
                self.assertEqual(combined.getnframes(), source.getnframes() * 5)

    def test_enabled_bilingual_role_never_reads_legacy_attention_text_with_default_tts(self) -> None:
        import json
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cecilia").mkdir()
            (root / "cecilia/character.json").write_text(json.dumps({"speech_output": {
                "enabled": True, "language": "日语", "default_style": "calm",
                "styles": {"calm": {"profile_id": "cecilia_calm"}}}}), encoding="utf-8")
            engine = SimpleNamespace(desktop_pet_character_resources=SimpleNamespace(characters_dir=root))
            for mode in ("voice", "both"):
                with self.subTest(mode=mode), patch("companion_v01.channels.qq.turns.reply_audio.synthesize_tts_resolution",
                    new_callable=AsyncMock) as synth:
                    gateway = FakeQQGateway()
                    result = _send_qq_delivery(engine=engine, qq_gateway=gateway,
                        context=SimpleNamespace(profile_user_id="master", session_id="group",
                            character_pack_id="cecilia", reply_mode=mode),
                        frame={"speech": "主动搭话正文。", "reply_medium": "text"},
                        reply_messages=["主动搭话正文。"], unsent_reply_messages=["主动搭话正文。"],
                        streamed_messages=[], config_module=SimpleNamespace(DATA_DIR=root))
                    synth.assert_not_awaited()
                    self.assertEqual(result["ok"], mode == "voice", result)
                    self.assertTrue(result["text_result"]["ok"])
                    self.assertEqual(result["delivery"]["voice_reason"], "speech_units_required")
                    self.assertEqual(gateway.voice_sends, [])
                    self.assertEqual(gateway.text_sends, [["主动搭话正文。"]])

    def test_group_voice_reads_current_bot_config_and_emotion_into_distinct_artifacts(self) -> None:
        from tests.tts_plugin_harness import configured_tts_fixture
        with configured_tts_fixture() as fixture:
            kwargs = dict(engine=fixture.engine, config_module=fixture.config,
                tts_client=FakeTTSClient(), text="同一句话",
                context=SimpleNamespace(profile_user_id="qq_group_shared_123456",
                    session_id="qq-session", character_pack_id="reimu"))
            neutral = _synthesize_qq_voice_file(**kwargs, emotion="正常")
            happy = _synthesize_qq_voice_file(**kwargs, emotion="开心")
            self.assertTrue(neutral["ok"], neutral)
            self.assertTrue(happy["ok"], happy)
            self.assertNotEqual(neutral["path"], happy["path"])
            self.assertEqual(Path(neutral["path"]).read_bytes(), fixture.audio)
            self.assertEqual(Path(happy["path"]).read_bytes(), fixture.audio)
            self.assertEqual([call["prompt_text"] for call in fixture.calls], ["中性参考文本", "开心参考文本"])
            self.assertEqual(happy["emotion_voice_id"], "happy")
            self.assertEqual(happy["media_type"], "audio/wav")

    def test_group_voice_does_not_silently_replace_gpt_sovits_with_edge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch(
                "companion_v01.channels.qq.turns.reply_audio._resolve_tts_runtime_provider",
                return_value={
                    "status": "degraded",
                    "reason": "provider_endpoint_missing",
                    "requestedProviderId": "provider.tts.gpt_sovits.local",
                    "activeProviderId": "provider.tts.edge",
                    "fallbackProviderId": "provider.tts.edge",
                },
            ):
                result = _synthesize_qq_voice_file(
                    engine=SimpleNamespace(capability_config_base_dir=Path(temp_dir) / "users_data"),
                    config_module=SimpleNamespace(DATA_DIR=temp_dir, WEB_OWNER_PROFILE_USER_ID="master"),
                    tts_client=FakeTTSClient(),
                    text="不要换成微软声线",
                    context=SimpleNamespace(
                        profile_user_id="qq_group_shared_123456",
                        character_pack_id="reimu",
                    ),
                )

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "provider_endpoint_missing")
        self.assertEqual(result["requested_provider"], "provider.tts.gpt_sovits.local")
        self.assertEqual(result["provider"], "provider.tts.edge")

    def test_legacy_auto_and_model_voice_hint_deliver_text(self) -> None:
        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "delivery_hint", "medium": "voice"}
                yield {"type": "speech_segment", "text": "第一句。"}
                yield {"type": "assistant_stage_decision"}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "voice",
                        "speech": "",
                        "speech_segments": ["第一句。"],
                        "tool_events": [],
                    },
                }

        from unittest.mock import AsyncMock

        from companion_v01.voice.tts.service import SynthesizedTTSResult
        result_audio = SynthesizedTTSResult(b"fixture", "audio/wav", "provider.tts.edge", "", "", "", "")
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "companion_v01.channels.qq.turns.reply_audio.synthesize_tts_resolution", new=AsyncMock(return_value=result_audio)):
            gateway = FakeQQGateway()
            result = _process_qq_turn_streaming(
                engine=FakeEngine(),
                qq_gateway=gateway,
                context=SimpleNamespace(
                    session_id="qq_pri_1",
                    profile_user_id="qq_1",
                    character_pack_id="",
                    reply_mode="auto",
                ),
                turn_payload={"message": "hi"},
                config_module=SimpleNamespace(
                    DATA_DIR=temp_dir,
                    QQ_STREAM_REPLIES_ENABLED=True,
                    QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                    QQ_REPLY_MAX_SEGMENTS=8,
                    QQ_VOICE_MAX_SEGMENTS=3,
                    QQ_VOICE_MAX_TEXT_CHARS=280,
                ),
                tts_client=FakeTTSClient(),
            )

        self.assertEqual(gateway.text_sends, [["第一句。"]])
        self.assertEqual(gateway.voice_sends, [])
        self.assertTrue(result["send_result"]["ok"])
        self.assertEqual(result["send_result"]["delivery"]["medium"], "text")
        self.assertFalse(result["send_result"]["delivery"]["voice_enabled"])

    def test_legacy_auto_ignores_model_voice_preference_for_long_text(self) -> None:
        long_text = "这是一段偏长的回复。" * 20

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {"type": "delivery_hint", "medium": "voice"}
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "voice",
                        "speech": long_text,
                        "speech_segments": [long_text],
                        "tool_events": [],
                    },
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            gateway = FakeQQGateway()
            result = _process_qq_turn_streaming(
                engine=FakeEngine(),
                qq_gateway=gateway,
                context=SimpleNamespace(
                    session_id="qq_pri_1",
                    profile_user_id="qq_1",
                    character_pack_id="",
                    reply_mode="auto",
                ),
                turn_payload={"message": "hi"},
                config_module=SimpleNamespace(
                    DATA_DIR=temp_dir,
                    QQ_STREAM_REPLIES_ENABLED=True,
                    QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                    QQ_REPLY_MAX_SEGMENTS=8,
                    QQ_VOICE_MAX_SEGMENTS=3,
                    QQ_VOICE_MAX_TEXT_CHARS=40,
                ),
                tts_client=FakeTTSClient(),
            )

        self.assertEqual(gateway.text_sends, [[long_text]])
        self.assertEqual(gateway.voice_sends, [])
        self.assertTrue(result["send_result"]["ok"])
        self.assertEqual(result["send_result"]["delivery"]["voice_reason"], "")
        self.assertFalse(result["send_result"]["delivery"]["voice_enabled"])

    def test_legacy_auto_text_does_not_attempt_voice(self) -> None:
        long_text = "这是一段偏长的回复。" * 10

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "voice",
                        "speech": long_text,
                        "speech_segments": [long_text],
                        "tool_events": [],
                    },
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            gateway = FakeQQGateway()
            result = _process_qq_turn_streaming(
                engine=FakeEngine(),
                qq_gateway=gateway,
                context=SimpleNamespace(
                    session_id="qq_pri_1",
                    profile_user_id="qq_1",
                    character_pack_id="",
                    reply_mode="auto",
                ),
                turn_payload={"message": "hi"},
                config_module=SimpleNamespace(
                    DATA_DIR=temp_dir,
                    QQ_STREAM_REPLIES_ENABLED=True,
                    QQ_STREAM_IMMEDIATE_SEGMENTS=8,
                    QQ_REPLY_MAX_SEGMENTS=8,
                    QQ_VOICE_MAX_SEGMENTS=3,
                    QQ_VOICE_MAX_TEXT_CHARS=280,
                ),
                settings=BotSettingsView(),
                tts_client=FakeTTSClient(),
            )

        self.assertEqual(gateway.text_sends, [[long_text]])
        self.assertEqual(gateway.voice_sends, [])
        self.assertEqual(result["send_result"]["delivery"]["voice_reason"], "")

    def test_failed_file_delivery_sends_truthful_feedback(self) -> None:
        class FailedGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_notes: list[str] = []

            def send_generated_files(self, context, tool_events):
                return {
                    "ok": False,
                    "status": "failed",
                    "count": 1,
                    "results": [{"ok": False, "reason": "onebot_upload_failed"}],
                }

            def add_delivery_note(self, session_id: str, note: str) -> None:
                self.delivery_notes.append(note)

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "我先准备一下。",
                        "speech_segments": ["我先准备一下。"],
                        "tool_events": [{"type": "file_ready", "send_to_user": True}],
                    },
                }

        gateway = FailedGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_pri_1",
                profile_user_id="qq_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "在吗"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=False,
                QQ_STREAM_IMMEDIATE_SEGMENTS=0,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        self.assertEqual(result["file_delivery_feedback_result"]["status"], "failure_notice_sent")
        self.assertTrue(any("文件这次发送失败" in message for batch in gateway.text_sends for message in batch))
        self.assertIn("我先准备一下", repr(gateway.text_sends))
        self.assertTrue(any("文件发送失败" in note for note in gateway.delivery_notes))

    def test_legacy_music_event_is_not_reinterpreted_after_model_final(self) -> None:
        class FailedMusicGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_notes: list[str] = []
                self.music_calls = 0

            def send_music_cards(self, context, tool_events):
                self.music_calls += 1
                return {
                    "ok": False,
                    "status": "failed",
                    "count": 1,
                    "results": [{"ok": False, "reason": "onebot_music_parse_failed"}],
                }

            def add_delivery_note(self, session_id: str, note: str) -> None:
                self.delivery_notes.append(note)

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "我已经找到这首歌，卡片正在尝试交付。",
                        "speech_segments": ["我已经找到这首歌，卡片正在尝试交付。"],
                        "tool_events": [
                            {
                                "type": "music_share_ready",
                                "send_to_user": True,
                                "client_mode": "qq_text",
                                "music": {"platform": "netease_music", "track_id": "30352891"},
                            }
                        ],
                    },
                }

        gateway = FailedMusicGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "推一张音乐卡片"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=False,
                QQ_STREAM_IMMEDIATE_SEGMENTS=0,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        sent_text = repr(gateway.text_sends)
        self.assertIn("卡片正在尝试交付", sent_text)
        self.assertNotIn("音乐卡片没有成功发出", sent_text)
        self.assertNotIn("没有形成可交付的文字结果", sent_text)
        self.assertEqual(gateway.music_calls, 0)
        self.assertNotIn("music_delivery_feedback_result", result)
        self.assertEqual(gateway.delivery_notes, [])

    def test_route_never_performs_hidden_music_voice_fallback(self) -> None:
        class RecoveredMusicGateway(FakeQQGateway):
            def __init__(self) -> None:
                super().__init__()
                self.delivery_notes: list[str] = []
                self.music_calls = 0

            def send_music_cards(self, context, tool_events):
                self.music_calls += 1
                return {
                    "ok": True,
                    "status": "fallback_sent",
                    "count": 1,
                    "card_count": 0,
                    "fallback_count": 1,
                    "results": [
                        {
                            "ok": True,
                            "card_ok": False,
                            "delivery_surface": "voice_fallback",
                            "track_id": "30352891",
                        }
                    ],
                }

            def add_delivery_note(self, session_id: str, note: str) -> None:
                self.delivery_notes.append(note)

        class FakeEngine:
            def process_turn_stream(self, payload: dict):
                yield {
                    "type": "final_ui",
                    "payload": {
                        "reply_medium": "text",
                        "speech": "我已经找到这首歌，正在尝试交付。",
                        "speech_segments": ["我已经找到这首歌，正在尝试交付。"],
                        "tool_events": [
                            {
                                "type": "music_share_ready",
                                "send_to_user": True,
                                "client_mode": "qq_text",
                                "music": {"platform": "netease_music", "track_id": "30352891"},
                            }
                        ],
                    },
                }

        gateway = RecoveredMusicGateway()
        result = _process_qq_turn_streaming(
            engine=FakeEngine(),
            qq_gateway=gateway,
            context=SimpleNamespace(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                character_pack_id="",
                reply_mode="text",
            ),
            turn_payload={"message": "推一首歌"},
            config_module=SimpleNamespace(
                QQ_STREAM_REPLIES_ENABLED=False,
                QQ_STREAM_IMMEDIATE_SEGMENTS=0,
                QQ_REPLY_MAX_SEGMENTS=8,
                QQ_VOICE_MAX_SEGMENTS=3,
                QQ_VOICE_MAX_TEXT_CHARS=280,
            ),
        )

        sent_text = repr(gateway.text_sends)
        self.assertIn("正在尝试交付", sent_text)
        self.assertNotIn("改用 QQ 语音", sent_text)
        self.assertNotIn("音乐卡片没有成功发出", sent_text)
        self.assertEqual(gateway.music_calls, 0)
        self.assertNotIn("music_delivery_feedback_result", result)
        self.assertEqual(gateway.delivery_notes, [])


if __name__ == "__main__":
    unittest.main()
