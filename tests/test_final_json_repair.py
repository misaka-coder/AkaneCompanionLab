from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

from companion_v01.model_runtime.contracts import ChatJSONStreamResult
from companion_v01.model_runtime.failures import ModelFailure

import unittest
from types import SimpleNamespace

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext, default_capabilities_for_mode
from companion_v01.agent.generation.constants import (
    GENERATION_EXTERNAL_TEXT_FEEDBACK,
    GENERATION_PLAIN_TEXT_FEEDBACK,
    GENERATION_RECOVERY_FEEDBACK,
)
from tests.generation_retry_fixtures import account_scripted_llm
from unittest.mock import patch
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.model_runtime.contracts import ChatJSONResult, ChatTextResult
from companion_v01.model_runtime.parsing import (
    json_has_external_text,
)
from companion_v01.replies.client_projection import OutputAdapterRegistry
from companion_v01.replies.streaming.markup import parse_character_markup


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
        "native_tools": [
            {"type": "function", "function": {"name": f"tool_{index}"}} for index in range(33)
        ],
        "native_tool_choice": "auto",
        "system_extra_blocks": ["large context"],
        "history_turns": [{"role": "user", "content": "large history"}],
        "ephemeral_turns": [],
        "post_user_turns": [{"role": "tool", "content": "research result"}],
        "prompt_audit_sections": [],
        "prompt_scope": "",
    }
    context.update(overrides)
    return context


