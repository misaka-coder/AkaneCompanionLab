"""Provider failure facts survive the call boundary and stay per-request.

The provider layer is the only place where the real exception still exists, so
these tests inject real exception shapes there and check all four production
call results, the shared Agent generation policy.  No
retry setting, model tier or timeout budget is changed by this file.
"""

from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import openai
import requests
from openai.types.chat import ChatCompletionChunk

from companion_v01.agent.generation.failures import GenerationFailureMixin
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.model_runtime.contracts import ChatJSONResult, ChatJSONStreamResult, ModelBundle
from companion_v01.model_runtime.failures import ModelCallRejected, provider_failure_fact, provider_failure_text
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.providers.execution import ProviderExecutionMixin
from tests.test_stream_final_nonstream_fallback import exhaust_generator_return

REQUEST = httpx.Request("POST", "https://example.test/v1/chat/completions")
BUNDLE = ModelBundle(client=SimpleNamespace(_akane_protocol="openai", protocol="openai"), model="gpt-test")
FALLBACK = {"emotion": "normal", "speech": "宿主兜底。", "speech_segments": [], "tool_call": None}
GENERATION_ARGS = dict(
    session_id="s", profile_user_id="u", user_message="hello", recent_raw=[],
    confirmed_snippets=[], now_ts=0,
)


def status_error(status: int, message: str) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError(message, request=REQUEST, response=httpx.Response(status, request=REQUEST))


def provider_failure_result(exc) -> ChatJSONResult:
    """The real call boundary's output for one failed provider request."""
    return ChatJSONResult(
        parsed=dict(FALLBACK),
        raw_text="",
        error=provider_failure_text(exc),
        failure=provider_failure_fact(exc),
        fallback_used=True,
    )


