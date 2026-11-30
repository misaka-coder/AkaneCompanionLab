"""Unknown dispatch outcomes retain safe diagnostics through model projections."""
from dataclasses import replace
from types import SimpleNamespace
import json
import unittest

from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.tools.execution.desktop import _execute_open_browser_with_broker, _satellite_result
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.results.envelopes import server_local_broker_result
from tests.test_executor_broker_retention import SPEC, RECEIPT, _OfferSource


class BrokerDiagnosticsTests(unittest.TestCase):
    def _failure(self, executor, exc):
        source = _OfferSource()
        calls = []

        def dispatch(_id=None):
            calls.append(True)
            raise exc

        source.callback = dispatch
        broker = ExecutorBroker(source, clock=lambda: 0)
        def execute():
            if executor == "server_local":
                return broker.execute_server_local(tool_id=SPEC.capability_id,
                    invocation_id="private-call-id", request_data={"secret": "private-argument"},
                    dispatch=dispatch)
            return broker.execute(spec=SPEC, receipt_value=RECEIPT.as_dict(),
                invocation_id="private-call-id", arguments={"secret": "private-argument"})
        with self.assertLogs("akane.execution.broker", level="WARNING") as logs:
            result = execute()
            self.assertIs(execute(), result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(result.status, "execution_unknown")
        diagnostic = result.diagnostic if executor == "server_local" else result.data["diagnostic"]
        self.assertRegex(diagnostic["diagnostic_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(diagnostic["executor"], executor)
        self.assertEqual(diagnostic["stage"], "policy_or_dispatch")
        self.assertIn(diagnostic["diagnostic_id"], logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)
        for private in ("private-message", "private-argument", "private-call-id", "private-class"):
            self.assertNotIn(private, str(result) + " ".join(logs.output))
        return result, diagnostic

    def test_safe_categories_and_replay_for_both_executors(self):
        for executor in ("server_local", "desktop_satellite"):
            for cls, category in ((TimeoutError, "timeout"), (ConnectionError, "connection"),
                                  (OSError, "os_error"), (ValueError, "implementation_error")):
                with self.subTest(executor=executor, error=cls):
                    _, diagnostic = self._failure(executor, cls("private-message"))
                    self.assertEqual(diagnostic["category"], category)
                    self.assertEqual(diagnostic["exception_type"], cls.__name__)

    def test_custom_exception_name_is_not_disclosed(self):
        private_error = type("private-class", (RuntimeError,), {"__module__": "builtins"})
        _, diagnostic = self._failure("server_local", private_error("private-message"))
        self.assertEqual(diagnostic["exception_type"], "RuntimeError")

    def test_server_local_live_result_and_envelope_keep_diagnostic(self):
        broker_result, diagnostic = self._failure("server_local", RuntimeError("private-message"))
        result, envelope = server_local_broker_result(
            invocation=ToolInvocation(name=SPEC.capability_id), broker_result=broker_result)
        self.assertEqual(envelope.data["diagnostic"], diagnostic)
        self.assertIn(diagnostic["diagnostic_id"], result.followup_context)
        self.assertIn("结果未确认", result.followup_context)
        self.assertNotIn("这次没有完成", result.followup_context)

    def test_open_browser_and_satellite_model_projections(self):
        broker_result, diagnostic = self._failure("desktop_satellite", TimeoutError("private-message"))
        broker = SimpleNamespace(execute=lambda **kwargs: broker_result)
        result, envelope = _execute_open_browser_with_broker(
            SimpleNamespace(executor_broker=broker), invocation=ToolInvocation(name="open_browser"),
            profile_user_id="test", session_id="test")
        self.assertEqual(envelope.data["diagnostic"], diagnostic)
        self.assertIn(diagnostic["diagnostic_id"], result.followup_context)
        for tool in ("system_volume", "computer_use", "desktop_screenshot"):
            with self.subTest(tool=tool):
                result, envelope = _satellite_result(SimpleNamespace(),
                    spec=replace(SPEC, capability_id=tool),
                    invocation=ToolInvocation(name=tool, arguments={"action": "click"}),
                    broker_result=broker_result, profile_user_id="test", session_id="test")
                self.assertEqual(envelope.data["status"], "execution_unknown")
                self.assertEqual(envelope.data["result"]["diagnostic"], diagnostic)
                self.assertIn(diagnostic["diagnostic_id"], result.followup_context)
                self.assertNotIn("private-message", json.dumps(envelope.data))


if __name__ == "__main__":
    unittest.main()
