from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import unittest
from unittest.mock import patch
from tests.generation_retry_fixtures import account_scripted_llm

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.model_runtime.contracts import ChatJSONResult, ChatJSONStreamResult
from companion_v01.model_runtime.failures import ModelFailure


def exhaust_generator_return(generator):
    events = []
    while True:
        try:
            events.append(next(generator))
        except StopIteration as exc:
            return events, exc.value


class _FakeLLM:
    def __init__(
        self,
        *,
        stream_events=None,
        stream_parsed=None,
        stream_error="",
        stream_failure=None,
        nonstream_result=None,
        nonstream_results=None,
        nonstream_transport_failures=None,
    ):
        self.stream_events = list(stream_events or [])
        self.stream_parsed = dict(stream_parsed or {})
        self.stream_error = stream_error
        self.stream_failure = stream_failure
        self.nonstream_results = [
            dict(item or {})
            for item in (nonstream_results if nonstream_results is not None else [nonstream_result])
        ]
        self.nonstream_transport_failures = set(nonstream_transport_failures or [])
        self.stream_calls = []
        self.nonstream_calls = []
        self.recorded_metrics = []
        self.metrics = {}
        self.nonstream_parse_failure = False

    def stream_chat_json(self, **kwargs):
        self.stream_calls.append(kwargs)
        for event in self.stream_events:
            yield dict(event)
        return ChatJSONStreamResult(
            parsed=dict(self.stream_parsed),
            raw_text="",
            elapsed_ms=0.0,
            error=self.stream_error,
            failure=self.stream_failure,
            latest_emotion="",
            latest_speech="",
            native_preface_text="",
            fallback_used=bool(self.stream_error),
        )

    def call_chat_json_result(self, **kwargs):
        call_index = len(self.nonstream_calls)
        self.nonstream_calls.append(kwargs)
        if call_index in self.nonstream_transport_failures:
            self.metrics["errors"] = self.metrics.get("errors", 0) + 1
            self.metrics["chat_json_fallbacks"] = self.metrics.get("chat_json_fallbacks", 0) + 1
        elif self.nonstream_parse_failure:
            self.metrics["chat_json_fallbacks"] = self.metrics.get("chat_json_fallbacks", 0) + 1
        result_index = min(call_index, len(self.nonstream_results) - 1)
        failed = call_index in self.nonstream_transport_failures
        return ChatJSONResult(
            parsed=dict(self.nonstream_results[result_index]),
            raw_text="",
            error="502 Bad Gateway" if failed else "",
            failure=ModelFailure("http_status", 502) if failed else None,
            fallback_used=failed or self.nonstream_parse_failure,
        )

    def snapshot_metrics(self):
        return dict(self.metrics)

    def record_metric(self, name):
        self.recorded_metrics.append(name)


