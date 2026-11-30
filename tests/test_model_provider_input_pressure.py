"""Exercise chat pressure at the real SDK/native adapter boundary, entirely offline."""

from contextlib import contextmanager
import json
import threading
import unittest
from unittest.mock import patch

import httpx
import requests
from openai import DefaultHttpxClient

from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.model_runtime.retry import RequestBudget, request_budget_scope
from companion_v01.model_runtime.runtime import LLMRuntime
from services.llm_client import build_llm_client


TOTAL = 1000
CHAT_USAGE = {"prompt_tokens": TOTAL, "completion_tokens": 10, "total_tokens": 1010,
              "prompt_tokens_details": {"cached_tokens": 970}}
RESPONSES_USAGE = {"input_tokens": TOTAL, "input_tokens_details": {"cached_tokens": 970},
                   "output_tokens": 10, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 1010}
ANTHROPIC_USAGE = {"input_tokens": 20, "cache_read_input_tokens": 970,
                   "cache_creation_input_tokens": 10, "output_tokens": 1}
GEMINI_USAGE = {"promptTokenCount": TOTAL, "cachedContentTokenCount": 970,
                "candidatesTokenCount": 10, "totalTokenCount": 1010}
TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]


def sse(value, event=""):
    data = value if isinstance(value, str) else json.dumps(value)
    return ((f"event: {event}\n" if event else "") + f"data: {data}\n\n").encode()


def chat_chunk(delta=None, *, reason=None, usage=None):
    return sse({"id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 0, "model": "test",
                "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": reason}],
                "usage": usage})


def chat_stream(text='{"speech":"Done."}', *, reason="stop", usage=CHAT_USAGE):
    return (chat_chunk({"content": text}) + chat_chunk({}, reason=reason)
            + (chat_chunk(usage=usage) if usage is not None else b"") + sse("[DONE]"))


