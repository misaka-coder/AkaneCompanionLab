"""Voice from <line>/<say> survives final-reply repair on QQ, streaming and sync.

The QQ voice bridge only synthesizes what the shipped protocol put in
``utterances``: one reply that keeps the client's own fields delivers text,
voice and emotion from the same frame, while a frame reduced to display text
can only deliver text. These tests pin that correspondence across the normal
reply, the after-tool tail, the repair path, and a turn whose reply was already
partly delivered. Standard library and existing fixtures only, so they run
without the TTS plugin install.
"""

from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import json
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from companion_v01.channels.qq.delivery.replies import _send_qq_delivery
from companion_v01.channels.qq.delivery.stream import _filter_unsent_reply_messages
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext, default_capabilities_for_mode
from companion_v01.agent.generation.constants import GENERATION_EXTERNAL_TEXT_FEEDBACK
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.model_runtime.contracts import ChatJSONResult, ChatJSONStreamResult, ChatTextResult
from companion_v01.model_runtime.failures import ModelFailure
from companion_v01.model_runtime.parsing import json_has_external_text
from companion_v01.replies.client_projection import OutputAdapterRegistry
from companion_v01.replies.streaming.markup import LineMarkupStream
from companion_v01.replies.streaming.replay import VoiceEventReplay
from companion_v01.replies.utterances import voice_segments
from tests.generation_retry_fixtures import account_scripted_llm

UNITS = [
    {"emotion": "happy", "style": "明るく元気に", "text": "查完了，结论是这样。", "say": "調べ終わりました。結論はこうです。"},
    {"style": "落ち着いて", "text": "报告放在工作区里了。", "say": "レポートは作業ディレクトリに置きました。"},
]
TAIL_UNITS = [{"style": "落ち着いて", "text": "剩下的部分也写好了。", "say": "残りの部分も書き終えました。"}]


def _drain(generator):
    events = []
    while True:
        try:
            events.append(next(generator))
        except StopIteration as stop:
            return events, stop.value


def _default_context(**overrides) -> dict:
    context = {
        "system_prompt": "full system prompt",
        "user_prompt": "full projected user prompt",
        "fallback": {"speech": "", "tool_call": None},
        "assistant_output_format": "character_markup",
        "voice_output_enabled": True,
        "visual_defaults": {
            "emotion": "normal",
            "outfit": "default",
            "major": "日常",
            "minor": "房间",
            "background": "room",
            "bgm": "",
        },
        "debug_enabled": False,
        "allow_tool_call": True,
        "native_tools": [{"type": "function", "function": {"name": "run_command"}}],
        "native_tool_choice": "auto",
        "system_extra_blocks": ["large context"],
        "history_turns": [{"role": "user", "content": "large history"}],
        "ephemeral_turns": [],
        "post_user_turns": [],
        "prompt_audit_sections": [],
        "prompt_scope": "",
    }
    context.update(overrides)
    return context


def lines_markup(units) -> str:
    lines = []
    for unit in units:
        attrs = "".join(f' {key}="{unit[key]}"' for key in ("emotion", "style") if unit.get(key))
        text, say = unit["text"], unit.get("say")
        lines.append(f'<line{attrs}>{text}' + (f'<say>{say}</say>' if say is not None else "") + '</line>')
    return "".join(lines)


def after_tool_context():
    """A completed native assistant/tool pair, not a body-level pending call."""
    return _default_context(post_user_turns=[
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_run_command", "type": "function", "function": {
                "name": "run_command", "arguments": '{"command":"git status --short"}',
            },
        }]},
        {"role": "tool", "tool_call_id": "call_run_command", "content": "run_command finished"},
    ])


def after_tool_repair_llm():
    return FakeLLM([
        {"parsed": {}, "raw_text": '<line emotion="happy"', "fallback_used": True},
        streamed_reply(UNITS),
    ])


def reply_frame(units=None, *, emotion="happy") -> dict:
    """Frame shape the real pipeline produces for one protocol-shaped reply."""
    return {
        "emotion": emotion,
        "utterances": [dict(unit) for unit in (units if units is not None else UNITS)],
        "speech": "".join(unit["text"] for unit in (units if units is not None else UNITS)),
    }