def chat_response(speech: str):
    message = SimpleNamespace(
        content=json.dumps({"emotion": "normal", "speech": speech, "speech_segments": [], "tool_call": None}),
        tool_calls=[],
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


def content_chunk(content: str) -> ChatCompletionChunk:
    return ChatCompletionChunk(
        id="chunk", created=0, model="test", object="chat.completion.chunk",
        choices=[{"index": 0, "delta": {"content": content}, "finish_reason": None}],
    )


def make_runtime(outcomes):
    """A real LLMRuntime whose provider raises the given exceptions in order."""

    runtime = LLMRuntime.__new__(LLMRuntime)
    runtime.metrics = []
    runtime.provider_calls = []
    pending = list(outcomes)

    def create(**_kwargs):
        runtime.provider_calls.append(1)
        outcome = pending.pop(0) if len(pending) > 1 else pending[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    runtime._normalize_native_tools = lambda _tools: []
    runtime._build_completion_kwargs = lambda **_kwargs: {}
    runtime._record_metric = lambda key, *_args, **_kwargs: runtime.metrics.append(str(key))
    runtime._record_cache_metrics = lambda *_args, **_kwargs: None
    runtime._capture_runtime_error = lambda *_args, **_kwargs: None
    runtime._record_prompt_audit_if_enabled = lambda **_kwargs: None
    runtime._request_bundle = lambda **_kwargs: BUNDLE
    runtime.aux = BUNDLE
    runtime._create_completion = lambda **kwargs: ProviderExecutionMixin._dispatch_provider(create, kwargs["payload"])
    return runtime


def generation_engine(runtime):
    """The real Agent generation entry over a scripted provider."""

    engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
    engine.llm = runtime
    engine._prepare_generation_context = lambda **_kwargs: {
        "system_prompt": "stable system",
        "user_prompt": "current",
        "fallback": dict(FALLBACK),
        "visual_defaults": {},
        "debug_enabled": False,
        "allow_tool_call": True,
        "native_tools": [{"type": "function", "name": "lookup"}],
        "native_tool_choice": "auto",
        "system_extra_blocks": ["stable"],
        "history_turns": [],
        "post_user_turns": [],
        "prompt_audit_sections": [],
    }
    engine._resolve_turn_speaker_identity = lambda *_args, **_kwargs: {"assistant_name": "Akane"}
    engine._normalize_model_output = lambda **kwargs: dict(kwargs["result"] or {})
    engine._attach_tool_execution_receipts = lambda *_args, **_kwargs: None
    return engine


class FailureFactBoundaryTests(unittest.TestCase):
    """One real exception yields the same fact on every provider call shape."""

    def json_result(self, exc):
        return make_runtime([exc])._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )

    def stream_result(self, exc):
        iterator = make_runtime([exc]).stream_chat_json(
            system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        return exhaust_generator_return(iterator)[1]

    def text_result(self, exc):
        return make_runtime([exc]).call_chat_text(system_prompt="system", user_prompt="current")

    def ndjson_result(self, exc):
        return make_runtime([exc]).call_aux_ndjson(system_prompt="system", user_prompt="current")

    def all_results(self, exc):
        return (self.json_result(exc), self.stream_result(exc), self.text_result(exc), self.ndjson_result(exc))

    def test_silent_timeout_keeps_a_timeout_fact_on_every_call_shape(self):
        for result in self.all_results(httpx.ReadTimeout("")):
            with self.subTest(kind=type(result).__name__):
                self.assertTrue(result.error)
                self.assertIn("readtimeout", result.error.lower())
                self.assertTrue(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                self.assertFalse(GenerationFailureMixin._provider_error_is_rate_limited(result.failure))
                self.assertEqual(result.failure.kind, "timeout")

    def test_real_sdk_timeout_shape_is_recognised(self):
        for result in self.all_results(openai.APITimeoutError(request=REQUEST)):
            with self.subTest(kind=type(result).__name__):
                self.assertIn("apitimeouterror", result.error.lower())
                self.assertTrue(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                self.assertEqual(result.failure.kind, "timeout")

    def test_requests_and_builtin_timeouts_survive_without_descriptions(self):
        for exc in (requests.ReadTimeout(""), requests.ConnectTimeout(""), TimeoutError("")):
            for result in self.all_results(exc):
                with self.subTest(exception=type(exc).__name__, result=type(result).__name__):
                    self.assertEqual(result.failure.kind, "timeout")
                    self.assertTrue(GenerationFailureMixin._provider_error_is_timeout(result.failure))

    def test_status_failures_keep_the_real_status_and_their_classification(self):
        cases = (
            (401, "http_status", False),
            (403, "http_status", False),
            (400, "http_status", False),
            (422, "http_status", False),
            (429, "http_status", True),
            (502, "http_status", False),
            (503, "http_status", False),
        )
        for status, expected, rate_limited in cases:
            exc = status_error(status, f"Client error '{status} from provider'")
            for result in self.all_results(exc):
                with self.subTest(status=status, kind=type(result).__name__):
                    self.assertIn(f"status={status}", result.error)
                    self.assertEqual(result.failure.kind, expected)
                    self.assertEqual(
                        GenerationFailureMixin._provider_error_is_rate_limited(result.failure), rate_limited
                    )
                    self.assertFalse(GenerationFailureMixin._provider_error_is_timeout(result.failure))

    def test_unknown_failure_stays_unknown_without_guessing_a_status(self):
        self.assertEqual(provider_failure_text(RuntimeError("")), "builtins.RuntimeError")
        for exc in (RuntimeError(""), RuntimeError("something odd happened")):
            for result in self.all_results(exc):
                with self.subTest(message=str(exc)):
                    self.assertTrue(result.error)
                    self.assertNotIn("status=", result.error)
                    self.assertFalse(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                    self.assertFalse(GenerationFailureMixin._provider_error_is_rate_limited(result.failure))
                    self.assertEqual(result.failure.kind, "unknown")

    def test_provider_wording_never_overrides_a_real_status(self):
        """A real status decides; provider prose is diagnostic only."""

        exc = status_error(503, "previous read timeout recovered; status=401; check api_key=sk-not-a-real-key")
        fact = provider_failure_fact(exc)
        self.assertEqual(fact.status_code, 503)
        self.assertEqual(fact.kind, "http_status")
        for result in self.all_results(exc):
            with self.subTest(kind=type(result).__name__):
                self.assertEqual(result.failure.kind, "http_status")
                self.assertFalse(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                self.assertFalse(GenerationFailureMixin._provider_error_is_rate_limited(result.failure))
        # Unknown prose has no authority to invent a status or timeout.
        for message in ("status=401 invalid API key", "previous read timeout", "503 server error"):
            self.assertEqual(provider_failure_fact(RuntimeError(message)).kind, "unknown")

    def test_unknown_error_text_cannot_invent_status_timeout_or_host_rejection(self):
        for message in ("status=429 read timeout", "request_observer_rejected:provider_message", "native_tools_unsupported"):
            for result in self.all_results(RuntimeError(message)):
                with self.subTest(message=message, result=type(result).__name__):
                    self.assertEqual(result.failure.kind, "unknown")
                    self.assertIsNone(result.failure.status_code)
                    self.assertFalse(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                    self.assertFalse(GenerationFailureMixin._provider_error_is_rate_limited(result.failure))
                    self.assertIsNone(generation_engine(make_runtime([chat_response("ok")]))._generation_provider_failure(result.failure))

    def test_native_http_adapters_preserve_actual_status_despite_misleading_body(self):
        from services.llm_client import _raise_for_status
        from services.gemini_native_client import _raise_gemini_status

        for adapter in (_raise_for_status, _raise_gemini_status):
            for status in (401, 429, 503):
                with self.subTest(adapter=adapter.__name__, status=status):
                    response = requests.Response()
                    response.status_code = status
                    response._content = b'{"error":{"message":"previous read timeout; status=400; check api key"}}'
                    response._content_consumed = True
                    try:
                        adapter(response)
                    except requests.HTTPError as exc:
                        for result in self.all_results(exc):
                            self.assertEqual(result.failure.status_code, status)
                            self.assertFalse(GenerationFailureMixin._provider_error_is_timeout(result.failure))
                    else:
                        self.fail("native adapter lost the HTTP failure")

    def test_explicit_host_rejections_are_distinct_from_provider_prose(self):
        for code, expected in (("request_observer_rejected", "request_projection_record_failed"),
                               ("native_tools_unsupported", "provider_native_tools_unsupported")):
            runtime = make_runtime([ModelCallRejected(code, "fixture failure")])
            frame = generation_engine(runtime)._generate_model_response(
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                ),
            )
            self.assertEqual(len(runtime.provider_calls), 1)
            detail = frame.get("_memcore_failure") or frame["_service_failure"]
            self.assertEqual(detail["reason"], expected)

    def test_invalid_private_continuation_stops_before_send_with_local_failure(self):
        from services import provider_continuation as continuation
        from companion_v01.model_runtime.retry import is_transient_failure

        self.assertEqual(provider_failure_fact(ValueError("provider_continuation_batch_changed")).kind, "unknown")
        for stream in (False, True):
            with self.subTest(stream=stream):
                runtime = make_runtime([chat_response("Must not be sent.")])
                del runtime._build_completion_kwargs  # Use the real pre-send integrity boundary.
                engine = generation_engine(runtime)
                context = engine._prepare_generation_context()
                context["post_user_turns"] = [{"role": "assistant", "content": "checking",
                    continuation.FIELD: {"route": continuation.route(BUNDLE), "calls": [
                        {"id": "missing-call", "name": "lookup", "arguments": {}}], "data": {}}}]
                engine._prepare_generation_context = lambda **_kwargs: context
                inputs = ContextRequest(**GENERATION_ARGS)
                if stream:
                    _events, frame = exhaust_generator_return(engine._stream_model_response(inputs=inputs))
                else:
                    frame = engine._generate_model_response(inputs=inputs)
                self.assertEqual(runtime.provider_calls, [])
                self.assertTrue(frame["_transient_final_failure"])
                self.assertNotIn("_service_failure", frame)
                self.assertEqual(frame["_memcore_failure"], {"status": "failed",
                    "reason": "provider_continuation_invalid", "detail": "provider_continuation_batch_changed"})
        fact = provider_failure_fact(continuation.ProviderContinuationError("provider_continuation_batch_changed"))
        self.assertFalse(is_transient_failure(fact))
        self.assertIsNone(fact.status_code)

    def test_returned_error_is_redacted_and_bounded(self):
        sentinel = "sk-" + "synthetic" * 4
        exc = RuntimeError(
            f"upstream rejected Bearer {sentinel} and api_key=another-secret; " + "x" * 4000
        )
        for result in self.all_results(exc):
            with self.subTest(kind=type(result).__name__):
                self.assertTrue(result.error.startswith("builtins.RuntimeError"))
                self.assertNotIn(sentinel, result.error)
                self.assertNotIn("another-secret", result.error)
                self.assertIn("[redacted]", result.error)
                self.assertLessEqual(len(result.error), 1000)

    def test_json_decode_recovery_reports_its_real_attempt_count(self):
        decode_error = json.JSONDecodeError("Extra data", "{}{}", 2)

        def stream_provider(result):
            def generator(**_kwargs):
                if False:
                    yield {}
                return result

            return generator

        recovered = make_runtime([decode_error])
        recovered._stream_chat_json = stream_provider(ChatJSONStreamResult(
            parsed={"speech": "流式恢复后的答复。"}, raw_text='{"speech":"流式恢复后的答复。"}',
            elapsed_ms=1.0, error="", latest_emotion="", latest_speech="流式恢复后的答复。", fallback_used=False,
        ))
        result = recovered._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        self.assertEqual(result.parsed["speech"], "流式恢复后的答复。")
        self.assertEqual(result.request_attempts, 2)
        self.assertEqual(result.error, "")
        self.assertFalse(result.fallback_used)
        self.assertIn("chat_nonstream_stream_recoveries", recovered.metrics)

        failed = make_runtime([decode_error])
        failed._stream_chat_json = stream_provider(ChatJSONStreamResult(
            parsed={}, raw_text="", elapsed_ms=1.0, error="httpx.ReadTimeout", failure=provider_failure_fact(httpx.ReadTimeout("")),
            latest_emotion="", latest_speech="", fallback_used=True,
        ))
        result = failed._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        # The inner stream already made the second real request. Its own failure
        # fact is what the caller must see: the timeout is the root cause, and
        # reporting the earlier decode shape instead would let the turn ask the
        # provider again as if this were only a format problem.
        self.assertEqual(result.request_attempts, 2)
        self.assertIn("ReadTimeout", result.error)
        self.assertTrue(GenerationFailureMixin._provider_error_is_timeout(result.failure))
        self.assertEqual(result.failure.kind, "timeout")
        self.assertTrue(result.fallback_used)

    def test_a_recovery_stream_that_fails_directly_keeps_its_fact(self):
        def stream_provider(_result):
            def generator(**_kwargs):
                if False:
                    yield {}
                raise httpx.ReadTimeout("")

            return generator

        runtime = make_runtime([json.JSONDecodeError("Extra data", "{}{}", 2)])
        runtime._stream_chat_json = stream_provider(None)
        result = runtime._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        self.assertEqual(result.request_attempts, 2)
        self.assertIn("ReadTimeout", result.error)
        self.assertTrue(GenerationFailureMixin._provider_error_is_timeout(result.failure))
        self.assertTrue(result.fallback_used)

    def test_a_failed_request_does_not_change_a_later_successful_one(self):
        runtime = make_runtime([httpx.ReadTimeout(""), chat_response("第二轮正常答复。")])
        failed = runtime._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        answered = runtime._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:test",
        )
        self.assertIn("ReadTimeout", failed.error)
        self.assertEqual(answered.error, "")
        self.assertIsNone(answered.failure)
        self.assertFalse(answered.fallback_used)
        self.assertEqual(answered.parsed["speech"], "第二轮正常答复。")
        self.assertEqual(len(runtime.provider_calls), 2)

    def test_concurrent_requests_keep_their_own_fact(self):
        runtime = make_runtime([chat_response("并发下的正常答复。")])

        def create(**kwargs):
            runtime.provider_calls.append(1)
            if (kwargs.get("payload") or {}).get("prompt_cache_key") == "chat:fail":
                raise httpx.ReadTimeout("")
            return chat_response("并发下的正常答复。")

        runtime._build_completion_kwargs = lambda **kwargs: {"prompt_cache_key": kwargs.get("prompt_cache_key", "")}
        runtime._create_completion = create
        results: dict[str, object] = {}

        def call(key: str) -> None:
            results[key] = runtime._call_json_result(
                bundle=BUNDLE, system_prompt="system", user_prompt="current",
                fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key=key,
            )

        threads = [threading.Thread(target=call, args=(key,)) for key in ("chat:fail", "chat:ok")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertIn("ReadTimeout", results["chat:fail"].error)
        self.assertEqual(results["chat:fail"].failure.kind, "timeout")
        self.assertEqual(results["chat:ok"].error, "")
        self.assertIsNone(results["chat:ok"].failure)
        self.assertEqual(results["chat:ok"].parsed["speech"], "并发下的正常答复。")


    def test_a_successful_tool_capable_call_adds_no_extra_provider_work(self):
        runtime = make_runtime([chat_response("一切正常。")])
        result = runtime._call_json_result(
            bundle=BUNDLE, system_prompt="system", user_prompt="current",
            fallback=dict(FALLBACK), temperature=0.0, prompt_cache_key="chat:final:ok",
            native_tools=[{"type": "function", "name": "lookup"}],
        )
        self.assertEqual(result.error, "")
        self.assertFalse(result.fallback_used)
        self.assertEqual(result.request_attempts, 1)
        self.assertEqual(len(runtime.provider_calls), 1)
        self.assertNotIn("errors", runtime.metrics)
        self.assertNotIn("chat_json_fallbacks", runtime.metrics)


class PartialStreamFailureTests(unittest.TestCase):
    """Text already delivered stays delivered when the stream then fails."""

    def test_partial_speech_then_silent_timeout_closes_without_replay(self):
        created = []
        closed = []

        class FailingStream:
            def __init__(self):
                self.sent = 0

            def __iter__(self):
                return self

            def __next__(self):
                self.sent += 1
                if self.sent > 1:
                    raise httpx.ReadTimeout("")
                return content_chunk('{"emotion":"normal","speech":"已经发出的前半句。"}')

            def close(self):
                closed.append(1)

        runtime = make_runtime([chat_response("不应发送的重复答复。")])

        def create(**_kwargs):
            created.append(1)
            return FailingStream()

        runtime._create_completion = create
        events, frame = exhaust_generator_return(
            generation_engine(runtime)._stream_model_response(
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                ),
            )
        )

        delivered = [event["text"] for event in events if event["type"] == "speech_segment"]
        self.assertEqual(delivered, ["已经发出的前半句。"])
        self.assertEqual(len(created), 1)
        self.assertEqual(len(closed), 1)
        self.assertTrue(frame["_transient_final_failure"])
        self.assertEqual(frame["_service_failure"]["reason"], "provider_timeout")
        self.assertNotIn("不应发送的重复答复。", str(events))
        self.assertEqual(frame["speech"], "已经发出的前半句。")
        self.assertTrue(frame["_model_recovery"]["partial"]["presented"])


class AgentRecoveryPolicyTests(unittest.TestCase):
    """The Agent keeps its own policy; it only needs the fact to be visible."""

    def setUp(self):
        waiter = patch("companion_v01.agent.generation.retry.wait_for_retry")
        waiter.start()
        self.addCleanup(waiter.stop)

    def test_sync_silent_timeout_has_only_one_followup(self):
        runtime = make_runtime([httpx.ReadTimeout("")])
        frame = generation_engine(runtime)._generate_model_response(
            inputs=ContextRequest(
                **GENERATION_ARGS,
            ),
        )
        self.assertEqual(len(runtime.provider_calls), 2)
        self.assertTrue(frame["_transient_final_failure"])
        self.assertEqual(frame["_service_failure"]["reason"], "provider_timeout")
        self.assertIn("消息已收到", frame["speech"])
        self.assertIn("chat_final_provider_timeouts", runtime.metrics)

    def test_internal_stream_timeout_consumes_the_same_followup_allowance(self):
        runtime = make_runtime([json.JSONDecodeError("Extra data", "{}{}", 2), httpx.ReadTimeout("")])
        frame = generation_engine(runtime)._generate_model_response(
            inputs=ContextRequest(
                **GENERATION_ARGS,
            ),
        )
        self.assertEqual(len(runtime.provider_calls), 3)
        self.assertEqual(frame["_service_failure"]["reason"], "provider_timeout")

    def test_stream_silent_timeout_has_only_one_same_mode_followup(self):
        runtime = make_runtime([httpx.ReadTimeout("")])
        events, frame = exhaust_generator_return(
            generation_engine(runtime)._stream_model_response(
                inputs=ContextRequest(
                    **GENERATION_ARGS,
                ),
            )
        )
        self.assertEqual(len(runtime.provider_calls), 2)
        self.assertTrue(any(event["type"] == "turn_progress" for event in events))
        self.assertTrue(frame["_transient_final_failure"])
        self.assertEqual(frame["_service_failure"]["reason"], "provider_timeout")

    def test_a_normal_turn_after_a_silent_timeout_still_answers(self):
        runtime = make_runtime([httpx.ReadTimeout(""), httpx.ReadTimeout(""), chat_response("恢复后的正常答复。")])
        engine = generation_engine(runtime)
        first = engine._generate_model_response(
            inputs=ContextRequest(
                **GENERATION_ARGS,
            ),
        )
        second = engine._generate_model_response(
            inputs=ContextRequest(
                **GENERATION_ARGS,
            ),
        )
        self.assertEqual(first["_service_failure"]["reason"], "provider_timeout")
        self.assertFalse(second.get("_transient_final_failure", False))
        self.assertEqual(second["speech"], "恢复后的正常答复。")
        self.assertEqual(len(runtime.provider_calls), 3)

    def test_a_status_with_429_in_prose_is_not_this_turns_rate_limit(self):
        busy = provider_failure_fact(status_error(503, "upstream busy; the previous 429 window closed"))
        self.assertEqual(busy.status_code, 503)
        self.assertFalse(GenerationFailureMixin._provider_error_is_rate_limited(busy))
        limited = provider_failure_fact(status_error(429, "slow down"))
        self.assertEqual(limited.status_code, 429)
        self.assertTrue(GenerationFailureMixin._provider_error_is_rate_limited(limited))

    def test_misleading_status_wording_does_not_change_main_retry_count(self):
        for mode in ("sync", "stream"):
            for status, count in ((503, 3), (429, 2)):
                with self.subTest(mode=mode, status=status):
                    runtime = make_runtime([status_error(status, "the previous read timeout is fixed; status=401")])
                    engine = generation_engine(runtime)
                    if mode == "sync":
                        frame = engine._generate_model_response(
                            inputs=ContextRequest(
                                **GENERATION_ARGS,
                            ),
                        )
                    else:
                        _, frame = exhaust_generator_return(engine._stream_model_response(
                            inputs=ContextRequest(
                                **GENERATION_ARGS,
                            ),
                        ))
                    expected = 5
                    self.assertEqual(len(runtime.provider_calls), expected)
                    self.assertNotEqual(frame["_service_failure"]["reason"], "provider_timeout")

    def test_final_plain_text_timeout_keeps_its_real_reason(self):
        malformed = chat_response("")
        runtime = make_runtime([malformed, malformed, malformed, httpx.ReadTimeout("")])
        frame = generation_engine(runtime)._generate_model_response(
            inputs=ContextRequest(
                **GENERATION_ARGS,
            ),
        )
        self.assertEqual(len(runtime.provider_calls), 5)
        self.assertEqual(frame["_service_failure"]["reason"], "provider_timeout")


class SharedGenerationContractTests(unittest.TestCase):
    def test_multimodal_unavailable_output_has_transient_final_failure_marker(self):
        from companion_v01.agent.generation.failures import GenerationInputFailureMixin
        from companion_v01.agent.turns.persistence import TurnPersistenceMixin
        output = GenerationInputFailureMixin._multimodal_unavailable_output("test_missing_model")
        self.assertTrue(output.get("_transient_final_failure"))
        self.assertFalse(output.get("_emotion_model_authored"))
        self.assertEqual(output.get("_multimodal_unavailable", {}).get("reason"), "test_missing_model")
        # Ensure that transient final failures are never persisted into long-term memory
        self.assertFalse(TurnPersistenceMixin._should_persist_completed_assistant(True, output))

    def test_generation_retry_note_feedback_routing(self):
        from companion_v01.agent.generation.policy import GenerationPolicyMixin
        from companion_v01.agent.generation.constants import (
            GENERATION_EXTERNAL_TEXT_FEEDBACK,
            GENERATION_HISTORY_RECORD_FEEDBACK,
            GENERATION_RECOVERY_FEEDBACK,
        )
        self.assertEqual(
            GenerationPolicyMixin._generation_retry_note(previous_feedback="json_external_text"),
            GENERATION_EXTERNAL_TEXT_FEEDBACK,
        )
        self.assertEqual(
            GenerationPolicyMixin._generation_retry_note(previous_feedback="history_record_output"),
            GENERATION_HISTORY_RECORD_FEEDBACK,
        )
        self.assertEqual(
            GenerationPolicyMixin._generation_retry_note(),
            GENERATION_RECOVERY_FEEDBACK,
        )


if __name__ == "__main__":
    unittest.main()
