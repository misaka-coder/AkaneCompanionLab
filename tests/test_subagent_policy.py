from dataclasses import replace
from types import MappingProxyType, SimpleNamespace
import unittest

from companion_v01.tools.exposure.models import CapabilitySelection
from companion_v01.agent.subagents.preferences import (
    RESIDENT_TOOL_NAMES,
    resident_schema_names,
    project_work_style,
    work_style,
)
from companion_v01.tools.contracts import BaseToolHandler, ToolMetadata
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE


class SubagentPolicyTests(unittest.TestCase):
    def selection(self, names):
        handlers = {}
        for name in names:
            handler = BaseToolHandler()
            handler.tool_type = name
            handlers[name] = handler
        return CapabilitySelection(
            light_hints=(), module_names=(), tool_names=tuple(names), schema_tool_names=tuple(names),
            resolved_handlers=MappingProxyType(handlers),
            tool_specs=tuple(TOOL_SPEC_BY_TYPE[n] for n in names if n in TOOL_SPEC_BY_TYPE),
        )

    def test_work_tools_inherit_without_a_coding_allowlist(self):
        names = ("browser_page", "inspect_generated_file", "manage_generated_file",
                 "register_material_files", "manage_skill", "mcp_manage", "manage_extension",
                 "project_inspect", "write_file", "apply_patch", "run_command", "read_task_output",
                 "cancel_task", "web_search", "load_skill", "load_mcp", "invoke_mcp", "mcp.demo.echo",
                 "plugin.new_analysis")
        parent = self.selection(names)
        child = project_work_style(parent)
        self.assertEqual(child.tool_names, names)
        self.assertEqual(set(child.schema_tool_names), set(names))
        self.assertIsNone(parent.execution_allowlist)
        self.assertIsNone(child.execution_allowlist)

    def test_memory_channel_and_management_capabilities_have_no_identity_blacklist(self):
        names = ("retrieve_memory", "open_memory", "browse_memory", "read_memory_timeline",
                 "load_character_context", "send_file", "send_audio", "send_sticker", "send_music_card",
                 "open_music_search", "onebot_action", "open_browser", "spawn_subagent",
                 "manage_project_workspace", "clear_attachment_focus", "web_search")
        parent = replace(self.selection(names), native_tool_aliases={"old_send": "send_file"},
                         execution_receipts={"send_file": {"id": "receipt"}})
        child = project_work_style(parent)
        expected = names
        self.assertEqual(child.tool_names, expected)
        self.assertEqual(set(child.schema_tool_names), set(expected))
        self.assertEqual(tuple(child.resolved_handlers), expected)
        self.assertEqual(child.tool_specs, parent.tool_specs)
        self.assertEqual(child.native_tool_aliases, {"old_send": "send_file"})
        self.assertEqual(child.execution_receipts, {"send_file": {"id": "receipt"}})
        self.assertEqual(parent.native_tool_aliases, {"old_send": "send_file"})

    def test_existing_ceiling_and_new_family_members_respected(self):
        parent = self.selection(("web_search", "browser_page", "new_delivery"))
        handlers = dict(parent.resolved_handlers)
        handlers["new_delivery"] = SimpleNamespace(tool_metadata=lambda: ToolMetadata(family="file_handoff"))
        parent = replace(parent, resolved_handlers=MappingProxyType(handlers),
                         execution_allowlist=frozenset({"web_search", "new_delivery"}))
        child = project_work_style(parent)
        self.assertEqual(child.tool_names, parent.tool_names)
        self.assertEqual(child.execution_allowlist, parent.execution_allowlist)

    def test_work_style_does_not_probe_unrelated_handler_metadata(self):
        def broken():
            raise RuntimeError("metadata unavailable")
        parent = replace(self.selection(("broken",)), resolved_handlers={"broken": SimpleNamespace(tool_metadata=broken)})
        self.assertEqual(project_work_style(parent).tool_names, ("broken",))

    def test_deferred_ceiling_survives_without_making_schemas_resident(self):
        parent = replace(self.selection(("invoke_mcp",)),
                         execution_allowlist=frozenset({"invoke_mcp", "mcp.demo.echo", "send_file"}))
        child = project_work_style(parent)
        self.assertEqual(child.schema_tool_names, ("invoke_mcp",))
        self.assertEqual(child.execution_allowlist, frozenset({"invoke_mcp", "mcp.demo.echo", "send_file"}))
        self.assertEqual(project_work_style(child).execution_allowlist, child.execution_allowlist)

    def test_shared_residency_shows_authorized_work_tools_without_a_round(self):
        parent = self.selection(("web_search", "project_inspect", "write_file", "agent_message",
                                 "retrieve_memory"))
        handlers = {name: SimpleNamespace(tool_metadata=lambda: ToolMetadata(family="execution"))
                    for name in parent.tool_names}
        parent = replace(parent, schema_tool_names=("project_inspect",),
                         execution_allowlist=frozenset(parent.tool_names),
                         resolved_handlers=MappingProxyType(handlers))
        child = project_work_style(parent)
        promoted = resident_schema_names(child)
        self.assertIn("web_search", promoted)
        for name in ("project_inspect", "write_file", "agent_message"):
            self.assertIn(name, promoted)
        # Residency only changes the view; dispatch and grants are untouched.
        self.assertEqual(child.execution_allowlist, parent.execution_allowlist)
        self.assertEqual(set(child.tool_names) - set(promoted), {"retrieve_memory"})

    def test_residency_never_adds_an_unauthorized_or_missing_handler(self):
        parent = self.selection(("web_search", "project_inspect"))
        handlers = {"project_inspect": SimpleNamespace(
            tool_metadata=lambda: ToolMetadata(family="execution"))}
        parent = replace(parent, schema_tool_names=("web_search",),
                         execution_allowlist=frozenset({"web_search"}),
                         resolved_handlers=MappingProxyType(handlers))
        promoted = resident_schema_names(parent)
        self.assertEqual(promoted, ("web_search",))

    def test_one_shared_work_style_for_every_child(self):
        style = work_style()
        self.assertEqual(style["prompt_source"], "source")
        self.assertIn("project_inspect", style["resident_tools"])
        self.assertIn("agent_message", style["resident_tools"])
        self.assertIn("web_search", style["resident_tools"])
        # Host and children now share the exact task baseline. Channel-specific
        # and specialist tools remain callable on demand, not execution-banned.
        from companion_v01.tools.exposure.initial import RESIDENT_TOOL_NAMES as shared
        self.assertIs(RESIDENT_TOOL_NAMES, shared)
        for name in ("capability_exec", "run_command", "send_file", "spawn_subagent"):
            self.assertIn(name, RESIDENT_TOOL_NAMES)
        # Specialist and legacy/secondary tools stay out of native declarations.
        for name in ("list_memory_conversations", "manage_project_workspace", "computer_use", "browser_page",
                     "load_mcp", "invoke_mcp", "write_command_input"):
            self.assertNotIn(name, RESIDENT_TOOL_NAMES)
        self.assertNotIn("onebot_action", RESIDENT_TOOL_NAMES)
        self.assertEqual(style["default_mode"], "on_demand")

    def test_child_keeps_parent_resident_tools_and_does_not_add_a_second_demotion(self):
        parent = replace(self.selection(("web_search", "browser_page", "load_skill", "load_mcp",
                                         "project_inspect", "capability_invoke")),
                         capability_catalog=object())
        child = project_work_style(parent)
        self.assertEqual(set(child.schema_tool_names), set(parent.schema_tool_names))
        self.assertEqual(child.exposure_modes["web_search"], "resident")
        self.assertEqual(child.exposure_modes["browser_page"], "resident")
        self.assertEqual(child.tool_names, parent.tool_names)
        self.assertEqual(parent.schema_tool_names, parent.tool_names)

    def test_parent_on_demand_tool_remains_on_demand_without_extra_grants(self):
        parent = replace(self.selection(("project_inspect", "browser_page", "capability_invoke")),
            schema_tool_names=("project_inspect", "capability_invoke"), capability_catalog=object(),
            exposure_modes={"project_inspect": "resident", "browser_page": "on_demand"})
        child = project_work_style(parent)
        self.assertNotIn("browser_page", child.schema_tool_names)
        self.assertEqual(child.exposure_modes["browser_page"], "on_demand")
        self.assertEqual(child.tool_names, parent.tool_names)

    def test_promoted_native_binding_is_callable_without_mutating_the_parent(self):
        from companion_v01.tools.exposure.contracts import ContractBoundHandler, contract_snapshot
        parent = self.selection(("project_inspect", "capability_invoke"))
        original = parent.resolved_handlers["project_inspect"]
        binding = ContractBoundHandler(original, contract_snapshot(original, scope="test"), current_handler=lambda _: original,
                                       native_declared=False)
        parent = replace(parent, capability_catalog=object(), schema_tool_names=("capability_invoke",),
                         resolved_handlers={**parent.resolved_handlers, "project_inspect": binding})
        child = project_work_style(parent)
        self.assertIsNotNone(child.resolved_handlers["project_inspect"].bind_for_execution())
        self.assertFalse(binding.native_declared)


if __name__ == "__main__":
    unittest.main()
