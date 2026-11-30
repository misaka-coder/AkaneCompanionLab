"""The shared plain-text + native-tool entry over real provider protocols.

The child working loop reads its answer through this entry, so it must work on
the wire the project actually speaks, not only on a fake model object.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import httpx
import requests
from openai import OpenAI

from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.tools.protocol.invocation import (
    NATIVE_TOOL_CALLS_FIELD,
    TOOL_INVOCATION_ID_FIELD,
    TOOL_SOURCE_FIELD,
)
from services.llm_client import AnthropicCompatClient


def _openai_body(payload, *, content, tool_calls=None, finish_reason="stop"):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message = {"role": "assistant", "content": content, "tool_calls": tool_calls}
    return json.dumps({
        "id": "recorded", "object": "chat.completion", "created": 1, "model": "wire-test",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }).encode()


def _anthropic_body(payload, *, content, tool_use=None, stop_reason="end_turn"):
    blocks = [{"type": "text", "text": content}] if content else []
    if tool_use:
        blocks.append({"type": "tool_use", "id": tool_use["id"], "name": tool_use["name"],
                       "input": tool_use["input"]})
    return json.dumps({
        "id": "recorded", "type": "message", "role": "assistant", "model": "wire-test",
        "content": blocks, "stop_reason": stop_reason,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    })


class AgentModelAdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.payloads = []

    def runtime(self, protocol, responder):
        stack = ExitStack()
        self.addCleanup(stack.close)
        if protocol == "openai":
            def handler(request):
                payload = json.loads(request.content)
                self.payloads.append(payload)
                return httpx.Response(200, content=responder(payload),
                                      headers={"content-type": "application/json"})
            client = OpenAI(api_key="controlled-placeholder", base_url="http://test.invalid/v1",
                            http_client=httpx.Client(transport=httpx.MockTransport(handler)))
            client._akane_protocol = "openai"
            stack.callback(client.close)
        else:
            client = AnthropicCompatClient(api_key="controlled-placeholder", base_url="http://test.invalid")

            def post(_url, **kwargs):
                self.payloads.append(kwargs["json"])
                response = requests.Response()
                response.status_code = 200
                body = responder(kwargs["json"])
                response._content = body.encode("utf-8") if isinstance(body, str) else body
                response._content_consumed = True
                return response

            stack.enter_context(patch("services.llm_client.requests.post", side_effect=post))
        bundle = ModelBundle(client, "wire-test")
        for name in ("_build_chat_bundle", "_build_aux_bundle", "_build_memcore_summary_bundle"):
            stack.enter_context(patch.object(LLMRuntime, name, return_value=bundle))
        stack.enter_context(patch.object(LLMRuntime, "_build_vision_bundle", return_value=None))
        return LLMRuntime(settings=BotSettingsView(), log_dir=self.root / "llm")

    def call(self, runtime, **kwargs):
        return runtime.call_chat_agent_result(
            system_prompt="You are a child worker.", user_prompt="Do the task.",
            prompt_cache_key="akane-subagent-v1", **kwargs
        )

    def test_openai_plain_text_is_the_answer_and_no_json_is_requested(self):
        runtime = self.runtime("openai", lambda payload: _openai_body(payload, content="读取完成，结论是 42。"))
        result = self.call(runtime, native_tools=None)
        self.assertFalse(result.error, result.error)
        self.assertEqual(result.text, "读取完成，结论是 42。")
        self.assertEqual(result.native_tool_calls, [])
        self.assertEqual(result.finish_reason, "stop")
        # The working request must not force a JSON document any more.
        self.assertNotIn("response_format", self.payloads[-1])

    def test_openai_text_and_native_call_are_both_preserved(self):
        tools = [{"type": "function", "function": {
            "name": "read_file", "description": "read", "parameters": {"type": "object", "properties": {}}}}]
        runtime = self.runtime("openai", lambda payload: _openai_body(
            payload, content="我先看一下源码。",
            tool_calls=[{"id": "call_1", "type": "function",
                         "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})}}],
            finish_reason="tool_calls"))
        result = self.call(runtime, native_tools=tools)
        self.assertFalse(result.error, result.error)
        self.assertEqual(result.text, "我先看一下源码。")
        self.assertEqual(len(result.native_tool_calls), 1)
        call = result.native_tool_calls[0]
        self.assertEqual(call["type"], "read_file")
        self.assertEqual(call["path"], "a.py")
        self.assertEqual(call[TOOL_INVOCATION_ID_FIELD], "call_1")
        self.assertEqual(call[TOOL_SOURCE_FIELD], "native_openai")

    def test_openai_truncation_is_a_real_failure_with_the_partial_text(self):
        runtime = self.runtime("openai", lambda payload: _openai_body(
            payload, content="还没写完的半句", finish_reason="length"))
        result = self.call(runtime, native_tools=None)
        self.assertEqual(result.error, "response_truncated")
        self.assertTrue(result.truncated)
        self.assertEqual(result.text, "还没写完的半句")

    def test_anthropic_text_and_tool_use_keep_provider_continuation(self):
        tools = [{"type": "function", "function": {
            "name": "read_file", "description": "read", "parameters": {"type": "object", "properties": {}}}}]
        runtime = self.runtime("anthropic", lambda payload: _anthropic_body(
            payload, content="先读一下。",
            tool_use={"id": "toolu_1", "name": "read_file", "input": {"path": "a.py"}},
            stop_reason="tool_use"))
        result = self.call(runtime, native_tools=tools)
        self.assertFalse(result.error, result.error)
        self.assertEqual(result.text, "先读一下。")
        self.assertEqual(len(result.native_tool_calls), 1)
        self.assertEqual(result.native_tool_calls[0][TOOL_INVOCATION_ID_FIELD], "toolu_1")
        self.assertEqual(result.native_tool_calls[0]["path"], "a.py")
        # Signed provider material stays with the assistant message it belongs to.
        self.assertTrue(result.continuation)

    def test_provider_failure_keeps_its_real_reason(self):
        def responder(_payload):
            raise httpx.ReadTimeout("")

        runtime = self.runtime("openai", responder)
        result = self.call(runtime, native_tools=None)
        self.assertTrue(result.error)
        self.assertIsNotNone(result.failure)
        self.assertEqual(result.text, "")
        self.assertNotIn(TOOL_SOURCE_FIELD, str(result.native_tool_calls))


if __name__ == "__main__":
    unittest.main()
