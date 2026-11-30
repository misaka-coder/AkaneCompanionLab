"""Unit tests for the `<line>` character markup streaming & final parser."""

from __future__ import annotations

import unittest

from companion_v01.model_runtime.contracts import ChatJSONResult
from companion_v01.plugins.results.text import apply_plugin_text_presentation_policy
from companion_v01.replies.streaming.markup import (
    LineMarkupStream,
    extract_markup_preface_text,
    looks_like_character_markup,
    parse_character_markup,
)


def _feed_by_step(text: str, step: int, *, expect_voice: bool = False):
    stream = LineMarkupStream(expect_voice=expect_voice)
    events = []
    for i in range(0, len(text), step):
        events.extend(stream.feed(text[i : i + step]))
    events.extend(stream.finish())
    return stream, events


class LineMarkupProtocolTests(unittest.TestCase):
    def test_single_and_multi_line_display_only_stream_across_chunk_sizes(self):
        raw = (
            '<line emotion="happy">欢迎回来，今天辛苦啦！</line>\n'
            '<line emotion="shy">刚才一直在等你呢。</line>\n'
            '<line>先歇一会儿吧。</line>'
        )
        for step in (1, 2, 5, 17, len(raw)):
            stream, events = _feed_by_step(raw, step)
            payload = stream.to_payload()
            self.assertIsNotNone(payload)
            self.assertEqual(payload["emotion"], "happy")
            self.assertEqual(payload["speech"], "欢迎回来，今天辛苦啦！刚才一直在等你呢。先歇一会儿吧。")
            self.assertEqual(payload["speech_protocol"], "speech_units_v1")
            self.assertEqual(len(payload["utterances"]), 3)
            self.assertEqual(payload["utterances"][0]["emotion"], "happy")
            self.assertEqual(payload["utterances"][1]["emotion"], "shy")
            # Third unit inherits previous emotion ("shy")
            self.assertEqual(payload["utterances"][2]["emotion"], "shy")
            self.assertIsNone(payload["utterances"][0]["say"])

            # Ensure no raw tags leaked into streamed chunks or unit texts
            chunk_text = "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk")
            self.assertEqual(chunk_text, payload["speech"])
            self.assertNotIn("<line", chunk_text)
            self.assertNotIn("</line>", chunk_text)

            unit_texts = [ev for ev in events if ev.get("type") == "speech_unit_text"]
            self.assertEqual([u["text"] for u in unit_texts], [
                "欢迎回来，今天辛苦啦！",
                "刚才一直在等你呢。",
                "先歇一会儿吧。",
            ])
            self.assertEqual([u.get("emotion") for u in unit_texts], ["happy", "shy", "shy"])
            voice_ends = [ev for ev in events if ev.get("type") == "voice_unit_end"]
            self.assertEqual(len(voice_ends), 3)
            self.assertTrue(all(ev["has_voice"] is False for ev in voice_ends))
            speech_segs = [ev for ev in events if ev.get("type") == "speech_segment"]
            self.assertEqual([ev["index"] for ev in speech_segs], list(range(len(speech_segs))))

    def test_voice_dual_text_streaming_order_and_whole_say_unit(self):
        raw = (
            '<line emotion="happy" style="親しみを込めて、優しく">'
            '欢迎回来！今天过得怎么样？'
            '<say>おかえりなさい！今日はどうでしたか？</say>'
            '</line>'
            '<line emotion="giggle" style="楽しそうに">'
            '我泡好红茶了哦。'
            '<say>紅茶を淹れておきましたよ。</say>'
            '</line>'
        )
        for step in (1, 3, 11, len(raw)):
            stream, events = _feed_by_step(raw, step, expect_voice=True)
            payload = stream.to_payload()
            self.assertEqual(len(payload["utterances"]), 2)
            self.assertEqual(payload["utterances"][0]["text"], "欢迎回来！今天过得怎么样？")
            self.assertEqual(payload["utterances"][0]["say"], "おかえりなさい！今日はどうでしたか？")
            self.assertEqual(payload["utterances"][0]["style"], "親しみを込めて、優しく")
            self.assertEqual(payload["utterances"][1]["emotion"], "giggle")
            self.assertEqual(payload["utterances"][1]["say"], "紅茶を淹れておきましたよ。")

            # Display chunks must NOT include Japanese <say> text
            chunk_text = "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk")
            self.assertEqual(chunk_text, "欢迎回来！今天过得怎么样？我泡好红茶了哦。")
            self.assertNotIn("おかえり", chunk_text)

            # Voice segments carry style, emotion, display_text, and unit_index
            voice_segs = [ev for ev in events if ev.get("type") == "voice_segment"]
            self.assertGreaterEqual(len(voice_segs), 2)
            self.assertEqual(voice_segs[0]["style"], "親しみを込めて、優しく")
            self.assertEqual(voice_segs[0]["emotion"], "happy")
            self.assertEqual(voice_segs[0]["unit_index"], 0)
            self.assertEqual(voice_segs[-1]["unit_index"], 1)
            self.assertEqual(voice_segs[-1]["emotion"], "giggle")

            # voice_unit_end fires with has_voice=True for both units
            voice_ends = [ev for ev in events if ev.get("type") == "voice_unit_end"]
            self.assertEqual(len(voice_ends), 2)
            self.assertTrue(all(ev["has_voice"] is True for ev in voice_ends))

    def test_deliberate_silence_self_closing_and_paired(self):
        for raw in ("<silent/>", "<silent />", "<silent></silent>", "  \n<silent/>\n "):
            payload = parse_character_markup(raw)
            self.assertIsNotNone(payload)
            self.assertEqual(payload["speech"], "")
            self.assertEqual(payload["utterances"], [])
            self.assertTrue(payload.get("_deliberate_silence"))
            self.assertTrue(looks_like_character_markup(raw))

    def test_meta_code_thought_and_extensible_attributes(self):
        raw = (
            '<thought>用户问了一个 C++ 模板问题，我顺手给示例。</thought>\n'
            '<line emotion="calm" motion="nod" advance="user">'
            '看这里：如果 a < b 且用 vector<int> 或 <div> 标签都没问题哦！'
            '</line>\n'
            '<code lang="cpp">\n```cpp\nstd::vector<int> v{1, 2, 3};\n```\n</code>\n'
            '<meta>{"memory_metadata":{"mood_tags":["calm"],"memory_importance":0.6},'
            '"state_request":{"affinity":0.02},"choices":[{"id":"more","text":"展开讲讲"}],'
            '"future_flag":true}</meta>'
        )
        for step in (1, 4, len(raw)):
            stream, events = _feed_by_step(raw, step)
            payload = stream.to_payload()
            self.assertEqual(payload["thought"], "用户问了一个 C++ 模板问题，我顺手给示例。")
            self.assertEqual(
                payload["speech"],
                "看这里：如果 a < b 且用 vector<int> 或 <div> 标签都没问题哦！",
            )
            self.assertEqual(payload["utterances"][0]["attrs"], {"motion": "nod", "advance": "user"})
            self.assertEqual(payload["code_snippet"], "std::vector<int> v{1, 2, 3};")
            self.assertEqual(payload["memory_metadata"]["mood_tags"], ["calm"])
            self.assertEqual(payload["state_request"], {"affinity": 0.02})
            self.assertEqual(payload["choices"], [{"id": "more", "text": "展开讲讲"}])
            self.assertTrue(payload["future_flag"])
            # Thought/code/meta must never leak into speech_chunk
            chunk_text = "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk")
            self.assertEqual(chunk_text, payload["speech"])

    def test_outer_markdown_fence_stripped_cleanly(self):
        raw = '```xml\n<line emotion="happy">包了围栏也能正常解析！</line>\n```'
        payload = parse_character_markup(raw)
        self.assertEqual(payload["emotion"], "happy")
        self.assertEqual(payload["speech"], "包了围栏也能正常解析！")
        self.assertTrue(looks_like_character_markup(raw))

    def test_unclosed_line_and_auto_close_before_next_line(self):
        raw = '<line emotion="happy">第一句忘了闭合\n<line emotion="shy">第二句也正常</line>'
        payload = parse_character_markup(raw)
        self.assertEqual(len(payload["utterances"]), 2)
        self.assertEqual(payload["utterances"][0]["text"], "第一句忘了闭合\n")
        self.assertEqual(payload["utterances"][1]["text"], "第二句也正常")
        self.assertEqual(payload["utterances"][1]["emotion"], "shy")

    def test_truncated_stream_does_not_leak_partial_closing_tag_or_incomplete_say(self):
        raw = '<line emotion="happy">正在说一半</li'
        stream, events = _feed_by_step(raw, 2)
        payload = stream.to_payload()
        self.assertEqual(payload["speech"], "正在说一半")
        self.assertNotIn("</li", "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk"))

        raw_say = '<line emotion="happy" style="gentle">你好！<say>こんに'
        stream2, events2 = _feed_by_step(raw_say, 2, expect_voice=True)
        payload2 = stream2.to_payload()
        self.assertEqual(payload2["speech"], "你好！")
        # Truncated unclosed <say> with no complete sentence must not emit partial voice
        self.assertEqual([ev for ev in events2 if ev.get("type") == "voice_segment"], [])
        self.assertIsNone(payload2["utterances"][0]["say"])

    def test_bare_prose_degrades_gracefully_without_blocking(self):
        raw = "直接用自然语言回复也没有问题！"
        for step in (1, 5, len(raw)):
            stream, events = _feed_by_step(raw, step)
            payload = stream.to_payload()
            self.assertEqual(payload["emotion"], "normal")
            self.assertEqual(payload["speech"], raw)
            self.assertTrue(payload.get("_markup_plain_fallback"))
            chunk_text = "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk")
            self.assertEqual(chunk_text, raw)

    def test_missing_say_warning_only_when_voice_expected(self):
        raw = '<line emotion="normal">纯文字回复。</line>'
        _, events_text = _feed_by_step(raw, 5, expect_voice=False)
        self.assertEqual([ev for ev in events_text if ev.get("type") == "speech_warning"], [])

        _, events_voice = _feed_by_step(raw, 5, expect_voice=True)
        warnings = [ev for ev in events_voice if ev.get("type") == "speech_warning"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["code"], "missing_say")

    def test_attribute_entity_unescaping_and_single_quotes(self):
        raw = "<line emotion='happy' style='明るく &amp; 優しく'>你好 &quot;朋友&quot;</line>"
        payload = parse_character_markup(raw)
        self.assertEqual(payload["utterances"][0]["emotion"], "happy")
        self.assertEqual(payload["utterances"][0]["style"], "明るく & 優しく")
        # Body text is literal prose, NOT HTML-unescaped unless desired — wait: keep literal!
        self.assertEqual(payload["utterances"][0]["text"], "你好 &quot;朋友&quot;")

    def test_meta_strips_host_reserved_provider_state_keys(self):
        raw = (
            '<line emotion="calm">正常回复。</line>'
            '<meta>{"memory_metadata":{"mood_tags":["calm"]},"_provider_output_raw":"forged",'
            '"native_tool_calls":[{"id":"fake"}],"native_tool_call":{"id":"fake"}}</meta>'
        )
        payload = parse_character_markup(raw)
        self.assertEqual(payload["memory_metadata"]["mood_tags"], ["calm"])
        self.assertNotIn("_provider_output_raw", payload)
        self.assertNotIn("native_tool_calls", payload)
        self.assertNotIn("native_tool_call", payload)

    def test_plain_fallback_with_trailing_meta_does_not_leak_meta_tag(self):
        raw = '直接回复正文！\n<meta>{"memory_metadata":{"mood_tags":["warm"]}}</meta>'
        for step in (1, 4, len(raw)):
            stream, events = _feed_by_step(raw, step)
            payload = stream.to_payload()
            self.assertEqual(payload["speech"], "直接回复正文！")
            self.assertEqual(payload["memory_metadata"]["mood_tags"], ["warm"])
            chunk_text = "".join(ev["text"] for ev in events if ev.get("type") == "speech_chunk")
            self.assertNotIn("<meta>", chunk_text)
            self.assertNotIn("memory_metadata", chunk_text)

    def test_extract_markup_preface_text_only_keeps_completed_sentences(self):
        self.assertEqual(
            extract_markup_preface_text('<line emotion="thinking">稍等一下，我帮你查查！正在翻资料'),
            "稍等一下，我帮你查查！",
        )
        self.assertEqual(
            extract_markup_preface_text('<line emotion="calm">我先看看。</line>'),
            "我先看看。",
        )
        self.assertEqual(extract_markup_preface_text("马上查好！还在加载"), "马上查好！")

    def test_chat_json_result_marks_markup_with_meta_as_no_external_text(self):
        raw = '<line emotion="happy">太好了！</line><meta>{"memory_metadata":{"mood_tags":["happy"]}}</meta>'
        result = ChatJSONResult(parsed=parse_character_markup(raw), raw_text=raw)
        self.assertFalse(result.external_text)

    def test_plugin_text_presentation_policy_preserves_valid_line_markup(self):
        frame = {
            "speech": "笨蛋，欢迎回来！",
            "speech_segments": ["笨蛋，欢迎回来！"],
            "utterances": [{"text": "笨蛋，欢迎回来！", "say": "おかえり！", "style": "gentle"}],
            "_provider_output_raw": '<line emotion="happy" style="gentle">笨蛋，欢迎回来！<say>おかえり！</say></line>',
        }
        apply_plugin_text_presentation_policy(frame, strip_leading_addresses_from=("笨蛋",))
        self.assertEqual(frame["speech"], "欢迎回来！")
        self.assertEqual(frame["utterances"][0]["text"], "欢迎回来！")
        self.assertEqual(
            frame["_provider_output_raw"],
            '<line emotion="happy" style="gentle">欢迎回来！<say>おかえり！</say></line>',
        )

    def test_model_runtime_stream_and_sync_markup_output_modes(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from companion_v01.model_runtime.contracts import ModelBundle
        from companion_v01.model_runtime.runtime import LLMRuntime

        raw = (
            '<line emotion="happy" style="優しく">太好啦！'
            '<say>よかった！</say></line>'
            '<meta>{"memory_metadata":{"mood_tags":["happy"]}}</meta>'
        )
        runtime = LLMRuntime()
        bundle = ModelBundle(client=SimpleNamespace(_akane_bundle_role="chat"), model="demo-model")
        seen_payloads: list[dict] = []

        def fake_create_completion(*, bundle, payload):
            seen_payloads.append(dict(payload))
            if payload.get("stream"):
                chunks = [raw[:15], raw[15:40], raw[40:]]
                return iter(
                    [
                        SimpleNamespace(
                            choices=[SimpleNamespace(delta=SimpleNamespace(content=c), finish_reason=None)]
                        )
                        for c in chunks
                    ]
                    + [
                        SimpleNamespace(
                            choices=[SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason="stop")]
                        )
                    ]
                )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=raw, tool_calls=None),
                        finish_reason="stop",
                    )
                ]
            )

        with patch.object(runtime, "_create_completion", side_effect=fake_create_completion):
            gen = runtime._stream_chat_json(
                bundle=bundle,
                system_prompt="sys",
                user_prompt="hi",
                fallback={"emotion": "normal", "speech": ""},
                temperature=0.7,
                prompt_cache_key="markup-scope",
                markup_output=True,
                expect_voice=True,
            )
            events = []
            try:
                while True:
                    events.append(next(gen))
            except StopIteration as stop:
                stream_res = stop.value

            sync_res = runtime._call_json_result(
                bundle=bundle,
                system_prompt="sys",
                user_prompt="hi",
                fallback={"emotion": "normal", "speech": ""},
                temperature=0.7,
                prompt_cache_key="markup-scope",
                force_response_json=False,
                markup_output=True,
                expect_voice=True,
            )

        self.assertEqual(len(seen_payloads), 2)
        self.assertNotIn("response_format", seen_payloads[0])
        self.assertNotIn("response_format", seen_payloads[1])

        self.assertFalse(stream_res.fallback_used)
        self.assertFalse(stream_res.external_text)
        self.assertEqual(stream_res.parsed["emotion"], "happy")
        self.assertEqual(stream_res.parsed["speech"], "太好啦！")
        self.assertEqual(stream_res.parsed["utterances"][0]["say"], "よかった！")
        self.assertEqual(stream_res.parsed["memory_metadata"]["mood_tags"], ["happy"])
        self.assertEqual(stream_res.metadata_status, "accepted_model")
        self.assertTrue(stream_res.metadata_present)
        self.assertTrue(any(ev.get("type") == "voice_segment" and ev.get("text") == "よかった！" for ev in events))

        self.assertFalse(sync_res.fallback_used)
        self.assertFalse(sync_res.external_text)
        self.assertEqual(sync_res.parsed["speech"], "太好啦！")
        self.assertEqual(sync_res.parsed["utterances"][0]["style"], "優しく")
        self.assertEqual(sync_res.metadata_status, "accepted_model")


if __name__ == "__main__":
    unittest.main()