class StreamFinalNonstreamFallbackTests(unittest.TestCase):
    def setUp(self):
        waiter = patch("companion_v01.agent.generation.retry.wait_for_retry")
        waiter.start()
        self.addCleanup(waiter.stop)

    fallback = {
        "emotion": "normal",
        "speech": "我在认真听你说，要不要再多告诉我一点？",
        "speech_segments": [],
        "tool_call": None,
    }

    def _build_engine(self, llm):
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.llm = account_scripted_llm(llm)
        engine._prepare_generation_context = lambda **_kwargs: {
            "system_prompt": "system",
            "user_prompt": "user",
            "fallback": dict(self.fallback),
            "visual_defaults": {},
            "debug_enabled": False,
            "allow_tool_call": True,
            "native_tools": [{"type": "function", "name": "lookup"}],
            "native_tool_choice": "auto",
            "system_extra_blocks": ["stable"],
            "history_turns": [{"role": "user", "content": "old"}],
            "post_user_turns": [],
            "prompt_audit_sections": [],
        }
        engine._resolve_turn_speaker_identity = lambda *_args, **_kwargs: {"assistant_name": "Akane"}
        engine._normalize_model_output = lambda **kwargs: dict(kwargs["result"] or {})
        engine._attach_tool_execution_receipts = lambda *_args, **_kwargs: None
        return engine

    def _run(self, engine):
        return exhaust_generator_return(
            engine._stream_model_response(
                inputs=ContextRequest(
                    session_id="s",
                    profile_user_id="u",
                    user_message="hello",
                    recent_raw=[],
                    confirmed_snippets=[],
                    now_ts=0,
                ),
            )
        )

    def test_explicit_unsupported_stream_uses_equivalent_nonstream_request(self):
        llm = _FakeLLM(
            stream_parsed=self.fallback,
            stream_error="400 streaming unsupported",
            stream_failure=ModelFailure("http_status", 400, compatibility="stream_unsupported"),
            nonstream_result={"speech": "这是非流式恢复后的正常答复。", "tool_call": None},
        )
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(events, [
            {"type": "turn_start", "speaker": "Akane"},
            {"type": "turn_progress", "phase": "retrying_model", "transport": "nonstream"},
        ])
        self.assertEqual(result["speech"], "这是非流式恢复后的正常答复。")
        self.assertEqual(len(llm.stream_calls), 1)
        self.assertEqual(len(llm.nonstream_calls), 1)
        stream_request = dict(llm.stream_calls[0])
        self.assertEqual(stream_request, llm.nonstream_calls[0])
        self.assertIn("chat_stream_nonstream_fallbacks", llm.recorded_metrics)
        self.assertIn("chat_stream_nonstream_recoveries", llm.recorded_metrics)

    def test_stream_error_after_speech_does_not_issue_duplicate_nonstream_request(self):
        llm = _FakeLLM(
            stream_events=[{"type": "speech_segment", "text": "已经发给用户的部分文本。"}],
            stream_parsed=self.fallback,
            stream_error="400 streaming unsupported",
            stream_failure=ModelFailure("http_status", 400, compatibility="stream_unsupported"),
            nonstream_result={"speech": "不应发送的重复答复。", "tool_call": None},
        )
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(len(llm.nonstream_calls), 0)
        self.assertEqual(events[1], {"type": "speech_segment", "text": "已经发给用户的部分文本。"})
        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertTrue(result["_transient_final_failure"])

    def test_stream_and_nonstream_failure_keep_structured_fallback(self):
        llm = _FakeLLM(
            stream_parsed=self.fallback,
            stream_error="400 streaming unsupported",
            stream_failure=ModelFailure("http_status", 400, compatibility="stream_unsupported"),
            nonstream_result=self.fallback,
        )
        llm.nonstream_parse_failure = True
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(len(llm.stream_calls), 1)
        self.assertEqual(len(llm.nonstream_calls), 1)
        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertTrue(result["_transient_final_failure"])
        self.assertIn("chat_stream_nonstream_fallback_failures", llm.recorded_metrics)

    def test_transport_failure_on_nonstream_compatibility_keeps_provider_cache_key(self):
        llm = _FakeLLM(
            stream_parsed=self.fallback,
            stream_error="400 streaming unsupported",
            stream_failure=ModelFailure("http_status", 400, compatibility="stream_unsupported"),
            nonstream_results=[
                self.fallback,
                {"speech": "去掉故障缓存桶后恢复的正常答复。", "tool_call": None},
            ],
            nonstream_transport_failures={0},
        )
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(events, [
            {"type": "turn_start", "speaker": "Akane"},
            {"type": "turn_progress", "phase": "retrying_model", "transport": "nonstream"},
            {"type": "turn_progress", "phase": "retrying_model", "transport": "nonstream"},
        ])
        self.assertEqual(result["speech"], "去掉故障缓存桶后恢复的正常答复。")
        self.assertEqual(len(llm.nonstream_calls), 2)
        self.assertNotEqual(llm.nonstream_calls[0]["prompt_cache_key"], "")
        self.assertEqual(llm.nonstream_calls[1]["prompt_cache_key"], llm.nonstream_calls[0]["prompt_cache_key"])
        self.assertNotIn("chat_stream_uncached_fallbacks", llm.recorded_metrics)
        self.assertIn("chat_stream_nonstream_recoveries", llm.recorded_metrics)

    def test_successful_stream_path_is_unchanged(self):
        llm = _FakeLLM(stream_parsed={"speech": "正常流式答复。", "tool_call": None})
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(events, [{"type": "turn_start", "speaker": "Akane"}])
        self.assertEqual(result["speech"], "正常流式答复。")
        self.assertEqual(len(llm.nonstream_calls), 0)

    def test_other_request_failure_does_not_retry_a_successful_recovery(self):
        class ConcurrentFailureLLM(_FakeLLM):
            def call_chat_json_result(self, **kwargs):
                result = super().call_chat_json_result(**kwargs)
                # A different conversation fails while this request succeeds.
                self.metrics["errors"] = self.metrics.get("errors", 0) + 1
                self.metrics["chat_json_fallbacks"] = self.metrics.get("chat_json_fallbacks", 0) + 1
                return result

        llm = ConcurrentFailureLLM(
            stream_parsed=self.fallback,
            stream_error="400 streaming unsupported",
            stream_failure=ModelFailure("http_status", 400, compatibility="stream_unsupported"),
            nonstream_result={"speech": "本次恢复已经成功。", "tool_call": None},
        )

        events, result = self._run(self._build_engine(llm))

        self.assertEqual(result["speech"], "本次恢复已经成功。")
        self.assertEqual(len(llm.nonstream_calls), 1)
        self.assertFalse(any(event.get("transport") == "nonstream_uncached" for event in events))
        self.assertNotIn("chat_stream_uncached_fallbacks", llm.recorded_metrics)


if __name__ == "__main__":
    unittest.main()
