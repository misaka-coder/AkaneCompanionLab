"""Static response-stage boundaries and compatibility contracts."""

from __future__ import annotations

import ast
import builtins
import inspect
from pathlib import Path
import symtable
import unittest

from companion_v01.prompts.context import composition as response_assembly, budget as response_budget, tool_catalog as response_catalog, materials as response_materials, memory_projection as response_projection
from companion_v01.prompts import assembly as response_builder


PACKAGE = Path(__file__).resolve().parents[1] / "companion_v01/prompts"
ENTRY = PACKAGE / "assembly.py"
MODULES = (
    "contracts",
    "context/environment",
    "context/persona",
    "context/diagnostics",
    "context/materials",
    "context/snapshot",
    "context/memory_projection",
    "context/tool_catalog",
    "context/tool_context",
    "context/composition",
    "context/budget",
    "history/dialogue",
)


class ResponseBuilderModuleTests(unittest.TestCase):
    def test_stages_have_no_unbound_globals(self):
        for name in ("assembly", *MODULES):
            path = PACKAGE / f"{name}.py"
            table = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
            bound = {
                symbol.get_name()
                for symbol in table.get_symbols()
                if symbol.is_imported() or symbol.is_assigned() or symbol.is_namespace()
            }
            bound.update(dir(builtins))
            bound.update({"__name__", "__package__", "__file__", "__doc__", "__builtins__"})

            def check(scope):
                for symbol in scope.get_symbols():
                    if symbol.is_referenced() and symbol.is_global():
                        self.assertIn(symbol.get_name(), bound, f"{path.name}: unbound global")
                for child in scope.get_children():
                    check(child)

            check(table)

    def test_all_stages_are_reachable_without_reverse_or_cyclic_imports(self):
        expected = {PACKAGE / f"{name}.py" for name in MODULES}
        graph = {}

        def visit(path):
            if path in graph:
                return
            graph[path] = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.ImportFrom):
                    continue
                self.assertTrue(all(alias.name != "*" for alias in node.names), f"{path.name}: wildcard import")
                if node.level:
                    base = path.parent
                    for _ in range(node.level - 1):
                        base = base.parent
                    dependency = base.joinpath(*(node.module or "").split(".")).with_suffix(".py")
                elif (node.module or "").startswith("companion_v01.prompts"):
                    dependency = PACKAGE.parent.parent.joinpath(*node.module.split(".")).with_suffix(".py")
                else:
                    continue
                if path != ENTRY:
                    self.assertNotEqual(dependency, ENTRY, f"{path.name}: reverse entry import")
                if dependency in expected or dependency == ENTRY:
                    graph[path].add(dependency)
                    visit(dependency)

        visit(ENTRY)
        self.assertEqual(set(graph) - {ENTRY}, expected)
        active, complete = set(), set()

        def check(path):
            self.assertNotIn(path, active, f"cyclic response import at {path.name}")
            if path in complete:
                return
            active.add(path)
            for dependency in graph[path]:
                check(dependency)
            active.remove(path)
            complete.add(path)

        check(ENTRY)

    def test_entry_and_stage_implementations_remain_bounded(self):
        entry_source = ENTRY.read_text(encoding="utf-8")
        self.assertLessEqual(len(entry_source.splitlines()), 180)
        entry = next(
            node
            for node in ast.parse(entry_source).body
            if isinstance(node, ast.FunctionDef) and node.name == "prepare_context"
        )
        self.assertFalse(
            any(
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                for statement in entry.body
                for node in ast.walk(statement)
            )
        )
        for name in MODULES:
            source = (PACKAGE / f"{name}.py").read_text(encoding="utf-8")
            self.assertLessEqual(len(source.splitlines()), 750, name)
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.assertLessEqual(node.end_lineno - node.lineno + 1, 300, f"{name}.{node.name}")

    def test_prepare_accepts_one_request_and_host_binds_the_same_stage(self):
        parameters = inspect.signature(response_builder.prepare_context).parameters
        self.assertEqual(tuple(parameters), ("engine", "request"))
        self.assertIs(response_builder.ModelContextMixin._prepare_generation_context, response_builder.prepare_context)

    def test_helpers_resolve_at_their_implementation_owners(self):
        owners = {
            response_catalog: (
                "_capability_catalog_source",
                "_catalog_message_text",
                "_shape_capability_catalog_projection",
                "_split_active_projection_turns",
                "_visible_projection_source_ids",
                "_overlay_ephemeral_provider_evidence",
            ),
            response_projection: (
                "PROJECTION_READ_MIGRATION_REASONS",
                "_safe_projection_failure_code",
                "_compare_memcore_projection_shadow",
                "_projected_current_message_text",
                "_build_memcore_provider_history",
                "_projection_failure_context",
                "_memory_backend",
            ),
            response_budget: (
                "_estimate_generation_context_tokens",
                "_drop_oldest_prompt_lines",
                "_trim_oldest_provider_history_group",
                "_trim_oldest_prompt_raw_record",
            ),
            response_assembly: (
                "COMPACT_READBACK_STABLE_HINT",
                "build_compact_readback_hint",
                "with_compact_readback_hint",
                "with_current_actor_relation",
            ),
            response_materials: ("_declared_activity_context_lifecycle",),
        }
        for module, names in owners.items():
            for name in names:
                value = getattr(module, name)
                self.assertFalse(hasattr(response_builder, name), name)
                if inspect.isfunction(value):
                    self.assertIs(inspect.getmodule(value), module, name)


if __name__ == "__main__":
    unittest.main()
