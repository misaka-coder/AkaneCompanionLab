from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace

from companion_v01.model_runtime.runtime import LLMRuntime


class LLMStreamRecoveryTests(unittest.TestCase):
    def test_completed_line_survives_a_malformed_metadata_tail(self) -> None:
        runtime = LLMRuntime.__new__(LLMRuntime)
        runtime._metrics_lock = threading.RLock()
        runtime._metrics = {}
        runtime._build_completion_kwargs = lambda **_kwargs: {}
        runtime._record_cache_metrics = lambda _response, **_kwargs: None
        runtime._close_stream = lambda _response: None
        runtime._create_completion = lambda **_kwargs: [object()]
        raw = '<line emotion="happy">这是已经完整生成的正常回复。</line><meta>{"memory_metadata":'
        runtime._extract_stream_text = lambda _chunk: raw

        generator = runtime._stream_chat_json(
            bundle=SimpleNamespace(),
            system_prompt="system",
            user_prompt="user",
            fallback={"speech": "我在认真听你说，要不要再多告诉我一点？", "tool_call": None},
            temperature=0.0,
            prompt_cache_key="test:malformed_stream_tail",
            markup_output=True,
        )
        events = []
        while True:
            try:
                events.append(next(generator))
            except StopIteration as exc:
                result = exc.value
                break

        segments = [event["text"] for event in events if event["type"] == "speech_segment"]
        self.assertEqual(segments, ["这是已经完整生成的正常回复。"])
        self.assertEqual(result.raw_text, raw)
        self.assertFalse(result.fallback_used)
        self.assertEqual(result.parsed["speech"], "这是已经完整生成的正常回复。")
        self.assertEqual(result.parsed["emotion"], "happy")
        self.assertNotIn("我在认真听你说", str(result.parsed))
        self.assertIsNone(runtime.snapshot_metrics().get("chat_json_fallbacks"))


if __name__ == "__main__":
    unittest.main()
