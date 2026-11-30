from __future__ import annotations

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.runtime import LLMRuntime


class _RecordingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


class ModelCallTimingTests(unittest.TestCase):
    def _run_with_timing_capture(self, fn):
        handler = _RecordingHandler()
        timing_logger = logging.getLogger("akane.local_timing")
        prev_level = timing_logger.level
        timing_logger.addHandler(handler)
        timing_logger.setLevel(logging.INFO)
        try:
            fn()
            return [m for m in handler.messages if m.startswith("model_call_timing ")]
        finally:
            timing_logger.removeHandler(handler)
            timing_logger.setLevel(prev_level)

    def test_stream_chat_json_logs_pre_send_stage_timings_without_payload_secrets(self) -> None:
        runtime = LLMRuntime()
        bundle = ModelBundle(client=SimpleNamespace(_akane_bundle_role="chat"), model="demo-model")

        def fake_create_completion(*, bundle, payload):
            return iter([{"choices": [{"delta": {"content": "hello"}, "finish_reason": "stop"}]}])

        def invoke():
            with patch.object(runtime, "_create_completion", side_effect=fake_create_completion):
                gen = runtime._stream_chat_json(
                    bundle=bundle,
                    system_prompt="SYS_SECRET_SENTINEL",
                    user_prompt="USER_SECRET_SENTINEL",
                    fallback={"speech": ""},
                    temperature=0.2,
                    prompt_cache_key="scope-key-1",
                    plain_output=True,
                )
                list(gen)

        matched = self._run_with_timing_capture(invoke)
        self.assertEqual(len(matched), 1)
        line = matched[0]
        for field in (
            "model=demo-model",
            "scope=scope-key-1",
            "payload_ms=",
            "observe_ms=",
            "display_start_ms=",
            "local_pre_send_ms=",
            "create_stream_ms=",
            "status=completed",
        ):
            self.assertIn(field, line)
        self.assertNotIn("SYS_SECRET_SENTINEL", line)
        self.assertNotIn("USER_SECRET_SENTINEL", line)

    def test_stream_chat_json_logs_stage_timings_when_transport_fails(self) -> None:
        runtime = LLMRuntime()
        bundle = ModelBundle(client=SimpleNamespace(_akane_bundle_role="chat"), model="demo-model")

        def invoke():
            with patch.object(runtime, "_create_completion", side_effect=RuntimeError("boom")):
                gen = runtime._stream_chat_json(
                    bundle=bundle,
                    system_prompt="sys",
                    user_prompt="hi",
                    fallback={"speech": ""},
                    temperature=0.2,
                    prompt_cache_key="scope-key-err",
                    plain_output=True,
                )
                list(gen)

        matched = self._run_with_timing_capture(invoke)
        self.assertEqual(len(matched), 1)
        self.assertIn("status=failed", matched[0])
        self.assertIn("create_stream_ms=None", matched[0])
        self.assertIn("local_pre_send_ms=", matched[0])


if __name__ == "__main__":
    unittest.main()
