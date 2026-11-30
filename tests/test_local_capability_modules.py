from __future__ import annotations

import ast
import importlib
import unittest
from pathlib import Path

from companion_v01.capabilities.configuration import storage


class LocalCapabilityModuleTests(unittest.TestCase):
    def test_operations_use_the_same_storage_functions_and_write_lock(self):
        owners = {
            "approval": ("load_capability_config", "write_capability_config"),
            "providers": ("load_capability_config", "write_capability_config"),
            "voice_profiles": ("load_capability_config", "write_capability_config"),
            "mcp": ("load_capability_config", "write_capability_config", "_atomic_write_json"),
            "workflows": ("load_capability_config", "write_capability_config", "_atomic_write_json"),
        }
        for owner, names in owners.items():
            module = importlib.import_module(f"companion_v01.capabilities.configuration.{owner}")
            for name in names:
                with self.subTest(owner=owner, name=name):
                    self.assertIs(getattr(storage, name), getattr(module, name))
                    self.assertIs(getattr(module, name).__globals__["_CONFIG_WRITE_LOCK"], storage._CONFIG_WRITE_LOCK)

    def test_implementation_dependencies_are_acyclic_and_keep_validation_pure(self):
        package_dir = Path(storage.__file__).parent
        trees = {
            path.stem: ast.parse(path.read_text(encoding="utf-8"))
            for path in package_dir.glob("*.py")
            if path.stem != "__init__"
        }
        graph = {name: set() for name in trees}
        locks = []
        for name, tree in trees.items():
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn("local_capability_config", node.module or "", name)
                    if node.level == 1:
                        self.assertIn(node.module, trees, name)
                        graph[name].add(node.module)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("local_capability_config", alias.name, name)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "RLock":
                        locks.append(name)
        self.assertEqual(locks, ["storage"])
        operations = {"approval", "providers", "voice_profiles", "mcp", "workflows"}
        for name, dependencies in graph.items():
            if name.endswith("_validation") or name in {"common", "definitions", "approval_policy", "storage"}:
                self.assertFalse(dependencies & operations, name)
            if name.endswith("_validation"):
                self.assertNotIn("storage", dependencies, name)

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
