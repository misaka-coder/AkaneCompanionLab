"""Attempt-stage contracts for the streaming generation loop.

The fallback matrix lives in test_stream_final_nonstream_fallback; these cover
the conservative public-partial boundary: no retry may repeat presented text.
"""

from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import json
import unittest

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.model_runtime.contracts import ChatJSONStreamResult

from tests.test_stream_final_nonstream_fallback import _FakeLLM, exhaust_generator_return


class _SequencedStreamLLM(_FakeLLM):
    """Returns one scripted stream result per attempt."""

    def __init__(self, *, stream_results, **kwargs):
        super().__init__(**kwargs)
        self.stream_results = [dict(item or {}) for item in stream_results]

    def stream_chat_json(self, **kwargs):
        call_index = len(self.stream_calls)
        self.stream_calls.append(kwargs)
        spec = self.stream_results[min(call_index, len(self.stream_results) - 1)]
        for event in spec.get("events") or []:
            yield dict(event)
        error = str(spec.get("error") or "")
        return ChatJSONStreamResult(
            parsed=dict(spec.get("parsed") or {}),
            raw_text="",
            elapsed_ms=0.0,
            error=error,
            latest_emotion="",
            latest_speech="",
            native_preface_text="",
            fallback_used=bool(error),
        )


class GenerationStreamAttemptStageTests(unittest.TestCase):
    fallback = {
        "emotion": "normal",
        "speech": "我在认真听你说，要不要再多告诉我一点？",
        "speech_segments": [],
        "tool_call": None,
    }

    def _build_engine(self, llm):
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.llm = llm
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

    def test_an_attempt_that_showed_text_finishes_without_any_duplicate_request(self):
        llm = _SequencedStreamLLM(
            stream_results=[
                {
                    "events": [{"type": "speech_segment", "text": "已经显示的上半句。"}],
                    "parsed": dict(self.fallback),
                    "error": "502 Bad Gateway",
                },
                {"parsed": {"speech": "重试后拿到的完整答复。", "tool_call": None}},
            ]
        )
        engine = self._build_engine(llm)

        events, result = self._run(engine)

        self.assertEqual(len(llm.stream_calls), 1)
        self.assertEqual(len(llm.nonstream_calls), 0)
        self.assertEqual(events[1]["text"], "已经显示的上半句。")
        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertEqual(result["speech"], "已经显示的上半句。")
        self.assertTrue(result["_transient_final_failure"])
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])

    def test_no_retry_prompt_is_built_from_already_delivered_text(self):
        llm = _SequencedStreamLLM(
            stream_results=[
                {
                    "events": [{"type": "speech_segment", "text": "已经显示的上半句。"}],
                    "parsed": dict(self.fallback),
                    "error": "502 Bad Gateway",
                },
                {"parsed": {"speech": "重试后拿到的完整答复。", "tool_call": None}},
            ]
        )
        engine = self._build_engine(llm)

        self._run(engine)

        first_request = json.dumps(llm.stream_calls[0], ensure_ascii=False, default=str)
        self.assertNotIn("已经显示的上半句。", first_request)
        self.assertEqual(len(llm.stream_calls), 1)


if __name__ == "__main__":
    unittest.main()