def streamed_reply(units, *, error="", raw=None):
    wire = raw if raw is not None else lines_markup(units) + '<meta>{"memory_metadata":{}}</meta>'
    tap = LineMarkupStream(expect_voice=True)
    events = tap.feed(wire) + tap.finish()
    return {"parsed": tap.to_payload(), "raw_text": wire, "error": error, "stream_events": events,
            "failure": ModelFailure("connection") if error else None}


def merged_reply():
    """Exercise only canonical merging; a published failed stream cannot resume."""
    return build_engine(FakeLLM([]))._merge_streamed_reply(
        reply_frame(TAIL_UNITS), delivered_segments=[UNITS[0]["text"]],
        delivered_utterances=[UNITS[0]],
    )


class FakeLLM:
    """Answers a scripted sequence of raw wire replies on either transport."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.text_calls = 0
        self.stream_calls: list[dict] = []
        self.nonstream_calls: list[dict] = []
        self.metrics: list[str] = []

    @staticmethod
    def snapshot_metrics() -> dict:
        return {}

    def record_metric(self, name: str) -> None:
        self.metrics.append(name)

    def _next(self, kwargs, *, stream=False):
        if len(self.calls) >= len(self.replies):
            raise AssertionError("unexpected request after scripted replies were consumed")
        reply = self.replies[len(self.calls)]
        self.calls.append(dict(kwargs))
        (self.stream_calls if stream else self.nonstream_calls).append(dict(kwargs))
        return reply

    @staticmethod
    def _result(reply, result_type):
        allowed = {field.name for field in fields(result_type) if field.init}
        values = {key: value for key, value in reply.items() if key in allowed}
        if result_type is ChatJSONStreamResult:
            values = {"elapsed_ms": 0.0, "error": "", "latest_emotion": "",
                      "latest_speech": str(reply["parsed"].get("speech") or ""), **values}
        return result_type(**values)

    def call_chat_json_result(self, **kwargs):
        return self._result(self._next(kwargs), ChatJSONResult)

    def stream_chat_json(self, **kwargs):
        reply = self._next(kwargs, stream=True)
        for event in reply.get("stream_events", ()):
            yield event
        return self._result(reply, ChatJSONStreamResult)

    def call_chat_text(self, **_kwargs):
        self.text_calls += 1
        return ChatTextResult(text="", raw_text="")


def build_engine(llm, *, context=None, mode=ClientMode.QQ_TEXT) -> AkaneMemoryEngine:
    engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
    engine.llm = account_scripted_llm(llm)
    engine.resource_manifest = None
    engine._prepare_generation_context = lambda **_kwargs: dict(context or _default_context())
    engine._build_memcore_request_observer = lambda **_kwargs: None
    engine._resolve_turn_speaker_identity = lambda *_args, **_kwargs: {"assistant_name": "塞西莉亚"}
    engine._attach_memory_annotation_truth = lambda *_args, **_kwargs: None
    engine._attach_tool_execution_receipts = lambda *_args, **_kwargs: None
    engine._resolve_client_protocol_context = lambda _payload: ClientProtocolContext(
        requested_mode=mode,
        effective_mode=mode,
        capabilities=(*default_capabilities_for_mode(mode), "speech_units_v1"),
    )
    engine._get_persona_card_service = lambda: None
    engine._get_output_adapter_registry = lambda: OutputAdapterRegistry()
    engine._normalize_model_output = AkaneMemoryEngine._normalize_model_output.__get__(
        engine, AkaneMemoryEngine
    )
    return engine


def run_stream(engine, **overrides):
    return _drain(
        engine._stream_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_87",
                profile_user_id="qq_group_shared_87",
                user_message="看看仓库",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                **overrides,
            ),
        )
    )


def run_nonstream(engine):
    return engine._generate_model_response(
        inputs=ContextRequest(
            session_id="qq_group_shared_87",
            profile_user_id="qq_group_shared_87",
            user_message="看看仓库",
            recent_raw=[],
            confirmed_snippets=[],
            now_ts=0,
        ),
    )


class LegacyJsonClassificationTests(unittest.TestCase):
    """Fallback still recognizes legacy JSON; it isn't the character wire format."""

    def test_unclosed_document_is_not_external_text(self):
        for raw in (
            '{"emotion":"happy","utterances":[{"text":"a","say":"b"},{"text":"c","say":"d"}]',
            '{"emotion":"happy","utterances":[{"text":"a","say":"b"},{"text":"c","s',
            '{"emotion":"normal","speech":"仓库看完了。","tool_call":{"type":"pending"',
        ):
            with self.subTest(raw=raw):
                self.assertFalse(json_has_external_text(raw))

    def test_plain_object_and_fence_and_real_prose_keep_their_meaning(self):
        raw = '{"speech":"正文。","memory_metadata":{}}'
        self.assertFalse(json_has_external_text(raw))
        self.assertFalse(json_has_external_text("```json\n" + raw + "\n```"))

    def test_large_damaged_object_decodes_only_at_the_root_boundary(self):
        raw = '{"items":[' + ','.join('{"id":1,"metadata":{"tag":"sample"}}' for _ in range(300))
        decoder = json.JSONDecoder.raw_decode
        with patch.object(json.JSONDecoder, "raw_decode", autospec=True, side_effect=decoder) as decode:
            self.assertFalse(json_has_external_text(raw))
        self.assertEqual(decode.call_count, 2, "one full parse and one root candidate; no inner-object scans")

    def test_tool_examples_and_nested_fields_are_not_pending_calls(self):
        for example in (
            "工具示例：{'tool_call': {'type': 'web_search'}}。",
            '字段示例："tool_call": {"type":"web_search"}。',
            '这里有转义符 \\ 和括号 { [ ] }。',
        ):
            raw = (lines_markup([{**UNITS[0], "text": example}])
                   + '<meta>{"memory_metadata":{"tool_call":{"example":true}}}</meta>')
            for runner in (run_nonstream, lambda e: run_stream(e)[1]):
                with self.subTest(example=example, runner=runner):
                    llm = FakeLLM([streamed_reply([], raw=raw)])
                    frame = runner(build_engine(llm))
                    self.assertEqual(len(llm.calls), 1)
                    self.assertEqual(llm.text_calls, 0)
                    self.assertNotIn("_transient_final_failure", frame)
                    self.assertEqual(frame["utterances"][0]["text"], example)

    def test_document_boundary_recognizes_external_prose(self):
        self.assertTrue(
            json_has_external_text(
                "验收结论如下。\n" + json.dumps({"emotion": "happy", "speech": "好的"}, ensure_ascii=False)
            )
        )
        self.assertTrue(
            json_has_external_text(
                json.dumps({"emotion": "happy", "speech": "好的"}, ensure_ascii=False) + "\n另外补一句。"
            )
        )


