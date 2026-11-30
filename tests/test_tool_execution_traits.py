from __future__ import annotations

import threading
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from capcore import CapabilityDescriptor, CapabilityIOSlot

from companion_v01.tools.contracts import ToolExecutionResult, ToolMetadata
from companion_v01.tools.exposure.contracts import ContractBoundHandler, contract_snapshot
from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.tools.execution.preparation import prepare_tool_invocation
from companion_v01.tools.handlers.adapters import AdapterCapabilityToolHandler
from companion_v01.tools.handlers.plugins import PluginCapabilityToolHandler
from companion_v01.tools.scheduling.batch import execute_tool_batch
from companion_v01.tools.protocol.invocation import (
    TOOL_CAPABILITY_SELECTION_FIELD,
    TOOL_INVOCATION_ID_FIELD,
    ToolInvocation,
)
from companion_v01.tools.traits import project_tool_metadata, spec_is_read_only


def descriptor(*, outputs=()):
    return CapabilityDescriptor(id="test.effectful", display_name="Test", short_hint="Test",
        visible_in=("qq",), prompt_exposed=True, risk="low", confirm="always", effects=(),
        trigger=None, inputs=(), outputs=outputs, raw={})


class DeclaredPlugin(PluginCapabilityToolHandler):
    idempotency = "read_only"

    def tool_spec(self):
        return replace(super().tool_spec(), idempotency=self.idempotency)


