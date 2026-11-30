from __future__ import annotations

import asyncio
import tempfile
import unittest
from types import SimpleNamespace

from capcore import CapabilityResult

from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult, operation_tool_result
from companion_v01.tools.handlers.adapters import AdapterCapabilityToolHandler
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from tests.support.plugin_engine import CAPABILITY_ID, RecordingAdapter


class ProgramOutputContractTests(unittest.TestCase):
    def test_external_adapter_program_values_preserve_structure_text_and_errors(self) -> None:
        adapter = RecordingAdapter()
        descriptor = asyncio.run(adapter.list_capabilities())[0]
        with tempfile.TemporaryDirectory() as root:
            handler = AdapterCapabilityToolHandler(capability_id=CAPABILITY_ID, adapter=adapter,
                                                   descriptor=descriptor, config_base_dir=root)
            context = ToolExecutionContext("alice", "session", 1, {}, client_mode="desktop_pet",
                                           result_consumer="program")
            cases = [
                (CapabilityResult(is_error=False, status="ok", content={"items": [1, 2]}), {"items": [1, 2]}),
                (CapabilityResult(is_error=False, status="ok", content="plain external text"), {"text": "plain external text"}),
                (CapabilityResult(is_error=False, status="ok", content="model prose", value=0), 0),
                (CapabilityResult(is_error=False, status="ok", content="model prose", value=False), False),
                (CapabilityResult(is_error=False, status="ok", content="model prose", value=None), None),
                (CapabilityResult(is_error=True, status="failed", reason="external_failed", content="failure detail"), None),
            ]
            for raw, expected in cases:
                with self.subTest(result=raw):
                    adapter.result = raw
                    result = handler.execute(call={"type": CAPABILITY_ID, "arguments": {"query": "test"}}, context=context)
                    cap = result.capability_result
                    self.assertIsNotNone(cap, result)
                    self.assertEqual(cap.is_error, raw.is_error)
                    self.assertFalse(result.followup_context)
                    if raw.is_error:
                        self.assertFalse(cap.has_value)
                        self.assertEqual(cap.reason, "external_failed")
                    else:
                        self.assertTrue(cap.has_value)
                        self.assertEqual(cap.value, expected)
                        self.assertIs(type(cap.value), type(expected))

    def test_operation_payload_is_structured_without_followup_prose(self) -> None:
        result = operation_tool_result(
            tool_type="demo_operation",
            operation_result={
                "ok": True,
                "status": "found",
                "item": {"id": "item-1"},
                "followup_context": "展示用说明，不是程序数据。",
            },
        )

        self.assertIsInstance(result.capability_result, CapabilityResult)
        assert result.capability_result is not None
        self.assertEqual(result.capability_result.value, {
            "ok": True,
            "status": "found",
            "item": {"id": "item-1"},
        })
        self.assertNotIn("followup_context", result.capability_result.value)

    def test_text_only_operation_gets_explicit_text_value(self) -> None:
        result = operation_tool_result(
            tool_type="demo_text",
            operation_result={"ok": True, "status": "ok", "followup_context": "纯文本结果"},
        )

        assert result.capability_result is not None
        self.assertEqual(result.capability_result.value, {
            "ok": True,
            "status": "ok",
            "text": "纯文本结果",
        })

    def test_plain_text_operation_gets_text_value(self) -> None:
        result = operation_tool_result(tool_type="demo_text", operation_result="直接文本")

        assert result.capability_result is not None
        self.assertFalse(result.capability_result.is_error)
        self.assertEqual(result.capability_result.value, {"text": "直接文本"})

    def test_operation_failure_remains_error_and_keeps_reason(self) -> None:
        result = operation_tool_result(
            tool_type="demo_operation",
            operation_result={
                "ok": False,
                "status": "blocked",
                "reason": "permission_denied",
                "followup_context": "没有执行。",
            },
        )

        assert result.capability_result is not None
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(result.capability_result.status, "blocked")
        self.assertEqual(result.capability_result.reason, "permission_denied")
        self.assertNotIn("followup_context", result.capability_result.content)

    def test_legacy_text_handler_is_wrapped_only_for_program_consumers(self) -> None:
        result = ToolExecutionResult(
            tool_type="legacy_text",
            followup_context="浏览器观察摘要",
        )
        wrapped = OrchestrationHostExecutor._fallback_program_capability_result(result)

        assert wrapped.capability_result is not None
        self.assertEqual(wrapped.capability_result.value, {"text": "浏览器观察摘要"})

    def test_legacy_failure_text_is_not_promoted_to_success(self) -> None:
        result = ToolExecutionResult(
            tool_type="legacy_text",
            followup_context="操作没有完成",
            stream_events=[{"type": "tool_execution_failed", "status": "failed", "reason": "tool_failed"}],
        )
        wrapped = OrchestrationHostExecutor._fallback_program_capability_result(result)

        assert wrapped.capability_result is not None
        self.assertTrue(wrapped.capability_result.is_error)
        self.assertEqual(wrapped.capability_result.status, "failed")
        self.assertFalse(wrapped.capability_result.has_value)

    def test_error_marked_followup_is_not_wrapped_as_success(self) -> None:
        result = ToolExecutionResult(
            tool_type="legacy_text",
            followup_context="<tool_use_error>执行未确认</tool_use_error>",
        )
        wrapped = OrchestrationHostExecutor._fallback_program_capability_result(result)
        self.assertIsNone(wrapped.capability_result)

    def test_missing_text_remains_without_a_fabricated_contract(self) -> None:
        result = ToolExecutionResult(tool_type="empty_legacy")
        wrapped = OrchestrationHostExecutor._fallback_program_capability_result(result)
        self.assertIsNone(wrapped.capability_result)


if __name__ == "__main__":
    unittest.main()