class RepairKeepsTheClientContractTests(unittest.TestCase):
    """The repair turn must not trade the client's fields away."""

    def test_legacy_external_text_retry_asks_for_current_markup_and_say(self):
        report = "项目路径：/work/plugin；测试 42/42；端口 8899。"
        llm = FakeLLM([
            {"parsed": {"speech": "验收通过。"}, "raw_text": report + '\n{"speech":"验收通过。"}'},
            streamed_reply(UNITS),
        ])
        frame = run_nonstream(build_engine(llm))

        self.assertEqual(len(llm.calls), 2, "one same-context repair turn")
        retry_prompt = llm.calls[1]["user_prompt"]
        self.assertTrue(retry_prompt.endswith(GENERATION_EXTERNAL_TEXT_FEEDBACK))
        self.assertIn('<line emotion="...">...</line>', retry_prompt)
        self.assertIn("<say>...</say>", retry_prompt)
        self.assertNotIn("把所有要发给用户的文字都放进 speech", retry_prompt)

        self.assertEqual(frame["emotion"], "happy")
        self.assertEqual([unit["say"] for unit in frame["utterances"]], [unit["say"] for unit in UNITS])
        self.assertEqual([unit["style"] for unit in frame["utterances"]], [unit["style"] for unit in UNITS])
        self.assertEqual(frame["speech"], "".join(unit["text"] for unit in UNITS))
        segments = voice_segments(frame["utterances"], default_emotion=frame["emotion"])
        self.assertTrue(segments)
        # Every sentence of every say is spoken, in order, with its own display
        # text and style attached; nothing is dropped or invented.
        self.assertEqual("".join(segment["text"] for segment in segments),
                         "".join(unit["say"] for unit in UNITS))
        self.assertEqual([segment["display_text"] for segment in segments],
                         [UNITS[0]["text"], UNITS[0]["text"], UNITS[1]["text"]])
        self.assertEqual([segment["style"] for segment in segments],
                         [UNITS[0]["style"], UNITS[0]["style"], UNITS[1]["style"]])
        self.assertEqual(segments[0]["emotion"], "happy")

    def test_damaged_units_reply_is_delivered_once_with_its_voice(self):
        raw = lines_markup([UNITS[0]]) + '<line>报告放在工作区里了。<sa'
        for label, runner in (("nonstream", run_nonstream), ("stream", lambda e: run_stream(e)[1])):
            with self.subTest(transport=label):
                llm = FakeLLM([streamed_reply(UNITS, raw=raw)])
                frame = runner(build_engine(llm))
                self.assertEqual(len(llm.calls), 1, "no repair turn for a damaged but usable reply")
                self.assertEqual([unit["say"] for unit in frame["utterances"]], [UNITS[0]["say"], None])
                self.assertEqual(voice_segments(frame["utterances"]), voice_segments([UNITS[0]]))