class ToolExecutionTraitsTests(unittest.TestCase):
    def handler(self, cls=PluginCapabilityToolHandler, **kwargs):
        return cls(capability_id="test.effectful", adapter=object(), descriptor=descriptor(**kwargs))

    def test_no_output_or_empty_effects_does_not_mean_read_only(self):
        for cls in (PluginCapabilityToolHandler, AdapterCapabilityToolHandler):
            with self.subTest(cls=cls):
                handler = self.handler(cls)
                self.assertEqual(handler.tool_spec().idempotency, "effectful")
                self.assertFalse(handler.tool_metadata().is_read_only)
                self.assertTrue(handler.tool_metadata().requires_confirmation)

    def test_artifact_family_does_not_override_formal_read_write_traits(self):
        output = CapabilityIOSlot(name="result", kind="file", required=True, delivery="generated_file")
        for cls, read in ((PluginCapabilityToolHandler, False), (DeclaredPlugin, True)):
            with self.subTest(cls=cls):
                handler = self.handler(cls, outputs=(output,))
                self.assertEqual(handler.tool_metadata().family, "plugin_artifact")
                self.assertEqual(handler.tool_metadata().is_read_only, read)

    def test_idempotent_write_and_unknown_contract_stay_conservative(self):
        handler = self.handler(DeclaredPlugin)
        handler.idempotency = "idempotent"
        self.assertFalse(handler.tool_metadata().is_read_only)
        self.assertFalse(spec_is_read_only(None))
        self.assertFalse(project_tool_metadata(None, classification={"operation": "read"}).is_read_only)
        self.assertFalse(project_tool_metadata(handler.tool_spec(), classification={"operation": "read"}).is_read_only)

    def test_frozen_and_execution_bound_metadata_follow_their_own_spec(self):
        original = self.handler(DeclaredPlugin)
        current = self.handler()
        snapshot = contract_snapshot(original, scope="test-scope")
        frozen = ContractBoundHandler(original, snapshot, current_handler=lambda _name: current)
        self.assertTrue(frozen.tool_metadata().is_read_only)
        bound = frozen.bind_for_execution()
        self.assertEqual(bound.tool_spec().idempotency, "effectful")
        self.assertFalse(bound.tool_metadata().is_read_only)

    def bound_batch(self, *, published_trait, current_trait, alias=False, carrier=True):
        name = "read_material_files" if alias else "test.effectful"
        old = DeclaredPlugin(capability_id=name, adapter=object(), descriptor=replace(descriptor(), id=name))
        old.idempotency = published_trait
        current = DeclaredPlugin(capability_id=name, adapter=object(), descriptor=replace(descriptor(), id=name))
        current.idempotency = current_trait
        snapshot = contract_snapshot(old, scope="test-scope")
        if alias:
            snapshot["capability_id"] = "read_workspace"
            snapshot["spec"]["capability_id"] = "read_workspace"
        resolutions = []
        def resolve(requested):
            resolutions.append(requested)
            return current
        frozen = ContractBoundHandler(old, snapshot, current_handler=resolve)
        handlers = {name: frozen}
        if alias:
            handlers["read_workspace"] = frozen
        selection = CapabilitySelection(light_hints=(), tool_names=(name,), module_names=(),
            resolved_handlers=handlers, execution_allowlist=frozenset({name}))
        calls = [{"type": name, "arguments": {}, TOOL_INVOCATION_ID_FIELD: str(n),
                  **({TOOL_CAPABILITY_SELECTION_FIELD: selection} if carrier else {})} for n in range(2)]
        active = peak = 0
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        actual_traits = []
        engine = SimpleNamespace(tool_handlers=handlers)
        def execute(call):
            nonlocal active, peak
            invocation = ToolInvocation(name=call["type"], arguments=call["arguments"],
                id=call[TOOL_INVOCATION_ID_FIELD], capability_selection=call.get(TOOL_CAPABILITY_SELECTION_FIELD))
            prepared = prepare_tool_invocation(engine, invocation, raw_tool_call=call, for_execution=True)
            self.assertEqual(prepared.invocation.source, "")
            actual_traits.append(prepared.spec.idempotency)
            with lock:
                active += 1
                peak = max(peak, active)
            if current_trait == "read_only" and carrier:
                barrier.wait(timeout=3)
            else:
                time.sleep(0.02)
            with lock:
                active -= 1
            return ToolExecutionResult(tool_type=name, followup_context=call[TOOL_INVOCATION_ID_FIELD])
        with patch("companion_v01.tools.scheduling.batch.tool_parallel_limit", return_value=2):
            results = execute_tool_batch(calls, handler_for=lambda call: (
                call.get(TOOL_CAPABILITY_SELECTION_FIELD, selection).resolved_handlers[name]), execute=execute)
        self.assertEqual([r.followup_context for r in results], ["0", "1"])
        self.assertEqual(actual_traits, [current_trait, current_trait])
        self.assertEqual(len(resolutions), 2, "one current binding per call, reused by preparation")
        self.assertIs(selection.resolved_handlers[name], frozen, "shared disclosed selection must not be mutated")
        if carrier:
            for call in calls:
                updated = call[TOOL_CAPABILITY_SELECTION_FIELD]
                self.assertEqual(updated.tool_names, selection.tool_names)
                self.assertEqual(updated.execution_allowlist, selection.execution_allowlist)
                self.assertIsNot(updated.resolved_handlers[name], frozen)
        return peak

    def test_disclosed_read_cannot_parallelize_current_effectful_implementation(self):
        self.assertEqual(self.bound_batch(published_trait="read_only", current_trait="effectful"), 1)

    def test_current_read_binding_preserves_parallelism_and_is_reused_by_preparation(self):
        self.assertEqual(self.bound_batch(published_trait="effectful", current_trait="read_only"), 2)

    def test_published_legacy_alias_reuses_binding_under_the_actual_call_name(self):
        self.assertEqual(self.bound_batch(published_trait="effectful", current_trait="read_only", alias=True), 2)

    def test_unbound_view_without_selection_carrier_is_conservatively_serial(self):
        self.assertEqual(self.bound_batch(published_trait="read_only", current_trait="effectful", carrier=False), 1)

    def test_effectful_plugin_calls_execute_serially_without_file_outputs(self):
        active = peak = 0
        lock = threading.Lock()
        def execute(call):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            time.sleep(0.02)
            with lock:
                active -= 1
            return ToolExecutionResult(tool_type="test.effectful", followup_context=str(call["id"]))
        handler = self.handler()
        results = execute_tool_batch([{"type": handler.tool_type, "id": n} for n in range(3)],
            handler_for=lambda _call: handler, execute=execute)
        self.assertEqual(peak, 1)
        self.assertEqual([r.followup_context for r in results], ["0", "1", "2"])

    def test_explicit_read_only_plugin_keeps_parallel_execution(self):
        handler = self.handler(DeclaredPlugin)
        barrier = threading.Barrier(2)
        def execute(call):
            barrier.wait(timeout=3)
            return ToolExecutionResult(tool_type=handler.tool_type, followup_context=str(call["id"]))
        with patch("companion_v01.tools.scheduling.batch.tool_parallel_limit", return_value=2):
            results = execute_tool_batch([{"type": handler.tool_type, "id": n} for n in range(2)],
                handler_for=lambda _call: handler, execute=execute)
        self.assertEqual([r.followup_context for r in results], ["0", "1"])

    def test_misleading_legacy_metadata_cannot_bypass_contract(self):
        for handler in (SimpleNamespace(tool_metadata=lambda: ToolMetadata(operation="read")),
                        SimpleNamespace(tool_metadata=lambda: ToolMetadata(operation="read"),
                                        tool_spec=lambda: SimpleNamespace(idempotency="effectful"))):
            order = []
            def execute(call):
                order.append(call["id"])
                return ToolExecutionResult(tool_type="mixed", followup_context=str(order))
            result = execute_tool_batch([{"type": "mixed", "id": n} for n in range(3)],
                handler_for=lambda _call: handler, execute=execute)
            self.assertEqual([r.followup_context for r in result], ["[0]", "[0, 1]", "[0, 1, 2]"])


if __name__ == "__main__":
    unittest.main()
