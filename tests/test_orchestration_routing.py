"""Program routes preserve real catalog contracts and host execution ceilings."""
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest

from companion_v01.tools.exposure.projection import route_capability_target
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD
from tests.test_capability_exposure import CountingTool


class OrchestrationRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.handler = CountingTool("demo.alpha")
        self.engine = SimpleNamespace(tool_handlers={"demo.alpha": self.handler},
                                      capability_config_base_dir=Path(self.temp.name))
        self.selection = resolve_capability_selection(
            self.engine, profile_user_id="alice", session_id="s")

    def test_live_contract_binding_and_input_copy_without_invoke_residency(self):
        args = {"text": "hello"}
        call, selected = route_capability_target(
            capability_id="demo.alpha", arguments=args, selection=self.selection,
            invocation_id="subcall-1")
        self.assertEqual(call["type"], "demo.alpha")
        self.assertEqual(call[TOOL_INVOCATION_ID_FIELD], "subcall-1")
        self.assertIn("demo.alpha", selected.resolved_handlers)
        from companion_v01.tools.exposure.contracts import ContractBoundHandler
        self.assertIsInstance(selected.resolved_handlers["demo.alpha"], ContractBoundHandler)
        args["text"] = "changed"
        self.assertEqual(call["text"], "hello")
        self.assertFalse(self.handler.calls)

    def test_execution_ceiling_and_recursion_are_not_bypassed(self):
        restricted = replace(self.selection, execution_allowlist=frozenset())
        with self.assertRaisesRegex(ValueError, "capability_not_allowed"):
            route_capability_target(capability_id="demo.alpha", arguments={}, selection=restricted)
        for name in ("capability_exec", "capability_invoke", "capability_load"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "orchestration_recursive_entry"):
                route_capability_target(capability_id=name, arguments={}, selection=self.selection)

    def test_unknown_target_remains_exact_and_invalid_input_is_rejected(self):
        call, _ = route_capability_target(
            capability_id="missing.tool", arguments={}, selection=self.selection)
        self.assertEqual(call["type"], "missing.tool")
        for kwargs, reason in (({"arguments": None}, "arguments_must_be_object"),
                               ({"background": 1}, "background_must_be_boolean")):
            values = dict(capability_id="demo.alpha", arguments={}, selection=self.selection)
            values.update(kwargs)
            with self.assertRaisesRegex(ValueError, reason):
                route_capability_target(**values)


if __name__ == "__main__":
    unittest.main()