class FinalRecoveryTests(unittest.TestCase):
    def setUp(self):
        waiter = patch("companion_v01.agent.generation.retry.wait_for_retry")
        waiter.start()
        self.addCleanup(waiter.stop)

    def test_legacy_external_report_retries_in_markup_without_losing_report(self) -> None:
        complete_report = "项目路径：/work/plugin；测试 7/7；安装 active；真实调用返回 22。"

        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    return ChatJSONResult(
                        parsed={"speech": "验收通过。", "tool_call": None},
                        raw_text=(
                            complete_report
                            + '\n{"emotion":"happy","speech":"验收通过。","tool_call":null}'
                        ),
                    )
                return ChatJSONResult(
                    parsed={"emotion": "happy", "speech": complete_report, "tool_call": None},
                    raw_text=f'<line emotion="happy">{complete_report}</line>',
                )

        llm = FakeLLM()
        result = self._run_nonstream(self._engine(llm))

        self.assertEqual(result["speech"], complete_report)
        self.assertEqual(len(llm.calls), 2)
        self.assertTrue(all(call["markup_output"] for call in llm.calls))
        self.assertEqual(llm.calls[0]["system_prompt"], llm.calls[1]["system_prompt"])
        self.assertEqual(llm.calls[0]["prompt_cache_key"], llm.calls[1]["prompt_cache_key"])
        self.assertEqual(
            llm.calls[0]["user_prompt"] + "\n\n" + GENERATION_EXTERNAL_TEXT_FEEDBACK,
            llm.calls[1]["user_prompt"],
        )

    def test_json_fence_is_not_treated_as_external_user_text(self) -> None:
        self.assertFalse(json_has_external_text('```json\n{"emotion":"normal","speech":"完整回复。"}\n```'))

    def test_hard_budget_keeps_native_schema_and_changes_only_tool_choice(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Run a command.",
                    "parameters": {"type": "object"},
                },
            }
        ]
        context = {
            "system_prompt": "system",
            "user_prompt": "user",
            "fallback": {"speech": "fallback"},
            "native_tools": tools,
            "native_tool_choice": "auto",
        }

        open_request = engine._build_generation_request_kwargs(
            generation_context=context,
            request_projection_state=None,
            user_images=None,
            chat_model_override="",
            execution_target=None,
            prompt_cache_key="cache-key",
            retry_note="",
            request_observer=None,
            allow_tool_call=True,
        )
        closed_request = engine._build_generation_request_kwargs(
            generation_context=context,
            request_projection_state=None,
            user_images=None,
            chat_model_override="",
            execution_target=None,
            prompt_cache_key="cache-key",
            retry_note="",
            request_observer=None,
            allow_tool_call=False,
        )

        self.assertEqual(closed_request["native_tools"], open_request["native_tools"])
        self.assertEqual(closed_request["native_tool_choice"], "none")
        self.assertEqual(open_request["native_tool_choice"], "auto")

    @staticmethod
    def _engine(llm, *, context: dict | None = None) -> AkaneMemoryEngine:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.llm = account_scripted_llm(llm)
        engine.resource_manifest = None
        engine._prepare_generation_context = (
            (lambda **_kwargs: _default_context()) if context is None else (lambda **_kwargs: context)
        )
        engine._build_memcore_request_observer = lambda **_kwargs: None
        engine._resolve_turn_speaker_identity = lambda *_args, **_kwargs: {"assistant_name": "Akane"}
        engine._normalize_model_output = lambda *, result, **_kwargs: dict(result or {})
        engine._attach_memory_annotation_truth = lambda *_args, **_kwargs: None
        engine._attach_tool_execution_receipts = lambda *_args, **_kwargs: None
        return engine

    @staticmethod
    def _real_normalize_engine(
        llm,
        *,
        context: dict | None = None,
        client_mode: ClientMode = ClientMode.SCENE_STATIC,
    ) -> AkaneMemoryEngine:
        engine = FinalRecoveryTests._engine(llm, context=context)
        engine._resolve_client_protocol_context = lambda _payload: ClientProtocolContext(
            requested_mode=client_mode,
            effective_mode=client_mode,
            capabilities=default_capabilities_for_mode(client_mode),
        )
        engine._get_persona_card_service = lambda: None
        engine._get_output_adapter_registry = lambda: OutputAdapterRegistry()
        engine._normalize_model_output = AkaneMemoryEngine._normalize_model_output.__get__(
            engine,
            AkaneMemoryEngine,
        )
        return engine

    def _run_stream(self, engine):
        return _drain(
            engine._stream_model_response(
                inputs=ContextRequest(
                    session_id="qq_group_shared_1",
                    profile_user_id="qq_group_shared_1",
                    user_message="看看仓库",
                    recent_raw=[],
                    confirmed_snippets=[],
                    now_ts=0,
                ),
            )
        )

    def _run_nonstream(self, engine):
        return engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="看看仓库",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
            ),
        )

    def test_silent_tag_is_a_normal_qq_terminal_decision(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def call_chat_json_result(self, **_kwargs):
                self.calls += 1
                return ChatJSONResult(
                    parsed=parse_character_markup('<silent/>'),
                    raw_text='<silent/>',
                )

        llm = FakeLLM()
        engine = self._real_normalize_engine(
            llm,
            context=_default_context(prompt_scope="qq_attention", post_user_turns=[]),
            client_mode=ClientMode.QQ_TEXT,
        )
        result = engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="event.group_attention_review",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                prompt_scope="qq_attention",
            ),
        )

        self.assertEqual(llm.calls, 1)
        self.assertTrue(result["_deliberate_silence"])
        self.assertEqual(result["speech"], "")
        self.assertEqual(result["speech_segments"], [])
        self.assertFalse(engine._output_has_tool_call(result))
        self.assertNotIn("choices", result)

    def test_malformed_optional_attention_retries_once_and_accepts_standard_reply(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.json_calls = 0
                self.text_calls = 0
                self.requests = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def call_chat_json_result(self, **kwargs):
                self.json_calls += 1
                self.requests.append(kwargs)
                if self.json_calls == 2:
                    return ChatJSONResult(
                        parsed={"speech": "接住了。", "tool_call": None},
                        raw_text='<line>接住了。</line>',
                    )
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text='<line emotion="normal"',
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                raise AssertionError("optional attention must not enter plain-text recovery")

        llm = FakeLLM()
        engine = self._engine(
            llm,
            context=_default_context(prompt_scope="qq_attention", post_user_turns=[]),
        )
        result = engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="event.group_attention_review",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                prompt_scope="qq_attention",
            ),
        )

        self.assertEqual(llm.json_calls, 2)
        self.assertEqual(llm.text_calls, 0)
        self.assertNotIn("_deliberate_silence", result)
        self.assertEqual(result["speech"], "接住了。")
        self.assertNotIn("_transient_final_failure", result)
        self.assertEqual(llm.requests[0]["system_prompt"], llm.requests[1]["system_prompt"])
        self.assertEqual(llm.requests[0]["prompt_cache_key"], llm.requests[1]["prompt_cache_key"])
        self.assertEqual(
            llm.requests[0]["user_prompt"] + "\n\n" + GENERATION_RECOVERY_FEEDBACK,
            llm.requests[1]["user_prompt"],
        )

    def test_streaming_malformed_qq_output_retries_and_accepts_silent_tag(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls = 0
                self.text_calls = 0
                self.requests = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def stream_chat_json(self, **kwargs):
                self.stream_calls += 1
                self.requests.append(kwargs)
                if False:
                    yield {}
                if self.stream_calls == 2:
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed=parse_character_markup('<silent/>'),
                        raw_text='<silent/>',
                        error="",
                        fallback_used=False,
                        latest_emotion="",
                        latest_speech="",
                        native_preface_text="",
                    )
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "", "tool_call": None},
                    raw_text='<line emotion="normal"',
                    error="",
                    fallback_used=True,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                raise AssertionError("optional attention must not enter plain-text recovery")

        llm = FakeLLM()
        engine = self._real_normalize_engine(
            llm,
            context=_default_context(prompt_scope="qq_attention", post_user_turns=[]),
            client_mode=ClientMode.QQ_TEXT,
        )
        _events, result = self._run_stream(engine)

        self.assertEqual(llm.stream_calls, 2)
        self.assertEqual(llm.text_calls, 0)
        self.assertTrue(result["_deliberate_silence"])
        self.assertEqual(result["speech"], "")
        self.assertEqual(llm.requests[0]["system_prompt"], llm.requests[1]["system_prompt"])
        self.assertEqual(llm.requests[0]["prompt_cache_key"], llm.requests[1]["prompt_cache_key"])
        self.assertEqual(
            llm.requests[0]["user_prompt"] + "\n\n" + GENERATION_RECOVERY_FEEDBACK,
            llm.requests[1]["user_prompt"],
        )

    def test_repeated_invalid_attention_output_uses_normal_plain_text_recovery(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.json_calls = 0
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def call_chat_json_result(self, **_kwargs):
                self.json_calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text='<line emotion="normal"',
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="格式恢复后的真实说明。", raw_text="格式恢复后的真实说明。")

        llm = FakeLLM()
        engine = self._engine(
            llm,
            context=_default_context(prompt_scope="qq_attention", post_user_turns=[]),
        )
        result = engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="event.group_attention_review",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                prompt_scope="qq_attention",
            ),
        )

        self.assertEqual(llm.json_calls, 3)
        self.assertEqual(llm.text_calls, 1)
        self.assertNotIn("_deliberate_silence", result)
        self.assertEqual(result["speech"], "格式恢复后的真实说明。")

    def test_optional_attention_legal_tool_call_still_enters_tool_loop(self) -> None:
        native_call = {
            "id": "call_attention",
            "type": "function",
            "function": {"name": "web_search", "arguments": '{"query":"更新内容"}'},
        }
        requests = []

        class FakeLLM:
            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def call_chat_json_result(**kwargs):
                requests.append(kwargs)
                return ChatJSONResult(
                    parsed={
                        "speech": "我先确认一下。",
                        "tool_call": None,
                        "_native_tool_call": native_call,
                        "_native_tool_calls": [native_call],
                    },
                    raw_text='<line>我先确认一下。</line>',
                )

        engine = self._engine(
            FakeLLM(),
            context=_default_context(prompt_scope="qq_attention", post_user_turns=[],
                native_tools=[{"type": "function", "function": {"name": "web_search"}}]),
        )
        result = engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="event.group_attention_review",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                prompt_scope="qq_attention",
            ),
        )

        self.assertNotIn("_deliberate_silence", result)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result["_native_tool_calls"], [native_call])
        self.assertIsNone(result["tool_call"])

    def test_attention_can_stay_silent_after_current_turn_tool_execution(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **_kwargs):
                self.calls += 1
                return ChatJSONResult(parsed=parse_character_markup('<silent/>'), raw_text='<silent/>')

        llm = FakeLLM()
        engine = self._real_normalize_engine(
            llm,
            context=_default_context(prompt_scope="qq_attention"),
            client_mode=ClientMode.QQ_TEXT,
        )
        result = engine._generate_model_response(
            inputs=ContextRequest(
                session_id="qq_group_shared_1",
                profile_user_id="qq_group_shared_1",
                user_message="event.group_attention_review",
                recent_raw=[],
                confirmed_snippets=[],
                now_ts=0,
                prompt_scope="qq_attention",
                post_user_turns=[{"role": "tool", "content": "done", "tool_call_id": "call-1"}],
            ),
        )

        self.assertEqual(llm.calls, 1)
        self.assertTrue(result["_deliberate_silence"])
        self.assertEqual(result["speech"], "")

    def test_streaming_attention_can_stay_silent_after_material_load(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def stream_chat_json(self, **_kwargs):
                self.calls += 1
                if False:
                    yield {}
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed=parse_character_markup('<silent/>'),
                    raw_text='<silent/>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

        llm = FakeLLM()
        engine = self._real_normalize_engine(
            llm,
            context=_default_context(
                prompt_scope="qq_attention",
                post_user_turns=[
                    {"role": "tool", "content": "image loaded", "tool_call_id": "load-image-1"},
                    {"role": "user", "content": "工具为当前模型请求加载了图片：img_001。"},
                ],
            ),
            client_mode=ClientMode.QQ_TEXT,
        )

        _events, result = self._run_stream(engine)

        self.assertEqual(llm.calls, 1)
        self.assertTrue(result["_deliberate_silence"])
        self.assertEqual(result["speech"], "")

    # --- Phase 5 item 1: malformed final with 33 tools -> same-turn recovery ---

    def test_malformed_final_with_33_tools_recovers_same_turn(self) -> None:
        malformed = '<line emotion="normal"'

        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls: list[dict] = []
                self.text_calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def stream_chat_json(self, **kwargs):
                self.stream_calls.append(dict(kwargs))
                if False:
                    yield None
                if len(self.stream_calls) == 1:
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={},
                        raw_text=malformed,
                        error="",
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="",
                        native_preface_text="",
                    )
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "仓库看完了，建议补 README 和部署文档。", "tool_call": None},
                    raw_text='<line>仓库看完了，建议补 README 和部署文档。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="", raw_text="")

        llm = FakeLLM()
        engine = self._engine(llm)
        events, result = self._run_stream(engine)

        self.assertEqual(events, [
            {"type": "turn_start", "speaker": "Akane"},
            {"type": "turn_progress", "phase": "retrying_model", "attempt": 2},
        ])
        self.assertEqual(result["speech"], "仓库看完了，建议补 README 和部署文档。")
        self.assertNotIn("_transient_final_failure", result)
        # The configured three structured generations are real attempts; the
        # second one succeeds, so the third is never issued.
        self.assertEqual(len(llm.stream_calls), 2)
        self.assertEqual(llm.text_calls, 0)
        first, second = llm.stream_calls
        self.assertTrue(first["markup_output"] and second["markup_output"])
        self.assertEqual(len(first["native_tools"]), 33)
        # A malformed decision does not close the tool surface. The next
        # attempt may still choose a real tool or deliver normally.
        self.assertEqual(second["native_tools"], first["native_tools"])
        self.assertEqual(second["native_tool_choice"], first["native_tool_choice"])
        self.assertEqual(first["prompt_cache_key"], second["prompt_cache_key"])
        self.assertEqual(first["system_prompt"], second["system_prompt"])
        self.assertEqual(first["history_turns"], second["history_turns"])
        self.assertEqual(first["post_user_turns"], second["post_user_turns"])
        # Recovery feedback is appended only at the tail of the same prompt.
        self.assertTrue(second["user_prompt"].startswith(first["user_prompt"]))
        self.assertIn(GENERATION_RECOVERY_FEEDBACK, second["user_prompt"])
        self.assertIn("chat_final_response_retries", llm.metrics)

    def test_truncated_stream_does_not_repeat_presented_sentence(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    yield {"type": "speech_chunk", "text": "第一句已经说完。"}
                    yield {"type": "speech_segment", "index": 0, "text": "第一句已经说完。"}
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={"speech": "第一句已经说完。"},
                        raw_text='<line>第一句已经说完。</line><li',
                        error="response_truncated",
                        finish_reason="length",
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="第一句已经说完。",
                        native_preface_text="",
                    )
                yield {"type": "speech_chunk", "text": "这里补上剩余结论。"}
                yield {"type": "speech_segment", "index": 0, "text": "这里补上剩余结论。"}
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "这里补上剩余结论。", "tool_call": None},
                    raw_text='<line>这里补上剩余结论。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="这里补上剩余结论。",
                    native_preface_text="",
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="不应生成的尾段。", raw_text="不应生成的尾段。")

        llm = FakeLLM()
        engine = self._engine(llm)
        events, result = self._run_stream(engine)

        delivered = [event["text"] for event in events if event.get("type") == "speech_segment"]
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(delivered, ["第一句已经说完。"])
        self.assertEqual(result["speech"], "第一句已经说完。")
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_model_recovery"]["reason"], "partial_not_resumable")
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])
        self.assertFalse(any(event["type"] == "speech_reset" for event in events))
        self.assertFalse(result.get("tool_call"))
        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertEqual(llm.text_calls, 0)


    def test_presented_failure_preserves_intentional_repeated_sentences(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **_kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"type": "speech_chunk", "text": "好。好。"}
                    yield {"type": "speech_segment", "index": 0, "text": "好。"}
                    yield {"type": "speech_segment", "index": 1, "text": "好。"}
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={"speech": "好。好。"},
                        raw_text='<line>好。好。</line><li',
                        error="response_truncated",
                        finish_reason="length",
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="好。好。",
                        native_preface_text="",
                    )
                # Any second answer would replay sentences already presented.
                yield {"type": "speech_chunk", "text": "好。好。结束。"}
                yield {"type": "speech_segment", "index": 0, "text": "好。"}
                yield {"type": "speech_segment", "index": 1, "text": "好。"}
                yield {"type": "speech_segment", "index": 2, "text": "结束。"}
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "好。好。结束。", "tool_call": None},
                    raw_text='<line>好。好。结束。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="好。好。结束。",
                    native_preface_text="",
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="不应生成的尾段。", raw_text="不应生成的尾段。")

        llm = FakeLLM()
        events, result = self._run_stream(self._engine(llm))

        self.assertEqual(llm.calls, 1)
        self.assertEqual([event["text"] for event in events if event["type"] == "speech_segment"], ["好。", "好。"])
        self.assertEqual(result["speech"], "好。好。")
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_model_recovery"]["reason"], "partial_not_resumable")
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])
        self.assertFalse(any(event["type"] == "speech_reset" for event in events))
        self.assertFalse(result.get("tool_call"))
        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertEqual(llm.text_calls, 0)


    def test_transport_error_after_complete_sentence_recovers_only_missing_tail(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"type": "speech_chunk", "text": "先给你第一句。"}
                    yield {"type": "speech_segment", "index": 0, "text": "先给你第一句。"}
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={"speech": "先给你第一句。"},
                        raw_text='<line>先给你第一句。',
                        error="upstream connection closed",
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="先给你第一句。",
                        native_preface_text="",
                    )
                self.assert_recovery_prompt(kwargs["user_prompt"])
                yield {"type": "speech_chunk", "text": "这里是剩余结论。"}
                yield {"type": "speech_segment", "index": 0, "text": "这里是剩余结论。"}
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "这里是剩余结论。", "tool_call": None},
                    raw_text='<line>这里是剩余结论。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="这里是剩余结论。",
                    native_preface_text="",
                )

            @staticmethod
            def assert_recovery_prompt(prompt: str) -> None:
                if "先给你第一句。" not in prompt:
                    raise AssertionError(prompt)

        llm = FakeLLM()
        events, result = self._run_stream(self._engine(llm))

        self.assertEqual(len(llm.calls) if isinstance(llm.calls, list) else llm.calls, 1)
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_model_recovery"]["reason"], "partial_not_resumable")
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])
        self.assertFalse(any(event["type"] == "speech_reset" for event in events))
        self.assertFalse(result.get("tool_call"))
        self.assertEqual(events[-1]["type"], "stream_error")
        if hasattr(llm, "text_calls"):
            self.assertEqual(llm.text_calls, 0)


    def test_repeated_stream_transport_errors_still_reach_plain_text_tail_recovery(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls = 0
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **_kwargs):
                self.stream_calls += 1
                yield {"type": "speech_chunk", "text": "第一句。"}
                yield {"type": "speech_segment", "index": 0, "text": "第一句。"}
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "第一句。"},
                    raw_text='<line>第一句。',
                    error="upstream connection closed",
                    fallback_used=True,
                    latest_emotion="",
                    latest_speech="第一句。",
                    native_preface_text="",
                )

            def call_chat_text(self, **kwargs):
                self.text_calls += 1
                if "第一句。" not in kwargs["user_prompt"]:
                    raise AssertionError(kwargs["user_prompt"])
                return ChatTextResult(text="这里补上最后结论。", raw_text="这里补上最后结论。")

        llm = FakeLLM()
        events, result = self._run_stream(self._engine(llm))

        self.assertEqual(llm.stream_calls, 1)
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_model_recovery"]["reason"], "partial_not_resumable")
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])
        self.assertFalse(any(event["type"] == "speech_reset" for event in events))
        self.assertFalse(result.get("tool_call"))
        self.assertEqual(events[-1]["type"], "stream_error")
        if hasattr(llm, "text_calls"):
            self.assertEqual(llm.text_calls, 0)


    def test_three_damaged_markup_attempts_then_plain_text_recovery(self) -> None:
        damaged = '<line emotion="normal"'  # truncated inside the start tag: nothing extractable

        class FakeLLM:
            def __init__(self) -> None:
                self.json_calls: list[dict] = []
                self.text_calls: list[dict] = []
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def call_chat_json_result(self, **kwargs):
                self.json_calls.append(dict(kwargs))
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text=damaged,
                    fallback_used=True,
                )

            def call_chat_text(self, **kwargs):
                self.text_calls.append(dict(kwargs))
                return ChatTextResult(
                    text="连续三次都没有成功，这里用纯文本直接回答。",
                    raw_text="连续三次都没有成功，这里用纯文本直接回答。",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        # All three configured structured generations really run, then one
        # plain-text generation (no markup requirement, no tools) recovers.
        self.assertEqual(len(llm.json_calls), 3)
        self.assertEqual(len(llm.text_calls), 1)
        self.assertEqual(result["speech"], "连续三次都没有成功，这里用纯文本直接回答。")
        self.assertNotIn("_transient_final_failure", result)
        self.assertEqual(result["_final_recovery"]["kind"], "plain_text")
        self.assertIs(result["_emotion_model_authored"], False)
        self.assertIn("chat_final_plain_text_recoveries", llm.metrics)
        text_call = llm.text_calls[0]
        self.assertEqual(text_call["prompt_cache_key"], llm.json_calls[0]["prompt_cache_key"])
        self.assertEqual(text_call["system_prompt"], llm.json_calls[0]["system_prompt"])
        self.assertEqual(text_call["history_turns"], llm.json_calls[0]["history_turns"])
        self.assertEqual(text_call["post_user_turns"], llm.json_calls[0]["post_user_turns"])
        self.assertIn("直接用纯文本向用户说明当前实际完成度", text_call["user_prompt"])
        self.assertIn("不要输出标签或 JSON", text_call["user_prompt"])
        self.assertIn("不要调用工具", text_call["user_prompt"])

    # --- Phase 5 item 3: tool executed once; recovery never repeats it ---

    def test_tool_result_round_recovers_without_repeating_tools(self) -> None:
        context = _default_context(
            post_user_turns=[
                {"role": "tool", "tool_call_id": "call_1", "content": "搜索结果：仓库结构"}
            ],
            native_tools=[{"type": "function", "function": {"name": "web_search"}}],
        )

        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    return ChatJSONResult(
                        parsed={},
                        raw_text='<line emotion="normal"',
                        fallback_used=True,
                    )
                return ChatJSONResult(
                    parsed={"speech": "查完了：仓库结构是 monorepo。", "tool_call": None},
                    raw_text='<line>查完了：仓库结构是 monorepo。</line>',
                )

        llm = FakeLLM()
        engine = self._engine(llm, context=context)
        result = self._run_nonstream(engine)

        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(result["speech"], "查完了：仓库结构是 monorepo。")
        self.assertNotIn("_transient_final_failure", result)
        self.assertEqual(len(llm.calls[0]["native_tools"]), 1)
        self.assertEqual(llm.calls[1]["native_tools"], llm.calls[0]["native_tools"])
        # The completed tool result stays in the retry context unchanged;
        # keeping tools available does not itself repeat any side effect.
        self.assertEqual(llm.calls[1]["post_user_turns"], llm.calls[0]["post_user_turns"])
        self.assertIn(GENERATION_RECOVERY_FEEDBACK, llm.calls[1]["user_prompt"])

    # --- Phase 5 item 4: plain refusal/explanation text is not dropped ---

    def test_plain_refusal_text_without_markup_is_delivered(self) -> None:
        refusal = "我现在不想回答这个问题。"

        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text=refusal,
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                raise AssertionError("complete plain text must not need text recovery")

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(result["speech"], refusal)
        self.assertNotIn("_transient_final_failure", result)
        self.assertEqual(result["_final_recovery"]["kind"], "plain_text_wrap")
        self.assertIs(result["_emotion_model_authored"], False)
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(llm.text_calls, 0)

    # --- Phase 5 item 5: damaged presentation fields keep the speech ---

    def test_damaged_presentation_fields_still_deliver_complete_speech(self) -> None:
        class FakeLLM:
            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **_kwargs):
                return ChatJSONResult(
                    parsed={
                        "speech": "完整答复。",
                        "emotion": "not_a_valid_emotion",
                        "scene": {"major": "???", "minor": None},
                        "tool_call": None,
                    },
                    raw_text=(
                        '<line emotion="not_a_valid_emotion">完整答复。</line>'
                        '<meta>{"scene":{"major":"???","minor":null}}</meta>'
                    ),
                )

        llm = FakeLLM()
        engine = self._real_normalize_engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(result["speech"], "完整答复。")
        self.assertNotIn("_transient_final_failure", result)
        # The damaged presentation fields do not withhold the text; they are
        # tolerated as-is instead of turning the reply into a failure.
        self.assertEqual(result["emotion"], "not_a_valid_emotion")

    # --- Phase 5 item 6: QQ never sees the generic failure notice after recovery ---

    def test_recovered_final_is_not_transient_so_qq_notice_is_suppressed(self) -> None:
        # The QQ delivery path only sends "这次没有形成可交付的文字结果" for
        # frames carrying _transient_final_failure. A malformed final that
        # recovers in the same turn must therefore never trigger the notice.
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return ChatJSONResult(
                        parsed={"speech": "", "tool_call": None},
                        raw_text='<line emotion="normal"',
                        fallback_used=True,
                    )
                return ChatJSONResult(
                    parsed={"speech": "格式修复后正常交付的答复。", "tool_call": None},
                    raw_text='<line>格式修复后正常交付的答复。</line>',
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(result["speech"], "格式修复后正常交付的答复。")
        self.assertFalse(result.get("_transient_final_failure"))

    # --- Phase 5 item 7: streaming and non-streaming share terminal semantics ---

    def test_stream_and_nonstream_share_terminal_semantics(self) -> None:
        malformed = '<line emotion="normal"'

        def build_llm(stream: bool):
            class FakeLLM:
                def __init__(self) -> None:
                    self.calls = 0

                @staticmethod
                def snapshot_metrics() -> dict:
                    return {}

                @staticmethod
                def record_metric(_name: str) -> None:
                    return None

                def stream_chat_json(self, **_kwargs):
                    if False:
                        yield None
                    self.calls += 1
                    if self.calls == 1:
                        return ChatJSONStreamResult(elapsed_ms=0.0,
                            parsed={},
                            raw_text=malformed,
                            error="",
                            fallback_used=True,
                            latest_emotion="",
                            latest_speech="",
                            native_preface_text="",
                        )
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={"speech": "恢复后的最终答复。", "tool_call": None},
                        raw_text='<line>恢复后的最终答复。</line>',
                        error="",
                        fallback_used=False,
                        latest_emotion="",
                        latest_speech="",
                        native_preface_text="",
                    )

                def call_chat_json_result(self, **_kwargs):
                    self.calls += 1
                    if self.calls == 1:
                        return ChatJSONResult(
                            parsed={},
                            raw_text=malformed,
                            fallback_used=True,
                        )
                    return ChatJSONResult(
                        parsed={"speech": "恢复后的最终答复。", "tool_call": None},
                        raw_text='<line>恢复后的最终答复。</line>',
                    )

            return FakeLLM()

        stream_llm = build_llm(stream=True)
        stream_engine = self._engine(stream_llm)
        _events, stream_result = self._run_stream(stream_engine)

        nonstream_llm = build_llm(stream=False)
        nonstream_engine = self._engine(nonstream_llm)
        nonstream_result = self._run_nonstream(nonstream_engine)

        self.assertEqual(stream_result["speech"], "恢复后的最终答复。")
        self.assertEqual(nonstream_result["speech"], "恢复后的最终答复。")
        self.assertEqual(stream_result.get("_transient_final_failure"), nonstream_result.get("_transient_final_failure"))
        self.assertEqual(stream_llm.calls, nonstream_llm.calls)
        self.assertEqual(stream_result.get("_provider_output_raw"), nonstream_result.get("_provider_output_raw"))

    # --- Phase 2 constraint 2: a legal native tool call continues the tool loop ---

    def test_legal_native_tool_call_continues_tool_loop_not_recovery(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls += 1
                native_call = {
                    "id": "call_abc",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": '{"query":"仓库"}'},
                }
                return ChatJSONResult(
                    parsed={
                        "speech": "我先查一下。",
                        "_native_tool_calls": [native_call],
                        "_native_tool_call": native_call,
                        "tool_call": None,
                    },
                    raw_text="我先查一下。",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(llm.calls, 1)  # no recovery was entered
        self.assertIsNotNone(result.get("_native_tool_call"))
        self.assertNotIn("_transient_final_failure", result)

    def test_retry_may_return_native_tool_call_without_speech(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    return ChatJSONResult(
                        parsed={"speech": "", "tool_call": None},
                        raw_text='<line emotion="normal"',
                        fallback_used=True,
                    )
                native_call = {
                    "id": "call_retry",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": '{"query":"仓库"}'},
                }
                return ChatJSONResult(
                    parsed={
                        "_native_tool_calls": [native_call],
                        "_native_tool_call": native_call,
                        "tool_call": None,
                    },
                    raw_text="",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(llm.calls[1]["native_tools"], llm.calls[0]["native_tools"])
        self.assertNotEqual(llm.calls[1]["native_tool_choice"], "none")
        self.assertTrue(result.get("_native_tool_calls"))
        self.assertFalse(result.get("speech"))

    # --- Phase 5 item 13: all providers unreachable -> structured service failure ---

    def test_provider_timeout_allows_only_one_same_mode_followup(self) -> None:
        for mode in ("sync", "stream"):
            with self.subTest(mode=mode):
                class FakeLLM:
                    def __init__(self):
                        self.calls = []
                        self.metrics = []

                    def record_metric(self, name):
                        self.metrics.append(name)

                    def call_chat_json_result(self, **_kwargs):
                        self.calls.append("sync")
                        return ChatJSONResult(parsed={}, raw_text="", error="connection timeout", failure=ModelFailure("timeout"))

                    def stream_chat_json(self, **_kwargs):
                        self.calls.append("stream")
                        yield from ()
                        return ChatJSONStreamResult(
                            parsed={}, raw_text="", elapsed_ms=0.0, error="connection timeout",
                            failure=ModelFailure("timeout"),
                            latest_emotion="", latest_speech="", fallback_used=True,
                        )

                    def call_chat_text(self, **_kwargs):
                        self.calls.append("text")
                        raise AssertionError("A full transport timeout must not start plain-text recovery")

                llm = FakeLLM()
                engine = self._engine(llm)
                result = self._run_nonstream(engine) if mode == "sync" else self._run_stream(engine)[1]

                self.assertEqual(llm.calls, [mode, mode])
                self.assertEqual(result["_service_failure"]["reason"], "provider_timeout")
                self.assertTrue(result["_transient_final_failure"])
                self.assertIs(result["_emotion_model_authored"], False)
                self.assertEqual(result["_model_recovery"]["reason"], "timeout_allowance_exhausted")

    def test_all_providers_unreachable_emits_structured_service_failure(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def call_chat_json_result(self, **_kwargs):
                self.calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="502 Bad Gateway",
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                return ChatTextResult(text="", raw_text="", error="502 Bad Gateway")

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(llm.calls, 1)
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_service_failure"]["status"], "unavailable")
        self.assertEqual(result["_service_failure"]["reason"], "provider_unreachable")
        self.assertIn("服务暂时不可用", result["speech"])
        self.assertIn("chat_final_service_failures", llm.metrics)

    def test_stream_all_providers_unreachable_emits_structured_service_failure(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.nonstream_calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def stream_chat_json(self, **_kwargs):
                if False:
                    yield None
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="502 Bad Gateway",
                    fallback_used=True,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

            def call_chat_json_result(self, **_kwargs):
                self.nonstream_calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="502 Bad Gateway",
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                return ChatTextResult(text="", raw_text="", error="502 Bad Gateway")

        llm = FakeLLM()
        engine = self._engine(llm)
        events, result = self._run_stream(engine)

        self.assertEqual(events[-1]["type"], "stream_error")
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_service_failure"]["status"], "unavailable")
        self.assertIn("chat_final_service_failures", llm.metrics)

    def test_nonstream_rate_limit_gets_one_same_request_retry_without_format_feedback(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []
                self.text_calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    return ChatJSONResult(
                        parsed={"speech": "", "tool_call": None},
                        raw_text="",
                        error="Error code: 429 - upstream_rate_limited",
                        failure=ModelFailure("http_status", 429),
                        fallback_used=True,
                    )
                return ChatJSONResult(
                    parsed={"speech": "重试成功。", "tool_call": None},
                    raw_text='<line>重试成功。</line>',
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="不应调用", raw_text="不应调用")

        llm = FakeLLM()
        result = self._run_nonstream(self._engine(llm))

        self.assertEqual(result["speech"], "重试成功。")
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(llm.text_calls, 0)
        self.assertEqual(llm.calls[0]["prompt_cache_key"], llm.calls[1]["prompt_cache_key"])
        self.assertEqual(llm.calls[0]["user_prompt"], llm.calls[1]["user_prompt"])
        self.assertIn("chat_final_rate_limit_retries", llm.metrics)

    def test_repeated_nonstream_rate_limit_uses_shared_five_send_budget(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0
                self.text_calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def call_chat_json_result(self, **_kwargs):
                self.calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="HTTP 429 rate limit exceeded",
                    failure=ModelFailure("http_status", 429),
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="", raw_text="")

        llm = FakeLLM()
        result = self._run_nonstream(self._engine(llm))

        self.assertEqual(llm.calls, 5)
        self.assertEqual(llm.text_calls, 0)
        self.assertEqual(result["_service_failure"]["reason"], "provider_rate_limited")
        self.assertIn("chat_final_rate_limited", llm.metrics)

    def test_stream_rate_limit_stays_stream_until_shared_budget_exhausted(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls = 0
                self.nonstream_calls = 0
                self.text_calls = 0
                self.metrics: list[str] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            def record_metric(self, name: str) -> None:
                self.metrics.append(name)

            def stream_chat_json(self, **_kwargs):
                if False:
                    yield None
                self.stream_calls += 1
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="status_code=429 upstream_rate_limited",
                    failure=ModelFailure("http_status", 429),
                    fallback_used=True,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

            def call_chat_json_result(self, **_kwargs):
                self.nonstream_calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text="",
                    error="RateLimitError: 429",
                    failure=ModelFailure("http_status", 429),
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(text="", raw_text="")

        llm = FakeLLM()
        _events, result = self._run_stream(self._engine(llm))

        self.assertEqual(llm.stream_calls, 5)
        self.assertEqual(llm.nonstream_calls, 0)
        self.assertEqual(llm.text_calls, 0)
        self.assertEqual(result["_service_failure"]["reason"], "provider_rate_limited")
        self.assertNotIn("chat_stream_uncached_fallbacks", llm.metrics)

    # --- Phase 5 item 14: stable prefix/cache key; retry info only at the tail ---

    def test_cache_key_and_prefix_stable_across_retries(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    return ChatJSONResult(
                        parsed={"speech": "", "tool_call": None},
                        raw_text='<line emotion="normal"',
                        fallback_used=True,
                    )
                return ChatJSONResult(
                    parsed={"speech": "重试后正常。", "tool_call": None},
                    raw_text='<line>重试后正常。</line>',
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(result["speech"], "重试后正常。")
        first, second = llm.calls
        self.assertEqual(first["prompt_cache_key"], second["prompt_cache_key"])
        self.assertEqual(first["system_prompt"], second["system_prompt"])
        self.assertEqual(first["user_images"], second["user_images"])
        self.assertTrue(second["user_prompt"].startswith(first["user_prompt"]))
        self.assertEqual(first["user_prompt"] + "\n\n" + GENERATION_RECOVERY_FEEDBACK, second["user_prompt"])

    # --- A wire tool preface is never delivered as the final answer ---

    def test_incomplete_native_tool_call_never_promotes_preface_to_final(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **_kwargs):
                if False:
                    yield None
                self.stream_calls += 1
                if self.stream_calls == 1:
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={},
                        raw_text="我先查一下。",
                        error="upstream disconnected",
                        failure=ModelFailure("connection"),
                        partial_tool_arguments=True,
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="",
                        native_preface_text="我先查一下。",
                    )
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "查到了：仓库是 monorepo。", "tool_call": None},
                    raw_text='<line>查到了：仓库是 monorepo。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="查到了：仓库是 monorepo。",
                    native_preface_text="",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        events, result = self._run_stream(engine)

        self.assertEqual(llm.stream_calls, 1)
        self.assertEqual(result["speech"], "")
        self.assertFalse(engine._output_has_tool_call(result))
        self.assertTrue(result["_transient_final_failure"])
        self.assertEqual(result["_model_recovery"]["reason"], "partial_not_resumable")
        self.assertFalse(result["_model_recovery"]["eligible_for_defer"])
        self.assertNotIn("_provider_output_raw", result)
        self.assertEqual([event["type"] for event in events], ["turn_start", "stream_error"])

    # --- Explicit null / omitted tool field still delivers (regression) ---

    def test_complete_recovered_line_with_broken_metadata_is_delivered(self) -> None:
        malformed = '<line>工具都做完了，这是最终结论。</line><meta>{"memory_metadata":'

        class FakeLLM:
            def __init__(self) -> None:
                self.stream_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **_kwargs):
                if False:
                    yield None
                self.stream_calls += 1
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={"speech": "工具都做完了，这是最终结论。", "tool_call": None},
                    raw_text=malformed,
                    error="",
                    fallback_used=True,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        _events, result = self._run_stream(engine)

        self.assertEqual(result["speech"], "工具都做完了，这是最终结论。")
        self.assertNotIn("_transient_final_failure", result)
        self.assertEqual(llm.stream_calls, 1)

    def test_parse_recovery_never_delivers_a_native_tool_preface(self) -> None:
        engine = self._engine(SimpleNamespace())

        self.assertFalse(
            engine._is_deliverable_parse_recovery(
                {
                    "speech": "我先查一下。",
                    "tool_call": None,
                    "_native_tool_call": {"type": "web_search"},
                },
                parse_fallback=True,
                provider_output_raw='<line>我先查一下。</line><meta>{"memory_metadata":',
            )
        )

    def test_parse_recovery_delivers_complete_line_without_metadata(self) -> None:
        engine = self._engine(SimpleNamespace())

        self.assertTrue(
            engine._is_deliverable_parse_recovery(
                {"speech": "简短答复已经完整。", "tool_call": None},
                parse_fallback=True,
                provider_output_raw='<line>简短答复已经完整。</line>',
            )
        )

    def test_parse_recovery_ignores_tool_example_in_metadata(self) -> None:
        engine = self._engine(SimpleNamespace())

        self.assertTrue(
            engine._is_deliverable_parse_recovery(
                {"speech": "我继续查。", "tool_call": None},
                parse_fallback=True,
                provider_output_raw='<line>我继续查。</line><meta>{"tool_call":{"type":"web_search"}}</meta>',
            )
        )

    def test_parse_recovery_rejects_host_fallback_speech_absent_from_wire(self) -> None:
        engine = self._engine(SimpleNamespace())

        self.assertFalse(
            engine._is_deliverable_parse_recovery(
                {
                    "speech": "我在认真听你说，要不要再多告诉我一点？",
                    "tool_call": None,
                    "_provider_fallback": True,
                },
                parse_fallback=True,
                provider_output_raw="   ",
            )
        )

    def test_stream_host_fallback_is_retried_instead_of_delivered(self) -> None:
        class FakeLLM:
            def __init__(self) -> None:
                self.calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def stream_chat_json(self, **_kwargs):
                if False:
                    yield None
                self.calls += 1
                if self.calls == 1:
                    return ChatJSONStreamResult(elapsed_ms=0.0,
                        parsed={
                            "speech": "我在认真听你说，要不要再多告诉我一点？",
                            "tool_call": None,
                        },
                        raw_text="   ",
                        error="",
                        fallback_used=True,
                        latest_emotion="",
                        latest_speech="",
                        native_preface_text="",
                    )
                return ChatJSONStreamResult(elapsed_ms=0.0,
                    parsed={
                        "speech": "工具预算已用完；测试仍有失败，任务尚未完成，请发送继续。",
                        "tool_call": None,
                    },
                    raw_text='<line>工具预算已用完；测试仍有失败，任务尚未完成，请发送继续。</line>',
                    error="",
                    fallback_used=False,
                    latest_emotion="",
                    latest_speech="",
                    native_preface_text="",
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        _events, result = self._run_stream(engine)

        self.assertEqual(llm.calls, 2)
        self.assertIn("任务尚未完成", result["speech"])
        self.assertNotIn("我在认真听你说", result["speech"])
        self.assertNotIn("_transient_final_failure", result)

    # --- Plain-text recovery rejects still-damaged output ---

    def test_plain_text_recovery_rejects_still_damaged_markup(self) -> None:
        broken = '<line emotion="normal"'

        class FakeLLM:
            def __init__(self) -> None:
                self.json_calls = 0
                self.text_calls = 0

            @staticmethod
            def snapshot_metrics() -> dict:
                return {}

            @staticmethod
            def record_metric(_name: str) -> None:
                return None

            def call_chat_json_result(self, **_kwargs):
                self.json_calls += 1
                return ChatJSONResult(
                    parsed={"speech": "", "tool_call": None},
                    raw_text=broken,
                    fallback_used=True,
                )

            def call_chat_text(self, **_kwargs):
                self.text_calls += 1
                return ChatTextResult(
                    text=broken,
                    raw_text=broken,
                )

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)

        self.assertEqual(llm.json_calls, 3)
        self.assertEqual(llm.text_calls, 1)
        # The host must never fabricate or mangle an answer: still-damaged
        # output stays transient instead of being wrapped.
        self.assertTrue(result["_transient_final_failure"])
        self.assertNotIn(broken, result.get("speech") or "")

    def test_protocol_discussion_and_examples_are_text_not_tool_decisions(self) -> None:
        samples = [
            "DSML 与 tool_calls 都是协议概念，这里只解释它们的区别。",
            '示例：<｜DSML｜tool_calls><｜DSML｜invoke name="web_search">，这不是执行请求。',
            '["qq-tools"]</｜｜DSML｜｜parameter>\n</｜｜DSML｜｜invoke>\n</｜｜DSML｜｜tool_calls>',
        ]
        for speech in samples:
            for streaming in (False, True):
                with self.subTest(speech=speech, streaming=streaming):
                    class FakeLLM:
                        def __init__(self):
                            self.calls = 0

                        @staticmethod
                        def snapshot_metrics():
                            return {}

                        @staticmethod
                        def record_metric(_name):
                            return None

                        def call_chat_json_result(self, **_kwargs):
                            self.calls += 1
                            return ChatJSONResult(parsed={"speech": speech},
                                raw_text=f'<line>{speech}</line>')

                        def stream_chat_json(self, **_kwargs):
                            self.calls += 1
                            yield {"type": "speech_chunk", "text": speech}
                            yield {"type": "speech_segment", "index": 0, "text": speech}
                            return ChatJSONStreamResult(elapsed_ms=0.0,
                                parsed={"speech": speech},
                                raw_text=f'<line>{speech}</line>',
                                error="", fallback_used=False, latest_emotion="",
                                latest_speech=speech, native_preface_text="")

                    llm = FakeLLM()
                    engine = self._engine(llm)
                    if streaming:
                        events, result = self._run_stream(engine)
                        self.assertIn(speech, [event.get("text") for event in events])
                    else:
                        result = self._run_nonstream(engine)
                    self.assertEqual(llm.calls, 1)
                    self.assertEqual(result["speech"], speech)
                    self.assertFalse(engine._output_has_tool_call(result))

    def test_protocol_literal_plain_text_recovery_does_not_create_action(self) -> None:
        speech = '<｜DSML｜tool_calls><｜DSML｜invoke name="web_search">'

        class FakeLLM:
            calls = 0

            @staticmethod
            def snapshot_metrics():
                return {}

            def call_chat_json_result(self, **_kwargs):
                self.calls += 1
                return ChatJSONResult(parsed={"speech": speech}, raw_text=speech, fallback_used=True)

        llm = FakeLLM()
        engine = self._engine(llm)
        result = self._run_nonstream(engine)
        self.assertEqual(llm.calls, 1)
        self.assertEqual(result["speech"], speech)
        self.assertFalse(engine._output_has_tool_call(result))


if __name__ == "__main__":
    unittest.main()