def anthropic_stream(*, complete=True):
    def event(name, **fields):
        return sse({"type": name, **fields}, name)

    return (event("message_start", message={"model": "claude-test", "usage": ANTHROPIC_USAGE})
            + event("content_block_start", index=0, content_block={"type": "text", "text": ""})
            + event("content_block_delta", index=0, delta={"type": "text_delta", "text": '{"speech":"Done."}'})
            + event("content_block_stop", index=0)
            + event("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 10})
            + (event("message_stop") if complete else b""))


def gemini_stream(*, complete=True):
    return (sse({"candidates": [{"content": {"role": "model", "parts": [{"text": '{"speech":"Done."}'}]}}],
                 "usageMetadata": {**GEMINI_USAGE, "candidatesTokenCount": 1}})
            + (sse({"candidates": [{"finishReason": "STOP"}], "usageMetadata": GEMINI_USAGE}) if complete else b""))


def responses_stream(*, event_type="response.completed", status="completed", usage=RESPONSES_USAGE):
    delta = {"type": "response.output_text.delta", "delta": '{"speech":"Done."}', "item_id": "msg_test",
             "output_index": 0, "content_index": 0, "sequence_number": 0, "logprobs": []}
    response = responses_body(status=status, usage=usage)
    return sse(delta, delta["type"]) + sse({"type": event_type, "response": response, "sequence_number": 1}, event_type)


def responses_body(*, status="completed", usage=RESPONSES_USAGE, output=()):
    return {"id": "resp_test", "object": "response", "created_at": 0, "model": "test", "status": status,
            "output": list(output), "usage": usage, "parallel_tool_calls": True, "tool_choice": "auto", "tools": []}


def chat_completion(content, *, reason="stop", usage=CHAT_USAGE):
    return json.dumps({"id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "test",
                       "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                    "finish_reason": reason}], "usage": usage}).encode()


def finish(iterator):
    try:
        while True:
            next(iterator)
    except StopIteration as stopped:
        return stopped.value


class ReadFailure(httpx.SyncByteStream):
    def __init__(self, prefix):
        self.prefix = prefix

    def __iter__(self):
        yield self.prefix
        raise httpx.ReadError("offline body read failed")


class ProviderInputPressureTests(unittest.TestCase):
    @contextmanager
    def transport(self, protocol, *replies, host="api.openai.com", model="gpt-4o", cache_hints=False):
        sent = []
        remaining = iter(replies)

        def reply(body, url):
            payload = json.loads(body)
            sent.append((str(url), payload))
            return next(remaining)

        def sdk_send(request):
            code, content_type, body = reply(request.content, request.url)
            source = {"stream": body} if isinstance(body, httpx.SyncByteStream) else {"content": body}
            return httpx.Response(code, headers={"content-type": content_type}, **source)

        def native_send(_, request, **kwargs):
            code, content_type, body = reply(request.body, request.url)
            response = requests.Response()
            response.request, response.url, response.status_code = request, request.url, code
            response.headers["content-type"] = content_type
            response._content, response._content_consumed = body, True
            return response

        if protocol in {"openai", "responses"}:
            def offline_httpx(**kwargs):
                return DefaultHttpxClient(transport=httpx.MockTransport(sdk_send), trust_env=False, **kwargs)

            interceptor = patch("services.llm_client.DefaultHttpxClient", side_effect=offline_httpx)
        else:
            interceptor = patch.object(requests.Session, "send", autospec=True, side_effect=native_send)

        with interceptor:
            client = build_llm_client(api_key="offline-test", base_url=f"https://{host}/v1", protocol=protocol)
            runtime = LLMRuntime.__new__(LLMRuntime)
            runtime.settings = BotSettingsView(prompt_cache_hints_enabled=cache_hints)
            runtime._metrics = {}
            runtime._metrics_lock = runtime._bundle_lock = threading.RLock()
            runtime.chat = runtime.memcore_summary = ModelBundle(client, model)
            reports = []

            def observe(request):
                request["_compaction_usage_observer"] = reports.append

            args = {"system_prompt": "test JSON", "user_prompt": "question", "request_observer": observe}
            try:
                yield runtime, args, reports, sent
            finally:
                if protocol in {"openai", "responses"}:
                    client.close()

    def test_chat_wire_usage_only_on_known_routes_and_is_not_double_counted(self):
        for host, model, sends_option in [("api.openai.com", "gpt-4o", True),
                                          ("api.deepseek.com", "deepseek-chat", True),
                                          ("example.test", "gpt-4o", False)]:
            with self.subTest(host=host), self.transport(
                "openai", (200, "text/event-stream", chat_stream()), host=host, model=model,
            ) as (runtime, args, reports, sent):
                result = finish(runtime.stream_chat_json(**args, fallback={}))
                self.assertEqual(result.parsed, {"speech": "Done."})
                self.assertEqual(reports, [TOTAL])
                self.assertEqual(sent[0][1].get("stream_options"), {"include_usage": True} if sends_option else None)

    def test_native_usage_and_responses_usage_keep_the_provider_total(self):
        for protocol, wire in [("anthropic", anthropic_stream()), ("gemini", gemini_stream()),
                               ("responses", responses_stream()), ("responses", responses_stream(status=None))]:
            with self.subTest(protocol=protocol), self.transport(
                protocol, (200, "text/event-stream", wire),
            ) as (runtime, args, reports, sent), request_budget_scope(RequestBudget.generation()):
                result = finish(runtime.stream_chat_json(**args, fallback={}))
                self.assertEqual(result.parsed, {"speech": "Done."})
                self.assertEqual(reports, [TOTAL])
                self.assertNotIn("stream_options", sent[0][1])

    def test_usage_is_diagnostic_only_without_protocol_success(self):
        cases = {
            "anthropic_without_message_stop": ("anthropic", anthropic_stream(complete=False)),
            "gemini_without_stop": ("gemini", gemini_stream(complete=False)),
            "responses_incomplete": ("responses", responses_stream(event_type="response.incomplete", status="incomplete")),
            "responses_conflicting_state": ("responses", responses_stream(status="in_progress")),
            "chat_without_finish_reason": ("openai", chat_stream(reason=None)),
            "chat_truncated": ("openai", chat_stream(reason="length")),
            "chat_filtered": ("openai", chat_stream(reason="content_filter")),
        }
        for case, (protocol, wire) in cases.items():
            with self.subTest(case=case), self.transport(
                protocol, (200, "text/event-stream", wire),
            ) as (runtime, args, reports, _):
                finish(runtime.stream_chat_json(**args, fallback={}))
                self.assertEqual(runtime.snapshot_metrics()["reported_input_tokens"], TOTAL)
                self.assertEqual(reports, [])

    def test_closed_or_revoked_stream_does_not_report_pressure(self):
        for revoke in (False, True):
            with self.subTest(revoke=revoke), self.transport(
                "anthropic", (200, "text/event-stream", anthropic_stream()),
            ) as (runtime, args, reports, _):
                revoked = threading.Event()
                with cancellation_scope(revoked.is_set):
                    iterator = runtime.stream_chat_json(**args, fallback={})
                    self.assertEqual(next(iterator)["type"], "speech_chunk")
                    if revoke:
                        revoked.set()
                        with self.assertRaises(ModelRequestCancelled):
                            finish(iterator)
                    else:
                        iterator.close()
                self.assertEqual(runtime.snapshot_metrics()["reported_input_tokens"], TOTAL)
                self.assertEqual(reports, [])

    def test_missing_usage_is_not_an_error_and_a_completed_tool_round_counts(self):
        tool_call = {"index": 0, "id": "call_test", "type": "function",
                     "function": {"name": "lookup", "arguments": "{}"}}
        tool_wire = chat_chunk({"tool_calls": [tool_call]}) + chat_chunk({}, reason="tool_calls")
        tool_wire += chat_chunk(usage=CHAT_USAGE) + sse("[DONE]")
        with self.transport("openai", (200, "text/event-stream", chat_stream(usage=None)),
                            (200, "text/event-stream", tool_wire)) as (runtime, args, reports, _):
            missing = finish(runtime.stream_chat_json(**args, fallback={}))
            self.assertFalse(missing.error)
            self.assertEqual(reports, [])
            result = finish(runtime.stream_chat_json(**args, fallback={}, native_tools=TOOLS, plain_output=True))
            self.assertEqual(result.finish_reason, "tool_calls")
            self.assertEqual(reports, [TOTAL])

    def test_nonstream_truncation_cannot_win_over_the_successful_retry(self):
        with self.transport("openai", (200, "application/json", chat_completion("Partial", reason="length")),
                            (200, "application/json", chat_completion("Done."))) as (runtime, args, reports, sent):
            failure = runtime.call_chat_agent_result(**args)
            self.assertEqual(failure.error, "response_truncated")
            self.assertEqual(reports, [])
            self.assertEqual(runtime.call_chat_agent_result(**args).text, "Done.")
            self.assertEqual(reports, [TOTAL])
            self.assertEqual(runtime.snapshot_metrics()["reported_input_tokens"], TOTAL * 2)
            self.assertTrue(all("stream_options" not in body for _, body in sent))

    def test_nonstream_responses_usage_uses_the_explicit_provider_state(self):
        output = [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                   "content": [{"type": "output_text", "text": "Done.", "annotations": []}]}]
        replies = [(200, "application/json", json.dumps(responses_body(status=status, output=output)).encode())
                   for status in ("in_progress", "completed")]
        with self.transport("responses", *replies) as (runtime, args, reports, _):
            runtime.call_chat_agent_result(**args)
            self.assertEqual(reports, [])
            self.assertEqual(runtime.call_chat_agent_result(**args).text, "Done.")
            self.assertEqual(reports, [TOTAL])

    def test_async_responses_read_failure_cannot_report_the_attempts_usage(self):
        with self.transport("responses", (200, "text/event-stream", ReadFailure(responses_stream())),
                            (200, "text/event-stream", responses_stream())) as (runtime, args, reports, sent), \
                request_budget_scope(RequestBudget.generation()):
            failed = finish(runtime.stream_chat_json(**args, fallback={}))
            self.assertEqual(failed.failure.kind, "connection")
            self.assertEqual(runtime.snapshot_metrics()["reported_input_tokens"], TOTAL)
            self.assertEqual(reports, [])
            recovered = finish(runtime.stream_chat_json(**args, fallback={}))
            self.assertFalse(recovered.error)
            self.assertEqual(reports, [TOTAL])
            self.assertEqual(len(sent), 2)

    def test_cache_compatibility_resend_only_reports_the_successful_send(self):
        unsupported = json.dumps({"error": {"message": "Unsupported parameter: prompt_cache_key"}}).encode()
        with self.transport("openai", (400, "application/json", unsupported),
                            (200, "text/event-stream", chat_stream()), cache_hints=True) as (runtime, args, reports, sent):
            result = finish(runtime.stream_chat_json(**args, fallback={}, prompt_cache_key="test-cache"))
            self.assertFalse(result.error)
            self.assertEqual(reports, [TOTAL])
            self.assertEqual(len(sent), 2)
            self.assertIn("prompt_cache_key", sent[0][1])
            self.assertNotIn("prompt_cache_key", sent[1][1])

    def test_sdk_json_decode_replay_reports_only_the_completed_stream(self):
        broken = chat_completion('{"speech":"ignored"}') + b"{}"
        with self.transport("openai", (200, "application/json", broken),
                            (200, "text/event-stream", chat_stream())) as (runtime, args, reports, sent), \
                request_budget_scope(RequestBudget.generation()):
            result = runtime.call_chat_json_result(**args, fallback={})
            self.assertFalse(result.error)
            self.assertEqual(result.parsed, {"speech": "Done."})
            self.assertEqual([body.get("stream", False) for _, body in sent], [False, True])
            self.assertEqual(reports, [TOTAL])

    def test_maintenance_usage_is_never_chat_pressure(self):
        with self.transport("openai", (200, "text/event-stream", chat_stream('{"memo":"Maintained."}'))) as (
                runtime, _, reports, _):
            result = runtime.call_memcore_json(system_prompt="return JSON", user_prompt="summarize", fallback={})
            self.assertEqual(result, {"memo": "Maintained."})
            self.assertEqual(reports, [])
            metrics = runtime.snapshot_metrics()
            self.assertEqual(metrics["memcore_reported_input_tokens"], TOTAL)
            self.assertNotIn("reported_input_tokens", metrics)
