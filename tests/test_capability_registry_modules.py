from __future__ import annotations

import ast
import importlib
import unittest
from pathlib import Path

from capcore import CapabilityToolSpec
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.execution.broker.service import ExecutorBroker


class CapabilityRegistryModuleTests(unittest.TestCase):
    def test_selection_uses_shared_types_and_the_existing_broker(self):
        module = importlib.import_module("companion_v01.tools.exposure.registry")
        models = importlib.import_module("companion_v01.tools.exposure.models")
        offers = importlib.import_module("companion_v01.tools.exposure.offers")
        self.assertIs(module.CapabilityRegistry, CapabilityRegistry)
        self.assertIs(module.CapabilitySelection, models.CapabilitySelection)
        self.assertIs(module.CapabilitySnapshot, models.CapabilitySnapshot)
        self.assertIs(module.ServerLocalOfferIndex, offers.ServerLocalOfferIndex)
        broker = importlib.import_module("companion_v01.execution.broker.service")
        self.assertIs(broker.ExecutorBroker, ExecutorBroker)

    def test_domain_contracts_keep_one_canonical_object_in_builtin_tables(self):
        contracts = {}
        consumers = [importlib.import_module(name) for name in (
            "companion_v01.tools.definitions.builtins",
            "companion_v01.tools.handlers.memory",
            "companion_v01.tools.handlers.web_browser",
        )]
        for owner in ("memory", "browser", "attachment", "workspace", "delivery", "media"):
            module = importlib.import_module(f"companion_v01.tools.definitions.{owner}")
            for name, spec in vars(module).items():
                if not isinstance(spec, CapabilityToolSpec):
                    continue
                with self.subTest(owner=owner, name=name):
                    self.assertNotIn(spec.capability_id, contracts)
                    bindings = [getattr(consumer, name) for consumer in consumers if hasattr(consumer, name)]
                    self.assertTrue(bindings, name)
                    self.assertTrue(all(value is spec for value in bindings), name)
                    contracts[spec.capability_id] = spec
        self.assertTrue(contracts)

    def test_registry_dependencies_are_acyclic_and_do_not_reenter_old_facades(self):
        package = importlib.import_module("companion_v01.tools.exposure")
        names = {"models", "modules", "context", "offers", "registry"}
        trees = {name: ast.parse((Path(package.__file__).parent / f"{name}.py").read_text(encoding="utf-8"))
                 for name in names}
        graph = {name: set() for name in trees}
        for name, tree in trees.items():
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    imported = node.module or ""
                    self.assertNotEqual(imported.split(".")[-1], "capability_registry", name)
                    if node.level == 1 and imported in trees:
                        graph[name].add(imported)

        def visit(name, active, done):
            self.assertNotIn(name, active, f"Dependency cycle: {active} -> {name}")
            if name in done:
                return
            for dependency in graph[name]:
                visit(dependency, [*active, name], done)
            done.add(name)

        done = set()
        for name in graph:
            visit(name, [], done)


if __name__ == "__main__":
    unittest.main()
