from __future__ import annotations

import unittest
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from capcore import CapabilityToolSpec

import config

from companion_v01.tools.exposure.contracts import ContractBoundHandler, contract_snapshot
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD, TOOL_INVOCATION_ID_FIELD, TOOL_PARSE_ERROR_FIELD, TOOL_RAW_ARGUMENTS_FIELD, ToolInvocation
from companion_v01.model_runtime.runtime import LLMRuntime



from companion_v01.tools.execution.preparation import (
    validate_tool_call as _orchestration_validate_tool_call,
)
from companion_v01.tools.execution.dispatch import (
    execute_tool_invocation as _orchestration_execute_tool_invocation,
)
from companion_v01.tools.execution.dispatch import execute_tool_call as _orchestration_execute_tool_call
from companion_v01.tools.protocol.native import (
    build_native_tool_decision_plan as _orchestration_build_native_tool_decision_plan,
)

class NativePlanAdmissionTests(unittest.TestCase):
    def test_missing_or_invalid_handlers_return_an_observable_disabled_plan(self):
        with patch.object(config, "ENABLE_NATIVE_TOOL_DECISION", True):
            for handlers in (None, [], ["not-a-handler-map"], "not-a-handler-map"):
                with self.subTest(handlers=handlers):
                    plan = _orchestration_build_native_tool_decision_plan(
                        handlers,
                        allow_tool_call=True,
                        provider_supports_native_tools=True,
                    )
                    self.assertEqual((plan.status, plan.reason), ("disabled", "native_tool_handlers_missing"))
                    self.assertEqual(plan.tools, [])

    def test_disabled_native_decisions_do_not_inspect_handlers(self):
        for enabled, allowed, reason in (
            (True, False, "tool_call_not_allowed"),
            (False, True, "native_tool_decision_disabled"),
        ):
            with self.subTest(enabled=enabled, allowed=allowed):
                with patch.object(config, "ENABLE_NATIVE_TOOL_DECISION", enabled):
                    plan = _orchestration_build_native_tool_decision_plan(
                        None,
                        allow_tool_call=allowed,
                        provider_supports_native_tools=True,
                    )
                self.assertEqual((plan.status, plan.reason), ("disabled", reason))
                self.assertEqual(plan.tools, [])


class InternalInvocationAdmissionTests(unittest.TestCase):
    def test_typed_validation_resolves_the_selected_handlers_once(self):
        handler = SimpleNamespace(normalize_call=lambda call: dict(call))
        engine = SimpleNamespace(_resolve_tool_handlers=Mock(return_value={"demo": handler}))
        selection = SimpleNamespace()
        call = ToolInvocation(name="demo", arguments={"text": "hello"}, capability_selection=selection)

        result = _orchestration_validate_tool_call(
            engine, call, profile_user_id="alice", session_id="session", domain_profile_id="domain"
        )

        self.assertTrue(result.ok)
        engine._resolve_tool_handlers.assert_called_once_with(
            client_context=None,
            profile_user_id="alice",
            session_id="session",
            domain_profile_id="domain",
            capability_selection=selection,
        )

    def test_malformed_wire_arguments_do_not_probe_tool_handlers(self):
        for tool in ("demo", "computer_use"):
            with self.subTest(tool=tool):
                engine = SimpleNamespace(_resolve_tool_handlers=Mock(return_value={}))
                result = _orchestration_validate_tool_call(
                    engine,
                    ToolInvocation(name=tool, parse_error="invalid_tool_arguments_json", raw_arguments='{"action":'),
                )
                self.assertFalse(result.ok)
                self.assertEqual(result.code, "invalid_tool_arguments_json")
                engine._resolve_tool_handlers.assert_not_called()


