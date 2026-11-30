"""Real public wrap policy, with explicit target contracts at the Broker boundary."""
import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from akane_plugin import Plugin
from capcore import CapabilityResult, CapabilityToolSpec

from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.execution.policies.pipeline import ExecutionPolicyPipeline
from companion_v01.execution.policies.selection import load_execution_policies
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
from companion_v01.plugins.host.runtime import PluginHost
from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
from tests.support.plugin_host import FakeEntryPoint


READ_SPEC = CapabilityToolSpec(
    capability_id="test.read", display_name="Test read", description="Test read",
    input_schema={"type": "object"}, risk="low", confirm="never", effects=(),
    visible_in=("desktop",), idempotency="read_only",
)


class PolicyRetrySafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        guard = Plugin("example.retry_safety")
        policy = guard.policy("example.retry_safety")
        self.phases = []

        @policy.wrap
        def wrap(request):
            self.phases.append((request["phase"], request["attempt"]))
            if request["phase"] == "before":
                return {"action": "continue", "max_attempts": 2}
            return {"action": "retry"}

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.host = PluginHost(
            (PluginSelection(guard.manifest.plugin_id, True),),
            entry_points_provider=lambda: (FakeEntryPoint(guard.manifest.plugin_id, lambda: guard),),
            contribution_policy=TrustedStatefulPluginContributionPolicy(),
        )
        self.bridge = PluginCapabilityToolBridge(self.host, config_base_dir=Path(temporary.name))
        self.addAsyncCleanup(self.host.stop)
        status = await self.host.start()
        self.assertTrue(all(item["status"] == "active" for item in status["plugins"]), status)

    def pipeline(self):
        return ExecutionPolicyPipeline(
            load_execution_policies('[{"policy_id":"example.retry_safety"}]'), source=self.bridge,
        )

    async def test_missing_and_effectful_contracts_cannot_authorize_retry(self):
        for name, spec, reason in (
            ("missing", None, "execution_policy_retry_contract_unavailable"),
            ("effectful-empty", replace(READ_SPEC, idempotency="effectful"),
             "execution_policy_retry_forbidden_for_effectful_tool"),
            ("effectful-effects", replace(READ_SPEC, effects=("network",)),
             "execution_policy_retry_forbidden_for_effectful_tool"),
        ):
            for outcome in (
                {"status": "execution_unknown"},
                CapabilityResult(is_error=True, status="execution_unknown", reason="unconfirmed"),
                CapabilityResult(is_error=True, status="temporary_failure", reason="upstream_busy"),
            ):
                with self.subTest(contract=name, outcome=type(outcome).__name__):
                    pipeline = self.pipeline()
                    calls = []
                    self.phases.clear()

                    def dispatch():
                        calls.append(True)
                        return outcome

                    result = await asyncio.to_thread(pipeline.execute, tool_id=READ_SPEC.capability_id,
                        invocation_id="unsafe-retry", arguments={}, spec=spec, dispatch=dispatch)
                    self.assertIs(result, outcome)
                    self.assertEqual(calls, [True])
                    self.assertEqual(self.phases, [("before", 1), ("after", 1)])
                    self.assertEqual(pipeline.snapshot()["diagnostics"][-1]["reason"], reason)

    async def test_explicit_safe_contracts_retain_bounded_retries(self):
        for idempotency in ("read_only", "idempotent"):
            for failure in ({"status": "execution_unknown"},
                            CapabilityResult(is_error=True, status="temporary_failure", reason="upstream_busy")):
                with self.subTest(idempotency=idempotency, outcome=type(failure).__name__):
                    pipeline = self.pipeline()
                    self.phases.clear()
                    calls = []
                    success = CapabilityResult(is_error=False, status="ok", value=42)

                    def dispatch():
                        calls.append(True)
                        return failure if len(calls) == 1 else success

                    result = await asyncio.to_thread(pipeline.execute, tool_id=READ_SPEC.capability_id,
                        invocation_id="safe-retry", arguments={},
                        spec=replace(READ_SPEC, idempotency=idempotency), dispatch=dispatch)
                    self.assertIs(result, success)
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(self.phases, [("before", 1), ("after", 1), ("before", 2), ("after", 2)])

    async def test_success_is_not_retried_even_when_wrapper_requests_it(self):
        pipeline = self.pipeline()
        calls = []
        success = CapabilityResult(is_error=False, status="ok", value=42)

        def dispatch():
            calls.append(True)
            return success

        result = await asyncio.to_thread(pipeline.execute, tool_id=READ_SPEC.capability_id,
            invocation_id="success", arguments={}, spec=READ_SPEC, dispatch=dispatch)
        self.assertIs(result, success)
        self.assertEqual(calls, [True])
        self.assertEqual(pipeline.snapshot()["diagnostics"][-1]["reason"],
                         "execution_policy_retry_outcome_not_retryable")

    async def test_missing_contract_does_not_repeat_raised_dispatch_through_broker(self):
        pipeline = self.pipeline()
        broker = ExecutorBroker(None, execution_policies=pipeline)
        calls = []

        def dispatch():
            calls.append(True)
            raise RuntimeError("test failure after possible side effect")

        result = await asyncio.to_thread(broker.execute_server_local, tool_id=READ_SPEC.capability_id,
            invocation_id="exception", dispatch=dispatch)
        self.assertEqual(result.status, "execution_unknown")
        self.assertEqual(result.reason, "server_local_dispatch_failed")
        replay = broker.execute_server_local(tool_id=READ_SPEC.capability_id,
            invocation_id="exception", dispatch=dispatch)
        self.assertIs(replay, result)
        self.assertEqual(calls, [True])


if __name__ == "__main__":
    unittest.main()