class ToolTailAndPartialDeliveryTests(unittest.TestCase):
    """After tool work and after a partly delivered reply, voice still matches."""

    def test_after_tool_tail_reply_keeps_its_speech_units(self):
        llm = after_tool_repair_llm()
        context = after_tool_context()
        frame = run_nonstream(build_engine(llm, context=context))

        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(llm.calls[0]["post_user_turns"], context["post_user_turns"])
        self.assertEqual(llm.calls[1]["post_user_turns"], context["post_user_turns"])
        self.assertEqual(llm.text_calls, 0)
        self.assertEqual([unit["say"] for unit in frame["utterances"]], [unit["say"] for unit in UNITS])
        self.assertEqual(frame["emotion"], "happy")
        self.assertNotIn("_transient_final_failure", frame)

    def assert_published_partial_stops(self, llm, events, frame):
        self.assertEqual(len(llm.stream_calls), 1)
        self.assertEqual(llm.nonstream_calls, [])
        self.assertEqual(llm.text_calls, 0)
        self.assertEqual(len(llm.calls), 1, "later scripted replies must remain unconsumed")
        self.assertEqual(events[-1], {"type": "stream_error", "message": "partial_not_resumable", "partial": {}})
        self.assertFalse(any(event["type"] in {"speech_reset", "turn_progress"} for event in events))
        self.assertTrue(frame["_transient_final_failure"])
        self.assertEqual(frame["_service_failure"]["reason"], "model_response_incomplete")
        self.assertIsNone(frame["tool_call"])

    def test_published_legacy_partial_stops_without_tail_or_duplicate_text(self):
        llm = FakeLLM([
            {"parsed": {"speech": "查完了，结论是这样。"}, "raw_text": '查完了，结论是这样。',
             "error": "connection reset", "failure": ModelFailure("connection"), "stream_events": [
                 {"type": "speech_chunk", "text": "查完了，结论是这样。"},
                 {"type": "speech_segment", "index": 0, "text": "查完了，结论是这样。"},
             ]},
            streamed_reply(TAIL_UNITS),
        ])
        events, frame = run_stream(build_engine(llm))

        self.assert_published_partial_stops(llm, events, frame)
        self.assertNotIn("utterances", frame, "legacy text is not evidence of translated voice")
        self.assertEqual(frame["speech"], UNITS[0]["text"])
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_segment"], [UNITS[0]["text"]])
        self.assertEqual(_filter_unsent_reply_messages([frame["speech"]], [UNITS[0]["text"]]), [])

    def test_unpublished_format_repair_retains_voice_and_freezes_request_prefix(self):
        llm = FakeLLM([
            {"parsed": {}, "raw_text": '<line emotion="happy"', "fallback_used": True},
            streamed_reply(UNITS),
        ])
        images = [{"url": "https://example.test/image.png"}]
        events, frame = run_stream(build_engine(llm), native_user_images=images)
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(len(llm.stream_calls), 2)
        self.assertEqual(llm.nonstream_calls, [])
        self.assertEqual(llm.text_calls, 0)
        self.assertTrue(all(call["markup_output"] and call["expect_voice"] for call in llm.stream_calls))
        self.assertEqual(frame["utterances"], [UNITS[0], {**UNITS[1], "emotion": "happy"}])
        self.assertEqual("".join(v["text"] for v in voice_segments(frame["utterances"])),
                         "".join(unit["say"] for unit in UNITS))
        self.assertEqual(frame["speech"].count(UNITS[0]["text"]), 1)
        self.assertEqual(llm.calls[0]["user_images"], images)
        for key in llm.calls[0].keys() - {"user_prompt"}:
            self.assertEqual(llm.calls[0][key], llm.calls[1][key], key)
        self.assertTrue(llm.calls[1]["user_prompt"].startswith(llm.calls[0]["user_prompt"]))
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_segment"],
                         [unit["text"] for unit in UNITS])

    def test_canonical_merge_of_replayed_prefix_does_not_duplicate_voice_or_text(self):
        # Pure reconciliation helper, not permission to restart a failed stream.
        engine = build_engine(FakeLLM([]))
        frame = engine._merge_streamed_reply(
            reply_frame([UNITS[0], *TAIL_UNITS]), delivered_segments=[UNITS[0]["text"]],
            delivered_utterances=[UNITS[0]],
        )
        self.assertEqual([u["text"] for u in frame["utterances"]], [UNITS[0]["text"], TAIL_UNITS[0]["text"]])
        self.assertEqual([u["say"] for u in frame["utterances"]], [UNITS[0]["say"], TAIL_UNITS[0]["say"]])

    def test_canonical_merge_retains_legacy_text_and_each_committed_voice(self):
        engine = build_engine(FakeLLM([]))
        first = engine._merge_streamed_reply(reply_frame([UNITS[0]]), delivered_segments=["开头的文字。"])
        frame = engine._merge_streamed_reply(reply_frame(TAIL_UNITS),
            delivered_segments=first["speech_segments"], delivered_utterances=first["utterances"])
        self.assertEqual([u["say"] for u in frame["utterances"]], [None, UNITS[0]["say"], TAIL_UNITS[0]["say"]])
        self.assertEqual(frame["speech"].count("开头的文字。"), 1)
        self.assertEqual([u["text"] for u in frame["utterances"]],
                         ["开头的文字。", UNITS[0]["text"], TAIL_UNITS[0]["text"]])

    def test_canonical_merge_keeps_available_voice_without_translating_plain_text(self):
        engine = build_engine(FakeLLM([]))
        frame = engine._merge_streamed_reply({"speech": "补充说明。", "emotion": "normal"},
            delivered_segments=[UNITS[0]["text"]], delivered_utterances=[UNITS[0]])
        self.assertEqual([u["say"] for u in frame["utterances"]], [UNITS[0]["say"], None])
        self.assertEqual(frame["utterances"][-1]["text"], "补充说明。")

    def test_interrupted_say_keeps_committed_audio_without_inventing_its_tail(self):
        raw = '<line style="calm">先说这句。<say>こんにちは。まだ途中'
        llm = FakeLLM([streamed_reply([], raw=raw, error="connection reset"), streamed_reply(TAIL_UNITS)])
        events, frame = run_stream(build_engine(llm))
        self.assert_published_partial_stops(llm, events, frame)
        self.assertEqual(frame["utterances"][0]["say"], "こんにちは。")
        self.assertEqual([e["text"] for e in events if e["type"] == "voice_segment"], ["こんにちは。"])
        self.assertNotIn("まだ途中", "".join(v["text"] for v in voice_segments(frame["utterances"])))

    def test_published_units_partial_preserves_voice_without_consuming_replayed_reply(self):
        llm = FakeLLM([streamed_reply([UNITS[0]], error="connection reset"),
                       streamed_reply([UNITS[0], *TAIL_UNITS])])
        events, frame = run_stream(build_engine(llm))
        self.assert_published_partial_stops(llm, events, frame)
        self.assertEqual(frame["utterances"], [UNITS[0]])
        self.assertEqual(frame["speech"], UNITS[0]["text"])
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_segment"], [UNITS[0]["text"]])
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "voice_segment"), UNITS[0]["say"])

    def test_final_voice_replay_matches_across_attempts_and_preserves_repetition(self):
        replay = VoiceEventReplay()
        preface = voice_segments([{"text": "准备。", "say": "準備します。", "style": "calm"}])
        original = voice_segments([UNITS[0]])
        tail = voice_segments(TAIL_UNITS)
        for stage in (preface, original, tail):
            replay.begin_stage()
            for event in stage:
                self.assertIsNotNone(replay.accept(event))
        final = voice_segments([UNITS[0], *TAIL_UNITS, TAIL_UNITS[0]])
        replay.begin_final(final)
        remaining = [accepted for event in final if (accepted := replay.accept(event)) is not None]
        self.assertEqual([event["text"] for event in remaining], [TAIL_UNITS[0]["say"]])


