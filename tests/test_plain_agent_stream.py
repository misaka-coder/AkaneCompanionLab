"""Exercise actual provider plain-stream parsing, including failure boundaries."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled


def chunk(text):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])


class PlainAgentStreamTests(unittest.TestCase):
    def stream(self, chunks):
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._build_completion_kwargs = lambda **_: {}
        runtime._observe_completion_request = lambda **_: None
        runtime._persistent_turn_messages_from_payload = lambda **_: []
        runtime._record_stream_cache_metrics = lambda *args, **kwargs: None
        runtime._record_metric = lambda *_: None
        runtime._capture_runtime_error = lambda *args, **kwargs: None
        runtime._close_stream = Mock()
        runtime._create_completion = lambda **_: chunks
        self.runtime = runtime
        return runtime._stream_chat_json(bundle=SimpleNamespace(model="test"),
            system_prompt="system", user_prompt="user", fallback={"speech": "fallback"},
            temperature=0, prompt_cache_key="plain-stream", plain_output=True)

    def collect(self, stream):
        events = []
        while True:
            try:
                events.append(next(stream))
            except StopIteration as stop:
                return events, stop.value

    def test_sentences_are_emitted_before_provider_completion_without_whole_body_replay(self):
        visible = []
        def provider():
            yield chunk("第一句。")
            yield chunk("第二句！")
            self.assertEqual(visible, ["第一句。"])
            yield chunk("最后一段")
        stream = self.stream(provider())
        events = []
        while True:
            try:
                event = next(stream)
                events.append(event)
                if event["type"] == "speech_segment":
                    visible.append(event["text"])
            except StopIteration as stop:
                result = stop.value
                break
        self.assertEqual(visible, ["第一句。", "第二句！", "最后一段"])
        self.assertEqual(result.parsed["speech"], "第一句。第二句！最后一段")
        self.assertEqual(result.latest_speech, result.raw_text)
        self.assertFalse(any(e["type"] in {"final", "metadata_ready"} for e in events))
        self.runtime._close_stream.assert_called_once()

    def test_provider_failure_keeps_closed_sentences_but_does_not_flush_incomplete_tail(self):
        def provider():
            yield chunk("已完成一句。")
            yield chunk("尚未完成的半句")
            raise RuntimeError("fixture transport failure")
        events, result = self.collect(self.stream(provider()))
        self.assertTrue(result.error)
        self.assertEqual([e["text"] for e in events if e["type"] == "speech_segment"], ["已完成一句。"])
        self.assertEqual(result.raw_text, "已完成一句。尚未完成的半句")
        self.runtime._close_stream.assert_called_once()

    def test_cancellation_does_not_flush_buffered_tail(self):
        def provider():
            yield chunk("尚未发出的半句")
            raise ModelRequestCancelled("fixture cancellation")
        stream = self.stream(provider())
        self.assertEqual(next(stream)["type"], "speech_chunk")
        with self.assertRaises(ModelRequestCancelled):
            next(stream)
        self.runtime._close_stream.assert_called_once()


if __name__ == "__main__":
    unittest.main()