class ExecutionAdmissionTests(unittest.TestCase):
    def engine_with_revoked_binding(self):
        state = {"available": True}

        class Handler:
            tool_type = "demo"

            def __init__(self):
                self.normalized_inputs = []
                self.executed_calls = []

            def tool_spec(self):
                return CapabilityToolSpec(
                    capability_id=self.tool_type,
                    display_name="Demo",
                    description="Demo tool",
                    input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=("desktop",),
                )

            def normalize_call(self, call):
                self.normalized_inputs.append(dict(call))
                state["available"] = False
                return {"type": self.tool_type, "text": str(call.get("text") or "").strip()}

            def execute(self, *, call, context):
                self.executed_calls.append(dict(call))
                return ToolExecutionResult(tool_type=self.tool_type, followup_context="executed")

        handler = Handler()
        snapshot = contract_snapshot(handler, scope="test-scope")
        bound = ContractBoundHandler(
            handler,
            snapshot,
            current_handler=lambda tool_name: handler if tool_name == "demo" and state["available"] else None,
        )
        engine = SimpleNamespace(
            _resolve_tool_handlers=Mock(return_value={"demo": bound}),
        )
        return engine, handler

    def test_handler_loss_after_validation_returns_a_paired_unavailable_result(self):
        engine, handler = self.engine_with_revoked_binding()
        result, envelope = _orchestration_execute_tool_invocation(
            engine,
            invocation=ToolInvocation(name="demo", id="call-disappeared", arguments={"text": "hello"}),
            profile_user_id="alice",
            session_id="session",
            visual_payload={},
            now_ts=1,
        )

        self.assertIsNotNone(result)
        self.assertEqual(envelope.invocation_id, "call-disappeared")
        self.assertEqual(envelope.status, "unavailable")
        self.assertEqual(envelope.data["code"], "capability_not_available")
        self.assertEqual(result.stream_events, envelope.events)
        self.assertIn("capability_not_available", result.followup_context)
        self.assertEqual(len(handler.normalized_inputs), 1)
        self.assertEqual(handler.executed_calls, [])
        engine._resolve_tool_handlers.assert_called_once()

    def test_native_execution_does_not_drop_handler_loss_feedback(self):
        engine, handler = self.engine_with_revoked_binding()
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[
            SimpleNamespace(id="call-disappeared-native", function=SimpleNamespace(
                name="demo", arguments=json.dumps({"text": "hello"}))),
        ]))])
        wire, = LLMRuntime()._extract_native_tool_calls(response)
        result = _orchestration_execute_tool_call(
            engine,
            tool_call=wire,
            profile_user_id="alice",
            session_id="session",
            visual_payload={},
            now_ts=1,
        )

        self.assertIsNotNone(result)
        self.assertIn("capability_not_available", result.followup_context)
        self.assertEqual(result.stream_events[0]["reason"], "capability_not_available")
        self.assertEqual(len(handler.normalized_inputs), 1)
        self.assertEqual(handler.executed_calls, [])
        engine._resolve_tool_handlers.assert_called_once()


class ExecutionResultHonestyTests(unittest.TestCase):
    """Execution receipts must not upgrade an unknown or malformed result."""

    @staticmethod
    def _spec(capability_id: str) -> CapabilityToolSpec:
        return CapabilityToolSpec(
            capability_id=capability_id,
            display_name="Honesty fixture",
            description="Test-only handler for result-shape boundaries.",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
            risk="low",
            confirm="never",
            effects=("test",),
            visible_in=("desktop",),
        )

    def test_resolver_fault_is_not_flattened_into_unavailable(self) -> None:
        def broken_resolver(_tool_name):
            raise RuntimeError("catalog exploded")

        handler = SimpleNamespace(
            tool_type="demo",
            tool_spec=lambda: self._spec("demo"),
            normalize_call=lambda value: dict(value),
            execute=lambda **_kwargs: ToolExecutionResult(tool_type="demo", followup_context="ran"),
        )
        bound = ContractBoundHandler(
            handler,
            contract_snapshot(handler, scope="scope"),
            current_handler=broken_resolver,
        )

        result = bound.execute(call={"type": "demo"}, context=SimpleNamespace())

        self.assertEqual(result.capability_result.reason, "capability_resolution_failed")
        self.assertEqual(result.capability_result.status, "rejected")
        self.assertIn("capability_resolution_failed", result.followup_context)
        self.assertEqual(bound.availability_error(), ContractBoundHandler.RESOLUTION_FAILURE_REASON)

    def test_unrecognized_result_object_is_not_a_success(self) -> None:
        from companion_v01.tools.results.envelopes import tool_execution_result_to_envelope

        envelope = tool_execution_result_to_envelope(
            invocation=ToolInvocation(name="demo", id="call-shape"),
            result=object(),
        )

        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.data["code"], "unrecognized_tool_result")
        self.assertEqual(envelope.data["returned_type"], "object")
        self.assertIn("无法识别", envelope.model_feedback)
        self.assertEqual(envelope.events, [])

    def test_malformed_result_facts_are_reported_not_coerced(self) -> None:
        from companion_v01.tools.results.envelopes import tool_execution_result_to_envelope

        malformed = SimpleNamespace(
            tool_type="demo",
            followup_context="原始回执",
            followup_envelope=None,
            stream_events="不是事件列表",
            state_updates="不是映射",
            capability_result=None,
        )

        envelope = tool_execution_result_to_envelope(
            invocation=ToolInvocation(name="demo", id="call-malformed"),
            result=malformed,
        )

        self.assertEqual(envelope.status, "ok")
        self.assertEqual(envelope.events, [])
        self.assertEqual(envelope.data["state_updates"], {})
        self.assertEqual(
            envelope.data["result_shape_problem"],
            {"stream_events": "str", "state_updates": "str"},
        )
        self.assertIn("形状异常", envelope.model_feedback)
        self.assertIn("原始回执", envelope.model_feedback)


if __name__ == "__main__":
    unittest.main()
