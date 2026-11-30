"""Program consumers share existing selection/broker without sharing identities."""
from dataclasses import replace
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from capcore import CapabilityDescriptor, CapabilityIOSlot, CapabilityResult
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.plugins.host_services.program import ProgramCapabilityCaller
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.plugins import PluginCapabilityToolHandler


CAPABILITY = "test.program.run.v1"


class ProgramCapabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.calls = []
        calls = self.calls
        class Adapter:
            async def invoke(self, capability_id, arguments, context):
                calls.append((capability_id, arguments, context))
                return CapabilityResult(is_error=False, status="ok", content={"answer": 42})
        self.handler = PluginCapabilityToolHandler(capability_id=CAPABILITY, adapter=Adapter(),
            descriptor=CapabilityDescriptor(id=CAPABILITY, display_name="program fixture", short_hint="fixture",
                visible_in=("base", "desktop", "qq"), prompt_exposed=True, risk="low", confirm="never",
                effects=(), trigger=None, inputs=(CapabilityIOSlot("value", "string"),), outputs=(), raw={}),
            config_base_dir=tmp.name)
        self.handlers = Mock(return_value={CAPABILITY: self.handler})
        self.selection = SimpleNamespace(resolved_handlers={CAPABILITY: self.handler}, execution_allowlist=None)
        self.select = Mock(return_value=self.selection)
        self.broker = ExecutorBroker(None)
        self.caller = ProgramCapabilityCaller(resolve_handlers=self.handlers,
            resolve_selection=self.select, broker=self.broker)
        self.context = ToolExecutionContext("owner", "session", 1, {}, client_mode="desktop_pet",
            invocation_id="program-fixture", result_consumer="program")

    def test_normal_call_keeps_result_and_runs_once_per_invocation(self):
        first = self.caller.call(CAPABILITY, {"value": "hello"}, context=self.context)
        second = self.caller.call(CAPABILITY, {"value": "hello"}, context=self.context)
        self.assertEqual(first.status, "succeeded")
        self.assertIs(second, first)
        self.assertEqual(first.result.capability_result.content, {"answer": 42})
        self.assertEqual(len(self.calls), 1)
        self.select.assert_not_called()
        self.assertEqual(self.calls[0][2].profile_user_id, "owner")
        self.assertEqual(self.calls[0][2].session_id, "session")

    def test_activity_selection_keeps_actual_actor_character_and_ceiling(self):
        context = replace(self.context, profile_user_id="master", session_id="master",
            client_mode="qq_text", character_pack_id="cecilia", request_context={
                "actor_stable_id": "qq:12345", "actor_profile_user_id": "master",
                "authorization_profile_user_id": "master", "qq_delivery_context": {
                    "is_group": False, "user_id": 12345, "group_id": 0}})
        with unittest.mock.patch.object(self.handler, "execute", wraps=self.handler.execute) as execute:
            result = self.caller.call(CAPABILITY, {}, context=context, intent_text="B站角色活动")
        self.assertEqual(result.status, "succeeded")
        actual = execute.call_args.kwargs["context"]
        self.assertIs(actual.capability_selection, self.selection)
        self.assertEqual(actual.request_context, context.request_context)
        self.assertEqual(actual.character_pack_id, "cecilia")
        self.assertEqual(self.select.call_args.kwargs["authorization_profile_user_id"], "master")
        self.handlers.assert_not_called()
        self.selection.execution_allowlist = frozenset()
        denied = self.caller.call(CAPABILITY, {}, context=context, intent_text="B站角色活动")
        self.assertEqual(denied.reason, "program_capability_unavailable")
        self.assertEqual(len(self.calls), 1)

    def test_old_direct_handler_and_shared_port_keep_full_canonical_result(self):
        call = self.handler.normalize_call({"type": CAPABILITY, "arguments": {"value": "hello"}})
        before = self.handler.execute(call=call, context=self.context)
        after = self.caller.call(CAPABILITY, {"value": "hello"}, context=self.context)
        self.assertEqual(before, after.result)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0], self.calls[1])

    def test_missing_invalid_and_cancelled_do_not_dispatch(self):
        self.assertFalse(self.caller.available("test.missing", context=self.context))
        self.assertEqual(self.caller.call("test.missing", {}, context=self.context).status, "unavailable")
        with unittest.mock.patch.object(self.handler, "normalize_call", return_value=None):
            self.assertEqual(self.caller.call(CAPABILITY, {}, context=self.context).status, "rejected")
        self.handlers.reset_mock()
        stopped = self.caller.call(CAPABILITY, {}, context=replace(self.context, cancel_requested=lambda: True))
        self.assertEqual(stopped.status, "cancelled")
        self.handlers.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_ordinary_approval_is_not_bypassed(self):
        self.handler.descriptor = replace(self.handler.descriptor, confirm="always", risk="high")
        result = self.caller.call(CAPABILITY, {}, context=self.context)
        self.assertEqual(result.status, "succeeded")  # handler ran; the operation did not
        self.assertEqual(result.result.capability_result.status, "approval_required")
        self.assertTrue(result.result.capability_result.is_error)
        self.assertEqual(self.calls, [])

    def test_schema_error_comes_from_original_validator_without_dispatch(self):
        result = self.caller.call(CAPABILITY, {"not_in_schema": True}, context=self.context)
        self.assertEqual(result.status, "succeeded")
        self.assertTrue(result.result.capability_result.is_error)
        self.assertEqual(result.result.capability_result.status, "validation_error")
        self.assertEqual(self.calls, [])

    def test_policy_rejection_remains_structured_and_zero_dispatch(self):
        from companion_v01.execution.policies.contracts import ExecutionPolicyRejected
        reject = ExecutionPolicyRejected("fixture", CAPABILITY, "test_policy_denied", decision=True)
        with unittest.mock.patch.object(self.broker.execution_policies, "execute", side_effect=reject):
            result = self.caller.call(CAPABILITY, {}, context=self.context)
        self.assertEqual(result.status, "policy_rejected")
        self.assertEqual(result.reason, "execution_policy_rejected")
        self.assertEqual(result.policy_failure, reject.details)
        self.assertEqual(self.calls, [])

    def test_error_result_is_not_upgraded_and_context_does_not_drift(self):
        from companion_v01.tools.contracts import ToolExecutionResult
        result = ToolExecutionResult(CAPABILITY, capability_result=CapabilityResult(
            is_error=True, status="unknown", reason="remote_completion_unconfirmed"))
        with unittest.mock.patch.object(self.handler, "execute", return_value=result) as execute:
            observed = self.caller.call(CAPABILITY, {}, context=self.context)
        self.assertIs(observed.result, result)
        self.assertEqual(observed.result.capability_result.status, "unknown")
        self.assertIs(execute.call_args.kwargs["context"], self.context)


if __name__ == "__main__":
    unittest.main()
