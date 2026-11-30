"""Review regressions exercise admission, real broker dispatch and final receipts."""

from types import SimpleNamespace
import json
import unittest
from unittest.mock import Mock

from capcore import CapabilityToolSpec

from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.tools.contracts import BaseToolHandler, ToolExecutionResult
from companion_v01.tools.execution.dispatch import execute_tool_call, execute_tool_invocation
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.model_runtime.runtime import LLMRuntime


class CountingHandler(BaseToolHandler):
    tool_type = "demo_clarity"

    def __init__(self, *, broken=False, schemaless=False, foreign_result=False):
        self.broken, self.schemaless, self.foreign_result = broken, schemaless, foreign_result
        self.spec_reads = self.normalizations = self.executions = 0
        self.specs = []

    def tool_spec(self):
        self.spec_reads += 1
        if self.broken:
            raise RuntimeError("fixture contract fault")
        spec = None if self.schemaless else CapabilityToolSpec(
            capability_id=self.tool_type, display_name="Review fixture", description="Review fixture",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
            risk="low", confirm="never", effects=(), visible_in=("desktop",),
        )
        self.specs.append(spec)
        return spec

    def normalize_call(self, value):
        self.normalizations += 1
        return dict(value)

    def execute(self, *, call, context):
        self.executions += 1
        return object() if self.foreign_result else ToolExecutionResult(tool_type=self.tool_type)


class ToolCallClarityReviewTests(unittest.TestCase):
    def invoke(self, handler, *, runtime=None, policy=None):
        engine = SimpleNamespace(tool_handlers={handler.tool_type: handler}, host_tool_jobs=runtime,
            executor_broker=ExecutorBroker(None, execution_policies=policy))
        return execute_tool_invocation(engine, invocation=ToolInvocation(
            name=handler.tool_type, arguments={"text": "fixture"}, id="review-call"),
            profile_user_id="fixture", session_id="review", visual_payload={}, now_ts=123)

    def test_contract_fault_stops_before_managed_runtime_registration(self):
        handler = CountingHandler(broken=True)
        runtime = SimpleNamespace(invoke=Mock(return_value=ToolExecutionResult(tool_type=handler.tool_type)))
        result, envelope = self.invoke(handler, runtime=runtime)
        runtime.invoke.assert_not_called()
        self.assertEqual(envelope.data["code"], "host_implementation_error")
        self.assertIn('"failed_step":"tool_spec"', result.followup_context)
        self.assertEqual((handler.spec_reads, handler.normalizations, handler.executions), (1, 0, 0))

    def test_contract_fault_stops_in_direct_execution_without_job_runtime(self):
        handler = CountingHandler(broken=True)
        result, envelope = self.invoke(handler)
        self.assertEqual(envelope.data["code"], "host_implementation_error")
        self.assertIn('"executed":false', result.followup_context)
        self.assertEqual((handler.spec_reads, handler.normalizations, handler.executions), (1, 0, 0))

    def test_broker_uses_prepared_spec_without_reading_handler_again(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                handler = CountingHandler()
                seen = []

                def policy_execute(**kwargs):
                    seen.append(kwargs["spec"])
                    return kwargs["dispatch"]()

                def invoke(**kwargs):
                    return kwargs["dispatch"](kwargs["context"], kwargs["call"], kwargs["handler"])

                runtime = SimpleNamespace(invoke=invoke) if managed else None
                result, envelope = self.invoke(handler, runtime=runtime,
                    policy=SimpleNamespace(execute=policy_execute))
                self.assertIsInstance(result, ToolExecutionResult)
                self.assertEqual(envelope.status, "ok")
                self.assertEqual((handler.spec_reads, handler.normalizations, handler.executions), (1, 1, 1))
                self.assertEqual(len(seen), 1)
                self.assertIs(seen[0], handler.specs[0])

    def test_declared_none_spec_and_empty_result_remain_legal(self):
        handler = CountingHandler(schemaless=True)
        result, envelope = self.invoke(handler)
        self.assertIsInstance(result, ToolExecutionResult)
        self.assertEqual(envelope.status, "ok")
        self.assertEqual((handler.spec_reads, handler.normalizations, handler.executions), (1, 1, 1))

    def test_unknown_result_reaches_final_envelope_as_an_honest_error(self):
        handler = CountingHandler(foreign_result=True)
        result, envelope = self.invoke(handler)
        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.data["code"], "unrecognized_tool_result")
        self.assertEqual(handler.executions, 1)
        self.assertIsInstance(result, ToolExecutionResult)
        self.assertEqual(result.stream_events[0]["status"], "execution_unknown")

    def test_native_consumer_gets_unknown_result_failure_without_needing_envelope(self):
        handler = CountingHandler(foreign_result=True)
        engine = SimpleNamespace(tool_handlers={handler.tool_type: handler})
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[
            SimpleNamespace(id="call-review", function=SimpleNamespace(
                name=handler.tool_type, arguments=json.dumps({"text": "fixture"}))),
        ]))])
        wire, = LLMRuntime()._extract_native_tool_calls(response)
        result = execute_tool_call(engine, profile_user_id="fixture", session_id="review",
            tool_call=wire,
            visual_payload={}, now_ts=123)
        self.assertIsInstance(result, ToolExecutionResult)
        self.assertEqual(result.stream_events[0]["reason"], "unrecognized_tool_result")
        self.assertEqual(result.stream_events[0]["status"], "execution_unknown")
        self.assertEqual(handler.executions, 1)


if __name__ == "__main__":
    unittest.main()