class QQDeliveryCorrespondenceTests(unittest.TestCase):
    """Text, voice and emotion come from the same frame, once."""

    class Gateway:
        def __init__(self):
            self.text_sends: list[list[str]] = []
            self.voice_sends: list[str] = []
            self.emotion_sends: list[str] = []

        def resolve_reply_mode(self, _session_id: str) -> str:
            return "auto"

        def send_replies(self, _context, messages):
            clean = [str(item).strip() for item in messages if str(item).strip()]
            self.text_sends.append(clean)
            return {"ok": bool(clean), "count": len(clean),
                    "results": [{"ok": True, "message": item} for item in clean]}

        def send_voice(self, _context, *, audio_path: str, name: str = ""):
            self.voice_sends.append(audio_path)
            return {"ok": Path(audio_path).exists(), "file": audio_path}

        def send_reply(self, _context, message: str):
            clean = str(message or "").strip()
            self.text_sends.append([clean] if clean else [])
            return {"ok": bool(clean), "message": clean}

    def delivery(self, frame, *, mode="both", gateway=None, recorded=None, context=None):
        gateway = gateway or self.Gateway()
        messages = [unit["text"] for unit in frame.get("utterances") or []] or [frame["speech"]]
        patcher = (
            patch("companion_v01.channels.qq.turns.reply_audio._synthesize_qq_voice_file", side_effect=recorded)
            if recorded is not None else patch("companion_v01.channels.qq.turns.reply_audio._synthesize_qq_voice_file")
        )
        with patcher as synth:
            result = _send_qq_delivery(
                engine=SimpleNamespace(),
                qq_gateway=gateway,
                context=context or SimpleNamespace(profile_user_id="qq_group_shared_87",
                                                   session_id="qq-session",
                                                   character_pack_id="cecilia", reply_mode=mode),
                frame=frame,
                reply_messages=messages,
                unsent_reply_messages=messages,
                streamed_messages=[],
                config_module=SimpleNamespace(),
                settings=None,
            )
        return result, gateway, synth

    def test_normal_reply_sends_one_text_and_one_voice_from_the_same_units(self):
        with tempfile.TemporaryDirectory() as directory:
            calls: list[dict] = []
            audio = Path(directory) / "reply.wav"
            audio.write_bytes(b"RIFF-wav")

            def synthesize(**kwargs):
                calls.append(kwargs)
                return {"ok": True, "path": str(audio), "media_type": "audio/wav",
                        "provider": "gpt_sovits", "emotion": kwargs.get("emotion", ""),
                        "tts_profile_user_id": "master"}

            frame = reply_frame()
            result, gateway, _ = self.delivery(frame, recorded=synthesize)

        self.assertTrue(result["ok"], result)
        self.assertEqual(gateway.text_sends, [[unit["text"] for unit in UNITS]])
        self.assertEqual(len(gateway.voice_sends), 1)
        self.assertEqual(result["delivery"]["voice_reason"], "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["utterances"], frame["utterances"])
        self.assertEqual(calls[0]["emotion"], "happy")

    def test_after_tool_tail_frame_ships_text_voice_and_emotion_once(self):
        llm = after_tool_repair_llm()
        frame = run_nonstream(build_engine(llm, context=after_tool_context()))
        self.assertEqual(len(llm.nonstream_calls), 2)
        self.assertEqual(llm.text_calls, 0)
        with tempfile.TemporaryDirectory() as directory:
            calls: list[dict] = []
            audio = Path(directory) / "reply.wav"
            audio.write_bytes(b"RIFF-wav")

            def synthesize(**kwargs):
                calls.append(kwargs)
                return {"ok": True, "path": str(audio), "media_type": "audio/wav", "provider": "gpt_sovits",
                        "emotion": kwargs.get("emotion", ""), "tts_profile_user_id": "master"}

            result, gateway, _ = self.delivery(frame, recorded=synthesize)

        self.assertTrue(result["ok"], result)
        self.assertEqual(gateway.text_sends, [[unit["text"] for unit in UNITS]])
        self.assertEqual(len(gateway.voice_sends), 1)
        self.assertEqual([unit["say"] for unit in calls[0]["utterances"]], [unit["say"] for unit in UNITS])
        self.assertEqual(calls[0]["emotion"], frame["emotion"])

    def test_canonical_merged_frame_sends_only_unsent_text_but_the_whole_voice(self):
        # Delivery reconciles an existing complete frame; no failed provider is restarted.
        frame = merged_reply()
        tail_messages = [unit["text"] for unit in TAIL_UNITS]
        with tempfile.TemporaryDirectory() as directory:
            calls: list[dict] = []
            audio = Path(directory) / "reply.wav"
            audio.write_bytes(b"RIFF-wav")

            def synthesize(**kwargs):
                calls.append(kwargs)
                return {"ok": True, "path": str(audio), "media_type": "audio/wav", "provider": "gpt_sovits",
                        "emotion": kwargs.get("emotion", ""), "tts_profile_user_id": "master"}

            gateway = self.Gateway()
            with patch("companion_v01.channels.qq.turns.reply_audio._synthesize_qq_voice_file", side_effect=synthesize):
                result = _send_qq_delivery(
                    engine=SimpleNamespace(),
                    qq_gateway=gateway,
                    context=SimpleNamespace(profile_user_id="qq_group_shared_87", session_id="qq-session",
                                            character_pack_id="cecilia", reply_mode="both"),
                    frame=frame,
                    reply_messages=list(frame["speech_segments"]),
                    unsent_reply_messages=tail_messages,
                    streamed_messages=["查完了，结论是这样。"],
                    config_module=SimpleNamespace(),
                    settings=None,
                )

        self.assertTrue(result["ok"], result)
        self.assertEqual(gateway.text_sends, [tail_messages])
        self.assertEqual(len(gateway.voice_sends), 1)
        self.assertEqual([unit["say"] for unit in calls[0]["utterances"]],
                         [UNITS[0]["say"], TAIL_UNITS[0]["say"]])

    def test_frame_without_the_client_fields_reports_the_real_reason_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cecilia").mkdir()
            (root / "cecilia/character.json").write_text(json.dumps({"speech_output": {
                "enabled": True, "language": "日语", "default_style": "calm",
                "styles": {"calm": {"profile_id": "cecilia_calm"}}}}), encoding="utf-8")
            engine = SimpleNamespace(desktop_pet_character_resources=SimpleNamespace(characters_dir=root))
            for mode in ("voice", "both"):
                with self.subTest(mode=mode), patch(
                    "companion_v01.channels.qq.turns.reply_audio.synthesize_tts_resolution", new_callable=AsyncMock
                ) as synth:
                    gateway = self.Gateway()
                    result = _send_qq_delivery(
                        engine=engine,
                        qq_gateway=gateway,
                        context=SimpleNamespace(profile_user_id="master", session_id="group",
                                                character_pack_id="cecilia", reply_mode=mode),
                        frame={"emotion": "happy", "speech": "这次只送出了文字。"},
                        reply_messages=["这次只送出了文字。"],
                        unsent_reply_messages=["这次只送出了文字。"],
                        streamed_messages=[],
                        config_module=SimpleNamespace(DATA_DIR=root),
                        settings=None,
                    )
                    synth.assert_not_awaited()
                    self.assertEqual(gateway.text_sends, [["这次只送出了文字。"]])
                    self.assertEqual(gateway.voice_sends, [])
                    self.assertEqual(result["delivery"]["voice_reason"], "speech_units_required")
                    self.assertEqual(result["voice_result"]["count"], 0)
                    self.assertFalse(result["voice_result"]["ok"])


if __name__ == "__main__":
    unittest.main()
