from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.replies.streaming.markup import LineMarkupStream


class LLMRuntimeStreamTests(unittest.TestCase):
    def test_stream_timing_separates_preparation_reasoning_and_text_without_logging_content(self) -> None:
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                runtime = LLMRuntime.__new__(LLMRuntime)
                clock = [10.0]
                def build_request(**_kwargs):
                    clock[0] = 15.0
                    return {"extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "max"},
                        "messages": [{"role": "user", "content": "private user prompt"}]}
                def chunks():
                    clock[0] = 17.0
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=""))])
                    clock[0] = 18.0
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                        content="", reasoning_content="private provider reasoning"))])
                    if cancelled:
                        clock[0] = 20.0
                        raise ModelRequestCancelled("test cancellation")
                    clock[0] = 19.0
                    yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                        content='<line>private reply</line>'))])
                    clock[0] = 20.0
                runtime._build_completion_kwargs = build_request
                runtime._observe_completion_request = lambda **_kwargs: None
                runtime._persistent_turn_messages_from_payload = lambda **_kwargs: []
                runtime._create_completion = lambda **_kwargs: chunks()
                runtime._record_stream_cache_metrics = lambda *_args, **_kwargs: None
                runtime._close_stream = Mock()
                runtime._record_metric = lambda *_args, **_kwargs: None
                generator = runtime._stream_chat_json(bundle=SimpleNamespace(model="deepseek-flash"),
                    system_prompt="system", user_prompt="user", fallback={"speech": "fallback"},
                    temperature=0.0, prompt_cache_key="test:timing", markup_output=True)
                with patch("time.perf_counter", side_effect=lambda: clock[0]), \
                     patch("companion_v01.model_runtime.calls.streaming.logger.info") as info:
                    if cancelled:
                        with self.assertRaises(ModelRequestCancelled):
                            list(generator)
                    else:
                        list(generator)
                runtime._close_stream.assert_called_once()
                info.assert_called_once()
                message = info.call_args.args[0] % info.call_args.args[1:]
                self.assertIn("thinking=enabled effort=max", message)
                self.assertIn("first_chunk_ms=2000.0 first_reasoning_ms=3000.0", message)
                self.assertIn("first_text_ms=None" if cancelled else "first_text_ms=4000.0", message)
                self.assertIn("stream_ms=5000.0", message)
                self.assertIn("status=cancelled" if cancelled else "status=completed", message)
                self.assertNotIn("private", message)

    def test_closed_line_reaches_delivery_before_metadata(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed('<li')
        self.assertFalse(events)
        events += tap.feed('ne>😊第一句？！')
        self.assertFalse([e for e in events if e["type"] == "speech_segment"])
        events += tap.feed('</line>')
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_unit_text"], ["😊第一句？！"])
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_segment"], ["😊第一句？！"])
        self.assertEqual(tap.latest_speech, "😊第一句？！")
        self.assertEqual(tap.delivered_speech, "😊第一句？！")
        self.assertEqual(tap.feed('<meta>{"memory_metadata":{}}</meta>') + tap.finish(), [])

    @staticmethod
    def _sync_runtime(raw_text: str) -> LLMRuntime:
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._normalize_native_tools = lambda _tools: []
        runtime._create_completion = lambda **_kwargs: SimpleNamespace()
        runtime._build_completion_kwargs = lambda **_kwargs: {}
        runtime._record_cache_metrics = lambda *_args, **_kwargs: None
        runtime._extract_native_tool_calls = lambda *_args, **_kwargs: []
        runtime._note_truncation = lambda *_args, **_kwargs: None
        runtime._extract_text = lambda _response: raw_text
        runtime._record_metric = lambda *_args, **_kwargs: None
        runtime._note_parse_fallback = lambda *_args, **_kwargs: None
        return runtime

    def test_sync_character_reply_preserves_exact_provider_text(self) -> None:
        raw_text = ' \n<line emotion="happy">在的。</line>\n'
        runtime = self._sync_runtime(raw_text)

        result = runtime._call_json_result(
            bundle=SimpleNamespace(),
            system_prompt="system",
            user_prompt="user",
            fallback={"speech": "fallback"},
            temperature=0.0,
            prompt_cache_key="",
            markup_output=True,
        )

        self.assertEqual(result.parsed["speech"], "在的。")
        self.assertEqual(result.parsed["emotion"], "happy")
        self.assertEqual(result.parsed["utterances"], [
            {"text": "在的。", "emotion": "happy", "say": None, "style": ""},
        ])
        self.assertEqual(result.raw_text, raw_text)
        self.assertEqual(result.metadata_status, "missing")
        self.assertFalse(result.metadata_present)

    def test_sync_native_tool_progress_keeps_plain_and_current_format_text(self) -> None:
        calls = [{"type": "project_inspect", "query": "alpha"},
                 {"type": "project_inspect", "query": "beta"}]
        for raw_text in (
            "我先查一下。",
            '<line>我先查一下。<say>確認します。</say></line>'
            '<meta>{"memory_metadata":{"topic_terms":["只供入库"]}}</meta>',
        ):
            with self.subTest(raw_text=raw_text):
                runtime = self._sync_runtime(raw_text)
                runtime._extract_native_tool_calls = lambda *_args, **_kwargs: calls
                result = runtime._call_json_result(
                    bundle=SimpleNamespace(), system_prompt="system", user_prompt="user",
                    fallback={"speech": "fallback"}, temperature=0.0, prompt_cache_key="", markup_output=True,
                )

                self.assertEqual(result.parsed["speech"], "我先查一下。")
                self.assertEqual(result.parsed["_native_tool_calls"], calls)
                self.assertEqual(result.raw_text, raw_text)
                self.assertIsNone(result.parsed["tool_call"])
                self.assertNotIn("memory_metadata", result.parsed)
                self.assertFalse(result.fallback_used)

    def test_structured_native_progress_uses_display_text_and_keeps_complete_sentences(self) -> None:
        raw_text = (
            '<line>我先查一下。后半<say>不要展示的配音。</say></line>'
            '<meta>{"speech":"伪造投影。","memory_metadata":{"topic_terms":["不要展示的标注。"]}}</meta>'
        )
        self.assertEqual(LLMRuntime._native_preface_text_from_content(raw_text), "我先查一下。")
        self.assertEqual(LLMRuntime._native_preface_text_from_content('<silent/>'), "")

    def test_sync_model_metadata_object_is_accepted_even_when_empty(self) -> None:
        runtime = self._sync_runtime('<line>在的。</line><meta>{"memory_metadata":{}}</meta>')

        result = runtime._call_json_result(
            bundle=SimpleNamespace(),
            system_prompt="system",
            user_prompt="user",
            fallback={"speech": "fallback"},
            temperature=0.0,
            prompt_cache_key="",
            markup_output=True,
        )

        self.assertEqual(result.metadata_status, "accepted_model")
        self.assertTrue(result.metadata_present)

    def test_sync_parse_fallback_keeps_real_raw_separate_from_fallback(self) -> None:
        raw_text = '<li'
        runtime = self._sync_runtime(raw_text)

        result = runtime._call_json_result(
            bundle=SimpleNamespace(),
            system_prompt="system",
            user_prompt="user",
            fallback={"speech": "fallback"},
            temperature=0.0,
            prompt_cache_key="",
            markup_output=True,
        )

        self.assertEqual(result.parsed, {"speech": "fallback"})
        self.assertEqual(result.raw_text, raw_text)
        self.assertEqual(result.metadata_status, "missing")
        self.assertFalse(result.metadata_present)

    def test_emits_ui_event_before_display_from_split_markup(self) -> None:
        tap = LineMarkupStream()
        events = []
        chunks = [
            '<line emotion="ha',
            'ppy">喵呜，',
            '主人欢迎回来……',
            '课上辛苦啦！</line>',
        ]

        for chunk in chunks:
            events.extend(tap.feed(chunk))

        self.assertEqual(events[0]["type"], "speech_mode")
        self.assertEqual(events[1], {"type": "ui", "emotion": "happy"})
        speech_events = [event for event in events if event.get("type") == "speech_chunk"]
        self.assertEqual("".join(event["text"] for event in speech_events), "喵呜，主人欢迎回来……课上辛苦啦！")
        self.assertEqual(tap.latest_emotion, "happy")
        self.assertEqual(tap.latest_speech, "喵呜，主人欢迎回来……课上辛苦啦！")

    def test_external_report_before_line_is_not_lost_or_replaced(self) -> None:
        tap = LineMarkupStream()

        events = tap.feed(
            '项目路径：/work/plugin；测试 7/7。\n'
            '<line emotion="happy">验收通过。</line>'
        )
        events.extend(tap.finish())

        self.assertEqual([event["text"] for event in events if event["type"] == "speech_segment"],
                         ["项目路径：/work/plugin；测试 7/7。", "验收通过。"])
        self.assertEqual(tap.to_payload()["speech"], "项目路径：/work/plugin；测试 7/7。验收通过。")

    def test_meta_does_not_stream_legacy_speech_segments_without_lines(self) -> None:
        tap = LineMarkupStream()

        events = tap.feed('<meta>{"speech_segments":["第一句。","第二句。"]}</meta>')

        self.assertFalse([event for event in events if event.get("type", "").startswith("speech_")])
        self.assertEqual(tap.latest_speech, "")
        self.assertEqual(tap.finish(), [])

    def test_model_cannot_enable_voice_by_setting_a_delivery_field(self) -> None:
        tap = LineMarkupStream()

        events = tap.feed('<line emotion="happy">第一句。</line><meta>{"reply_medium":"voice"}</meta>')
        events += tap.finish()

        self.assertFalse(any(event.get("type") == "delivery_hint" for event in events))
        self.assertTrue(any(event.get("type") == "speech_chunk" for event in events))
        self.assertFalse(any(event.get("type") == "voice_segment" for event in events))
        self.assertEqual(tap.latest_speech, "第一句。")

    def test_metadata_speech_cannot_override_display_line(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed(
            '<line emotion="happy">第一句。</line><meta>{"speech":"伪造第一句。"}</meta>'
        )
        events.extend(tap.finish())

        segment_events = [event for event in events if event.get("type") == "speech_segment"]
        self.assertEqual([(event["index"], event["text"]) for event in segment_events], [(0, "第一句。")])
        self.assertEqual(tap.latest_speech, "第一句。")
        self.assertEqual(tap.to_payload()["speech"], "第一句。")

    def test_speech_stream_preserves_punctuation_clusters_and_more_than_three_segments(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed(
            '<line emotion="happy">哈啊？！真的吗。第一句。第二句！第三句？第四句。第五句。</line>'
        )
        events.extend(tap.finish())

        segment_events = [event for event in events if event.get("type") == "speech_segment"]
        self.assertEqual(
            [event["text"] for event in segment_events],
            ["哈啊？！", "真的吗。", "第一句。", "第二句！", "第三句？", "第四句。", "第五句。"],
        )
        self.assertEqual([event["index"] for event in segment_events], list(range(7)))

    def test_speech_stream_preserves_single_punctuation_segment(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed('<line emotion="normal">？</line>')
        events.extend(tap.finish())

        self.assertEqual([event["text"] for event in events if event["type"] == "speech_segment"], ["？"])

    def test_native_tool_preface_does_not_flush_incomplete_tail(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed('<line>文件整理好了，本</line>')
        events.extend(tap.finish(include_incomplete_remainder=False))

        self.assertEqual([event for event in events if event.get("type") == "speech_segment"], [])
        self.assertEqual(tap.delivered_speech, "")

    def test_native_tool_preface_keeps_completed_sentence_only(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed('<line>文件整理好了。本</line>')
        events.extend(tap.finish(include_incomplete_remainder=False))

        self.assertEqual(
            [event["text"] for event in events if event.get("type") == "speech_segment"],
            ["文件整理好了。"],
        )
        self.assertEqual(tap.delivered_speech, "文件整理好了。")

    def test_speech_stream_keeps_numbered_items_across_character_deltas(self) -> None:
        tap = LineMarkupStream()
        events = []
        raw = '<line emotion="normal">1. 第一条\n2. 第二条</line>'
        for character in raw:
            events.extend(tap.feed(character))
        events.extend(tap.finish())

        self.assertEqual(
            [event["text"] for event in events if event.get("type") == "speech_segment"],
            ["1. 第一条", "2. 第二条"],
        )

    def test_tool_field_in_metadata_does_not_cut_off_later_metadata_or_failure(self) -> None:
        for fail_at_end in (False, True):
            with self.subTest(fail_at_end=fail_at_end):
                runtime = LLMRuntime.__new__(LLMRuntime)
                runtime._build_completion_kwargs = lambda **_kwargs: {}
                runtime._record_cache_metrics = lambda _response, **_kwargs: None
                runtime._close_stream = Mock()
                runtime._capture_runtime_error = lambda *_args, **_kwargs: None
                prefix = '<line>我查一下。</line><meta>{"tool_call":{"type":"retrieve_memory","query":"扬州城"}'
                suffix = ',"memory_metadata":{},"status":"final"}</meta>'
                received = []

                def chunks():
                    for text in (prefix, suffix):
                        received.append(text)
                        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])
                    if fail_at_end:
                        raise RuntimeError("late stream failure")

                runtime._create_completion = lambda **_kwargs: chunks()
                generator = runtime._stream_chat_json(
                    bundle=SimpleNamespace(), system_prompt="system", user_prompt="user",
                    fallback={"speech": ""}, temperature=0.0, prompt_cache_key="test:markup-meta", markup_output=True,
                )
                while True:
                    try:
                        next(generator)
                    except StopIteration as exc:
                        result = exc.value
                        break

                self.assertEqual(received, [prefix, suffix])
                self.assertEqual(result.raw_text, prefix + suffix)
                self.assertEqual(result.parsed["status"], "final")
                self.assertEqual(result.metadata_status, "accepted_model")
                self.assertEqual(bool(result.error), fail_at_end)
                runtime._close_stream.assert_called_once()

    def test_meta_tool_field_does_not_preempt_later_native_tool_delta(self) -> None:
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._build_completion_kwargs = lambda **_kwargs: {}
        runtime._record_cache_metrics = lambda _response, **_kwargs: None
        runtime._close_stream = Mock()
        tools = [{"type": "function", "function": {
            "name": "native_read", "parameters": {"type": "object", "properties": {}},
        }}]
        raw = '<line>我查一下。未说完</line><meta>{"tool_call":{"type":"retired_action"}}</meta>'
        runtime._create_completion = lambda **_kwargs: iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=raw))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="", tool_calls=[
                SimpleNamespace(index=0, id="native_later", type="function", function=SimpleNamespace(
                    name="native_read", arguments="{}")),
            ]), finish_reason="tool_calls")]),
        ])
        generator = runtime._stream_chat_json(
            bundle=SimpleNamespace(), system_prompt="system", user_prompt="user",
            fallback={"speech": ""}, temperature=0.0, prompt_cache_key="test:late-native",
            native_tools=tools, markup_output=True,
        )
        while True:
            try:
                next(generator)
            except StopIteration as exc:
                result = exc.value
                break

        self.assertEqual(result.parsed["_native_tool_calls"][0]["type"], "native_read")
        self.assertEqual(result.parsed["speech"], "我查一下。")
        self.assertEqual(result.finish_reason, "tool_calls")
        self.assertFalse(result.error)
        self.assertFalse(result.partial_tool_arguments)
        runtime._close_stream.assert_called_once()

    def test_extract_text_flattens_content_blocks(self) -> None:
        runtime = object.__new__(LLMRuntime)

        text = runtime._flatten_message_content(
            [
                {"type": "text", "text": '<line emotion="normal">'},
                {"type": "text", "text": '在的。</line>'},
            ]
        )

        self.assertEqual(text, '<line emotion="normal">在的。</line>')

    def test_extract_json_uses_first_balanced_object(self) -> None:
        runtime = object.__new__(LLMRuntime)

        parsed = runtime._extract_json(
            '好的，JSON 如下：\n```json\n{"selected_ids":[1,2]}\n```\n{"ignored":true}'
        )

        self.assertEqual(parsed, {"selected_ids": [1, 2]})

    def test_truncated_line_closing_tag_is_not_displayed(self) -> None:
        tap = LineMarkupStream()
        events = tap.feed('<line emotion="happy">我听到啦，主人。</li') + tap.finish()
        self.assertEqual([event["text"] for event in events if event["type"] == "speech_segment"], ["我听到啦，主人。"])
        self.assertEqual(tap.to_payload()["emotion"], "happy")
        self.assertEqual(tap.to_payload()["speech"], "我听到啦，主人。")

    def test_stream_internal_json_tasks_do_not_emit_character_events(self) -> None:
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._build_completion_kwargs = lambda **_kwargs: {}
        raw_text = '{"selected_ids":[1,2]}'
        runtime._create_completion = lambda **_kwargs: iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=raw_text))]),
        ])
        stream = runtime._stream_chat_json(
            bundle=SimpleNamespace(), system_prompt="system", user_prompt="user",
            fallback={}, temperature=0.0, prompt_cache_key="test:internal-json",
        )
        with self.assertRaises(StopIteration) as completed:
            next(stream)
        self.assertEqual(completed.exception.value.parsed, {"selected_ids": [1, 2]})
        self.assertEqual(completed.exception.value.raw_text, raw_text)


if __name__ == "__main__":
    unittest.main()
